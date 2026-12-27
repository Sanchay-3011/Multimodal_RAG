"""Work out what a file really is and check that against its extension."""

import codecs
import zipfile
import zlib
from pathlib import Path

CHUNK_BYTES = 1024 * 1024
HEAD_BYTES = 4096

# Extension -> content types it may hold. Phones and cameras routinely mix up the
# MP4-family containers, so those accept each other.
ACCEPTED_TYPES: dict[str, frozenset[str]] = {
    "csv": frozenset({"csv"}),
    "json": frozenset({"json"}),
    "parquet": frozenset({"parquet"}),
    "xlsx": frozenset({"xlsx"}),
    "pdf": frozenset({"pdf"}),
    "docx": frozenset({"docx"}),
    "pptx": frozenset({"pptx"}),
    "html": frozenset({"html"}),
    "htm": frozenset({"html"}),
    "md": frozenset({"md"}),
    "txt": frozenset({"txt"}),
    "png": frozenset({"png"}),
    "jpg": frozenset({"jpeg"}),
    "jpeg": frozenset({"jpeg"}),
    "webp": frozenset({"webp"}),
    "gif": frozenset({"gif"}),
    "mp4": frozenset({"mp4", "mov"}),
    "mov": frozenset({"mov", "mp4"}),
    "mkv": frozenset({"mkv"}),
    "webm": frozenset({"webm"}),
    "mp3": frozenset({"mp3"}),
    "wav": frozenset({"wav"}),
    "m4a": frozenset({"m4a", "mp4"}),
    "flac": frozenset({"flac"}),
    "ogg": frozenset({"ogg"}),
}

# CSV, Markdown and plain text can't be told apart by content, so for text files the
# extension decides once the content is confirmed to be text.
_TEXT_TYPES = {
    "csv": "csv",
    "json": "json",
    "html": "html",
    "htm": "html",
    "md": "md",
    "txt": "txt",
}

_LABELS = {
    "ole": "a legacy or password-protected Office file",
    "zip": "a ZIP archive",
    "heic": "a HEIC/AVIF image",
    "avi": "AVI video",
}

_SIGNATURES = (
    (b"%PDF-", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),
    (b"fLaC", "flac"),
    (b"OggS", "ogg"),
)

_OFFICE_PARTS = {
    "word/document.xml": "docx",
    "ppt/presentation.xml": "pptx",
    "xl/workbook.xml": "xlsx",
}

_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
_CONTROL_BYTES = bytes(b for b in range(32) if b not in b"\t\n\r\f\x1b")


