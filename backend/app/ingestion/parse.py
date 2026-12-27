"""Parse documents in a child process.

Parsers handle untrusted files with native code, so they can crash or hang. Running them
in a separate process means that fails one job instead of stopping the worker.
"""

import hashlib
import io
import logging
import multiprocessing
import signal
from dataclasses import dataclass, replace
from multiprocessing.context import SpawnProcess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.ingestion.detect import BOMS, ValidationFailed
from app.ingestion.document import Chunk, ParsedDocument, ParsedImage, TableInfo

if TYPE_CHECKING:
    # Pipe ends have a different class on Windows and Linux. This is their shared base.
    from multiprocessing.connection import _ConnectionBase

    from docling_core.types.doc.document import DoclingDocument

logger = logging.getLogger(__name__)

SEARCHABLE_TYPES = frozenset({"pdf", "docx", "pptx", "html", "md", "txt"})
_TYPES_WITH_PAGES = frozenset({"pdf", "pptx"})


@dataclass(frozen=True)
class ParserConfig:
    tokenizer_model: str
    chunk_max_tokens: int
    max_pages: int
    max_figures: int = 10


@dataclass(frozen=True)
class _Request:
    path: Path
    kind: str
    file_name: str
    tables_path: Path
    images_path: Path  # image N is stored at this path with ".N.jpg" added


@dataclass(frozen=True)
class _Failure:
    code: str
    message: str


class DocumentParser:
    """Owns the child process. It stays alive between files so its models load once."""

    def __init__(self, config: ParserConfig, timeout_seconds: float) -> None:
        self._config = config
        self._timeout = timeout_seconds
        self._process: SpawnProcess | None = None
        self._connection: _ConnectionBase[Any, Any] | None = None

    def parse(
        self, path: Path, kind: str, file_name: str, tables_path: Path, images_path: Path
    ) -> ParsedDocument:
        """Read a file. Its tables go to a new DuckDB file, and its images to JPEG files."""
        connection = self._start()
        try:
            connection.send(_Request(path, kind, file_name, tables_path, images_path))
            if not connection.poll(self._timeout):
                self.close()
                minutes = self._timeout / 60
                raise ValidationFailed(
                    "parse_timeout", f"Reading the file took longer than {minutes:g} minutes."
                )
            reply = connection.recv()
        except (EOFError, OSError) as exc:
            self.close()
            raise ValidationFailed(
                "parse_failed", "The file crashed the document reader. It may be damaged."
            ) from exc
        if isinstance(reply, _Failure):
            raise ValidationFailed(reply.code, reply.message)
        assert isinstance(reply, ParsedDocument)  # noqa: S101
        return reply

    def close(self) -> None:
        if self._connection:
            self._connection.close()
        if self._process:
            self._process.kill()
            self._process.join()
        self._connection = self._process = None

    def _start(self) -> "_ConnectionBase[Any, Any]":
        if self._connection and self._process and self._process.is_alive():
            return self._connection
        self.close()
        context = multiprocessing.get_context("spawn")
        ours, theirs = context.Pipe()
        self._process = context.Process(target=_serve, args=(theirs, self._config), daemon=True)
        self._process.start()
        theirs.close()  # so that recv() fails, rather than hangs, if the child dies
        self._connection = ours
        return ours


def _serve(connection: "_ConnectionBase[Any, Any]", config: ParserConfig) -> None:
    """Child process: answer requests until the worker goes away."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the worker decides when to stop
    logging.basicConfig(level=logging.WARNING)
    documents = _LazyReader(config)
    while True:
        try:
            request: _Request = connection.recv()
        except EOFError:
            return
        try:
            connection.send(_read(request, documents))
        except ValidationFailed as exc:
            connection.send(_Failure(exc.code, exc.message))
        except Exception:
            logger.exception("could not parse %s", request.path.name)
            connection.send(
                _Failure("parse_failed", "The file could not be read. It may be damaged.")
            )


class _LazyReader:
    """Loading the document models takes seconds, and tables don't need them."""

    def __init__(self, config: ParserConfig) -> None:
        self._config = config
        self._reader: _Reader | None = None

    def read(self, request: _Request) -> ParsedDocument:
        self._reader = self._reader or _Reader(self._config)
        return self._reader.read(request)


