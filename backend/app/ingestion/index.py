from pathlib import Path

from app.ingestion.detect import ValidationFailed
from app.ingestion.document import ParsedDocument
from app.ingestion.parse import SEARCHABLE_TYPES, DocumentParser
from app.ingestion.tables import TABLE_TYPES
from app.llm.embeddings import Embedder
from app.storage.metadata import ClaimedJob
from app.storage.vectors import VectorStore


def index_file(
    job: ClaimedJob,
    path: Path,
    kind: str,
    tables_path: Path,
    parser: DocumentParser,
    embedder: Embedder,
    vectors: VectorStore,
) -> ParsedDocument:
    """Parse, embed and store one file. Safe to repeat: it replaces the file's old chunks."""
    if kind not in SEARCHABLE_TYPES | TABLE_TYPES:
        raise ValidationFailed(
            "not_supported_yet",
            f"{kind.upper()} files can't be searched yet. Upload it again once they are supported.",
        )
    parsed = parser.parse(path, kind, job.file_name, tables_path)
    embeddings = embedder.embed_documents(
        [chunk.indexed_text(job.file_name) for chunk in parsed.chunks]
    )
    vectors.replace_file(job.workspace_id, job.file_id, job.file_name, parsed.chunks, embeddings)
    return parsed