class ValidationFailed(Exception):
    """The file can't be accepted. The message is shown to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_file(
    path: Path, extension: str, *, max_unpacked_bytes: int, max_archive_entries: int
) -> str:
    """Return the detected type, or raise ValidationFailed with a readable reason."""
    with path.open("rb") as handle:
        head = handle.read(HEAD_BYTES)

    detected = _detect_binary(path, head, extension)
    if detected == "zip":
        detected = _inspect_zip(path, max_unpacked_bytes, max_archive_entries)
    if detected is None:
        detected = _detect_text(path, head, extension)

    if detected not in ACCEPTED_TYPES[extension]:
        label = _LABELS.get(detected, detected.upper())
        raise ValidationFailed(
            "type_mismatch", f"File is named .{extension} but its content is {label}."
        )
    return detected


def _detect_binary(path: Path, head: bytes, extension: str) -> str | None:
    for signature, kind in _SIGNATURES:
        if head.startswith(signature):
            return kind
    # Readers accept PDFs with a little junk before the header.
    if extension == "pdf" and b"%PDF-" in head[:1024]:
        return "pdf"
    if head[:4] == b"PAR1" and _tail(path, 4) == b"PAR1":
        return "parquet"
    if head[:4] == b"RIFF":
        riff = {b"WAVE": "wav", b"WEBP": "webp", b"AVI ": "avi"}.get(head[8:12])
        if riff:
            return riff
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm" if b"webm" in head else "mkv"
    return _detect_mp4_family(head) or _detect_mp3(head)


def _tail(path: Path, count: int) -> bytes:
    with path.open("rb") as handle:
        handle.seek(-min(count, path.stat().st_size), 2)
        return handle.read()


def _detect_mp4_family(head: bytes) -> str | None:
    # The file starts with a big-endian box size, so its first byte is zero.
    if head[:1] != b"\x00":
        return None
    box = head[4:8]
    if box in (b"moov", b"mdat", b"wide"):
        return "mov"
    if box != b"ftyp":
        return None
    brand = head[8:12]
    if brand == b"qt  ":
        return "mov"
    if brand in (b"M4A ", b"M4B "):
        return "m4a"
    if brand in (b"heic", b"heix", b"mif1", b"msf1", b"avif", b"avis"):
        return "heic"
    return "mp4"


def _detect_mp3(head: bytes) -> str | None:
    if head[:3] == b"ID3" and head[3:4] < b"\x10":
        return "mp3"
    if len(head) < 4 or head[0] != 0xFF or head[1] & 0xE0 != 0xE0:
        return None
    is_layer_3 = head[1] & 0x06 == 0x02 and head[1] & 0x18 != 0x08
    valid_rates = head[2] & 0xF0 != 0xF0 and head[2] & 0x0C != 0x0C
    return "mp3" if is_layer_3 and valid_rates else None


def _inspect_zip(path: Path, max_unpacked_bytes: int, max_entries: int) -> str:
    corrupt = ValidationFailed("corrupt_file", "File is damaged or incomplete.")
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > max_entries:
                raise ValidationFailed(
                    "archive_too_large", f"File contains more than {max_entries} internal parts."
                )
            if sum(entry.file_size for entry in entries) > max_unpacked_bytes:
                limit = max_unpacked_bytes // (1024 * 1024)
                raise ValidationFailed(
                    "archive_too_large", f"File unpacks to more than {limit} MB."
                )
            names = {entry.filename for entry in entries}
            kind = next((k for part, k in _OFFICE_PARTS.items() if part in names), "zip")
            # Reading every part catches damage and sizes that were lied about.
            # zipfile never reads past the declared size checked above.
            if kind != "zip" and archive.testzip() is not None:
                raise corrupt
            return kind
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise corrupt from exc


def _detect_text(path: Path, head: bytes, extension: str) -> str:
    encoding = _check_is_text(path, head, extension)
    # Any extension that isn't a text type is reported as a mismatch by the caller.
    kind = _TEXT_TYPES.get(extension, "plain text")
    if kind not in ("json", "html"):
        return kind

    start = head.decode(encoding, errors="ignore").lstrip().lower()
    if kind == "json" and not start.startswith(("{", "[")):
        raise ValidationFailed(
            "type_mismatch",
            "File is named .json but does not start with a JSON object or array.",
        )
    if kind == "html" and "<" not in start:
        raise ValidationFailed(
            "type_mismatch", f"File is named .{extension} but contains no HTML tags."
        )
    return kind


def _check_is_text(path: Path, head: bytes, extension: str) -> str:
    """Stream the whole file and return its encoding, or raise if it isn't text."""
    not_text = ValidationFailed(
        "type_mismatch", f"File is named .{extension} but its content is not a recognised format."
    )
    encoding = next((name for bom, name in _BOMS if head.startswith(bom)), None)
    decoder = codecs.getincrementaldecoder(encoding)() if encoding else None
    control = total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_BYTES):
            if decoder:
                try:
                    decoder.decode(chunk)
                except UnicodeDecodeError as exc:
                    raise not_text from exc
                continue
            if b"\x00" in chunk:
                raise not_text
            total += len(chunk)
            control += len(chunk) - len(chunk.translate(None, _CONTROL_BYTES))
    # Without a BOM, accept UTF-8 and legacy 8-bit encodings such as Excel's CSV export.
    if control * 100 > total:
        raise not_text
    return encoding or "utf-8"