def _read(request: _Request, documents: _LazyReader) -> ParsedDocument:
    from app.ingestion.images import IMAGE_TYPES, open_image, read_text, save_image
    from app.ingestion.tables import TABLE_TYPES, NotTabular, load_tables

    if request.kind in IMAGE_TYPES:
        target = image_file(request.images_path, 0)
        save_image(open_image(request.path), target)
        return ParsedDocument([], None, images=[ParsedImage(target.name, read_text(target))])
    if request.kind in TABLE_TYPES:
        try:
            tables = load_tables(request.path, request.kind, request.file_name, request.tables_path)
        except NotTabular:
            return documents.read(replace(request, kind="txt"))
        return ParsedDocument(_cards(tables), None, tables)
    return documents.read(request)


def image_file(images_path: Path, number: int) -> Path:
    return images_path.with_name(f"{images_path.name}.{number}.jpg")


def _cards(tables: list[TableInfo], start: int = 0) -> list[Chunk]:
    return [
        Chunk(
            index=start + number,
            text=table.describe(),
            heading_path=[table.sheet] if table.sheet else [],
            page=table.page,
            page_end=table.page,
            modality="table",
            table_index=number,
        )
        for number, table in enumerate(tables)
    ]


class _Reader:
    """Runs inside the child process, which is why the heavy imports are local."""

    def __init__(self, config: ParserConfig) -> None:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            HeadingHierarchyOptions,
            PdfPipelineOptions,
            RapidOcrOptions,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling_core.transforms.chunker.tokenizer.huggingface import HuggingFaceTokenizer
        from transformers import AutoTokenizer

        self._config = config
        # Remote and local resource fetching are off by default, so HTML and Markdown
        # can't make us read other files or URLs.
        self._converter = DocumentConverter(
            allowed_formats=[
                InputFormat.PDF,
                InputFormat.DOCX,
                InputFormat.PPTX,
                InputFormat.HTML,
                InputFormat.MD,
            ],
            format_options={
                InputFormat.PDF: PdfFormatOption(
                    # The PyTorch version of this OCR model can't be loaded safely.
                    pipeline_options=PdfPipelineOptions(
                        ocr_options=RapidOcrOptions(backend="onnxruntime"),
                        # Off by default, which leaves chunks without their parent heading.
                        heading_hierarchy_options=HeadingHierarchyOptions(enabled=True),
                        generate_picture_images=True,
                        images_scale=2.0,
                    )
                )
            },
        )
        self._tokenizer = HuggingFaceTokenizer(
            tokenizer=AutoTokenizer.from_pretrained(config.tokenizer_model),
            max_tokens=config.chunk_max_tokens,
        )

    def read(self, request: _Request) -> ParsedDocument:
        from app.ingestion.chunk import chunk_document
        from app.ingestion.tables import DocumentTable, load_document_tables

        path, kind = request.path, request.kind
        if kind == "pdf":
            _check_pdf(path, self._config.max_pages)
        document = _plain_text(path) if kind == "txt" else self._convert(path, kind)

        has_pages = kind in _TYPES_WITH_PAGES
        page_count = len(document.pages) if has_pages else None
        if page_count and page_count > self._config.max_pages:
            raise _too_many_pages(page_count, self._config.max_pages)
        chunks = chunk_document(document, self._tokenizer, has_pages=has_pages)
        images, notes = self._figures(document, request.images_path, has_pages)
        if not chunks and not images:
            raise ValidationFailed("no_text", "No readable text was found in the file.")
        found = [
            DocumentTable(
                [[cell.text for cell in row] for row in table.data.grid],
                table.prov[0].page_no if has_pages and table.prov else None,
            )
            for table in document.tables
        ]
        tables = load_document_tables(found, request.file_name, request.tables_path)
        cards = _cards(tables, start=len(chunks))
        return ParsedDocument(chunks + cards, page_count, tables or None, images, notes)

    def _figures(
        self, document: "DoclingDocument", images_path: Path, has_pages: bool
    ) -> tuple[list[ParsedImage], list[str]]:
        """Store the document's figures, up to the limit, with where each was found."""
        from docling_core.types.doc.items.picture.picture import PictureItem
        from docling_core.types.doc.items.text import SectionHeaderItem, TitleItem

        from app.ingestion.images import MIN_FIGURE_SIDE, read_text, save_image

        found: list[ParsedImage] = []
        headings: dict[int, str] = {}
        seen: set[bytes] = set()
        skipped = 0
        for item, _ in document.iterate_items():
            if isinstance(item, TitleItem | SectionHeaderItem):
                level = item.level if isinstance(item, SectionHeaderItem) else 0
                headings = {key: text for key, text in headings.items() if key < level}
                headings[level] = item.text
            if not isinstance(item, PictureItem):
                continue
            image = item.get_image(document)
            if image is None or min(image.size) < MIN_FIGURE_SIDE:
                continue
            pixels = hashlib.sha256(image.tobytes()).digest()
            if pixels in seen:  # such as a logo on every page
                continue
            seen.add(pixels)
            if len(found) == self._config.max_figures:
                skipped += 1
                continue
            target = image_file(images_path, len(found))
            save_image(image, target)
            found.append(
                ParsedImage(
                    name=target.name,
                    text=read_text(target),
                    caption=item.caption_text(document),
                    heading_path=[headings[key] for key in sorted(headings)],
                    page=item.prov[0].page_no if has_pages and item.prov else None,
                )
            )
        limit = self._config.max_figures
        notes = [f"{skipped} figures were left out. The limit is {limit}."] if skipped else []
        return found, notes

    def _convert(self, path: Path, kind: str) -> "DoclingDocument":
        from docling.datamodel.base_models import DocumentStream

        content = path.read_bytes()
        if kind == "md":
            content = decode_text(content).encode()
        # Stored files have generated names, so give Docling one with an extension.
        stream = DocumentStream(name=f"document.{kind}", stream=io.BytesIO(content))
        return self._converter.convert(stream).document


