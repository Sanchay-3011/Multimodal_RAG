"""Split a parsed document along its own structure."""

from collections.abc import Iterator
from typing import cast

from docling_core.transforms.chunker.doc_chunk import DocChunk
from docling_core.transforms.chunker.hierarchical_chunker import (
    ChunkingDocSerializer,
    ChunkingSerializerProvider,
)
from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer
from docling_core.transforms.serializer.markdown import MarkdownTableSerializer
from docling_core.types.doc.document import DoclingDocument

from app.ingestion.document import Chunk


class _MarkdownTables(ChunkingSerializerProvider):
    """Docling writes tables as sentences by default. Keep them as Markdown."""

    def get_serializer(self, doc: DoclingDocument) -> ChunkingDocSerializer:
        return ChunkingDocSerializer(doc=doc, table_serializer=MarkdownTableSerializer())


def chunk_document(
    document: DoclingDocument, tokenizer: BaseTokenizer, *, has_pages: bool
) -> list[Chunk]:
    """Chunk up to the tokenizer's limit. Long tables repeat their header in each chunk."""
    chunker = HybridChunker(tokenizer=tokenizer, serializer_provider=_MarkdownTables())
    chunks: list[Chunk] = []
    for item in cast(Iterator[DocChunk], chunker.chunk(document)):
        text = item.text.strip()
        if not text:
            continue
        pages = (
            [origin.page_no for part in item.meta.doc_items for origin in part.prov]
            if has_pages
            else []
        )
        chunks.append(
            Chunk(
                index=len(chunks),
                text=text,
                heading_path=list(item.meta.headings or []),
                page=min(pages, default=None),
                page_end=max(pages, default=None),
            )
        )
    return chunks
