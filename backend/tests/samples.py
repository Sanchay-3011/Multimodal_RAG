"""Minimal content for each supported type."""

import io
import zipfile

WAV = b"RIFF\x10\x00\x00\x00WAVEfmt "
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def office(main_part: str, body: bytes = b"<xml/>") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(main_part, body)
    return buffer.getvalue()


def ftyp(brand: bytes) -> bytes:
    return b"\x00\x00\x00\x18ftyp" + brand + b"\x00" * 16


# (file name, content, expected type)
VALID: list[tuple[str, bytes, str]] = [
    ("a.csv", b"id,name\n001,Ann\n", "csv"),
    ("latin1.csv", "id,name\n1,Jos\u00e9\n".encode("cp1252"), "csv"),
    ("utf16.csv", "id,name\n1,Ann\n".encode("utf-16"), "csv"),
    ("a.json", b'\n {"a": 1}', "json"),
    ("bom.json", b'\xef\xbb\xbf[{"a": 1}]', "json"),
    ("a.parquet", b"PAR1" + b"\x00" * 20 + b"PAR1", "parquet"),
    ("a.xlsx", office("xl/workbook.xml"), "xlsx"),
    ("a.docx", office("word/document.xml"), "docx"),
    ("a.pptx", office("ppt/presentation.xml"), "pptx"),
    ("a.pdf", b"%PDF-1.7\n\x00\x01", "pdf"),
    ("junk-prefix.pdf", b"\r\n\x00%PDF-1.4\n", "pdf"),
    ("a.html", b"<!doctype html><p>hi</p>", "html"),
    ("a.htm", b"<p>hi</p>", "html"),
    ("a.md", b"# Title\n", "md"),
    ("a.txt", "na\u00efve \u65e5\u672c\u8a9e".encode(), "txt"),
    ("A.PNG", PNG, "png"),
    ("a.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16, "jpeg"),
    ("a.webp", b"RIFF\x10\x00\x00\x00WEBPVP8 ", "webp"),
    ("a.gif", b"GIF89a\x01\x00", "gif"),
    ("a.mp4", ftyp(b"isom"), "mp4"),
    ("a.mov", ftyp(b"qt  "), "mov"),
    ("a.m4a", ftyp(b"M4A "), "m4a"),
    ("a.mkv", b"\x1a\x45\xdf\xa3\x00matroska", "mkv"),
    ("a.webm", b"\x1a\x45\xdf\xa3\x00webm", "webm"),
    ("tagged.mp3", b"ID3\x04\x00\x00", "mp3"),
    ("bare.mp3", b"\xff\xfb\x90\x00" + b"\x00" * 16, "mp3"),
    ("a.wav", WAV, "wav"),
    ("a.flac", b"fLaC\x00\x00", "flac"),
    ("a.ogg", b"OggS\x00\x02", "ogg"),
]