def _too_many_pages(count: int, limit: int) -> ValidationFailed:
    return ValidationFailed("too_many_pages", f"The file has {count} pages. The limit is {limit}.")


def _check_pdf(path: Path, max_pages: int) -> None:
    """Catch locked, broken and huge PDFs before the slow parsing starts."""
    import pypdfium2

    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as exc:
        if "password" in str(exc).lower():
            raise ValidationFailed(
                "password_protected", "The PDF is password-protected. Remove the password first."
            ) from exc
        raise ValidationFailed("corrupt_file", "The PDF is damaged or incomplete.") from exc
    try:
        count = len(document)
    finally:
        document.close()
    if count > max_pages:
        raise _too_many_pages(count, max_pages)


def _plain_text(path: Path) -> "DoclingDocument":
    """Plain text has no markup, so blank lines are its only structure."""
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.labels import DocItemLabel

    document = DoclingDocument(name="document")
    text = decode_text(path.read_bytes()).replace("\r\n", "\n")
    for paragraph in text.split("\n\n"):
        if paragraph.strip():
            document.add_text(label=DocItemLabel.PARAGRAPH, text=paragraph.strip())
    return document


def decode_text(content: bytes) -> str:
    """Decode UTF-8, UTF-16 with a byte order mark, or a legacy Windows file."""
    for bom, encoding in BOMS:
        if content.startswith(bom):
            return content.decode(encoding, errors="replace")
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")
