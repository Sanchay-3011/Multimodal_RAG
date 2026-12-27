from dataclasses import replace
from pathlib import Path

from app.ingestion.captions import CaptionStore, image_chunks
from app.ingestion.detect import ValidationFailed
from app.ingestion.document import ParsedDocument
from app.ingestion.images import IMAGE_TYPES
from app.ingestion.media import MEDIA_TYPES
from app.ingestion.parse import DocumentParser
from app.ingestion.recording import Progress, RecordingReader
from app.llm.embeddings import Embedder
from app.storage.metadata import ClaimedJob
from app.storage.vectors import VectorStore


def index_file(
    job: ClaimedJob,
    path: Path,
    kind: str,
    tables_path: Path,
    images_path: Path,
    work_path: Path,
    parser: DocumentParser,
    recordings: RecordingReader,
    progress: Progress,
    captions: CaptionStore,
    embedder: Embedder,
    vectors: VectorStore,
) -> ParsedDocument:
    """Parse, embed and store one file. Safe to repeat: it replaces the file's old chunks."""
    if kind in MEDIA_TYPES:
        parsed = recordings.read(path, kind, work_path, images_path, captions, progress)
    else:
        parsed = parser.parse(path, kind, job.file_name, tables_path, images_path)
    if parsed.images:
        parsed = _add_images(parsed, kind, images_path.parent, captions)
    embeddings = embedder.embed_documents(
        [chunk.indexed_text(job.file_name) for chunk in parsed.chunks]
    )
    vectors.replace_file(job.workspace_id, job.file_id, job.file_name, parsed.chunks, embeddings)
    return parsed


def _add_images(
    parsed: ParsedDocument, kind: str, folder: Path, captions: CaptionStore
) -> ParsedDocument:
    texts, error = captions.describe([folder / image.name for image in parsed.images])
    if error and kind in IMAGE_TYPES:
        # Without a caption, most images could never be found.
        raise ValidationFailed(
            error.code, f"The image could not be described. {error.message} Then upload it again."
        )
    notes = list(parsed.notes)
    if error:
        # The rest of the document is still useful, so say what is missing.
        missing = texts.count(None)
        notes.append(
            f"{missing} of {len(texts)} figures have no description, so they may not be found."
            f" {error.message}"
        )
    chunks = parsed.chunks + image_chunks(parsed.images, texts, start=len(parsed.chunks))
    return replace(parsed, chunks=chunks, notes=notes)
