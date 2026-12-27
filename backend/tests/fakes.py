"""In-memory stand-ins, so that unit tests need no models, network or Qdrant."""

import os
import time
from collections.abc import AsyncIterator, Sequence
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer

from app.ingestion.document import Chunk, ParsedDocument
from app.ingestion.parse import DocumentParser, ParserConfig
from app.llm.embeddings import Embedder
from app.llm.groq import GroqClient, Message, Usage
from app.llm.rerank import Reranker
from app.storage.vectors import IndexUnavailable, Passage, SearchMode, VectorStore

DIMENSION = 64


class WordTokenizer(BaseTokenizer):
    limit: int = 50

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def get_max_tokens(self) -> int:
        return self.limit

    def get_tokenizer(self) -> Any:
        return self.count_tokens


class FakeEmbedder(Embedder):
    """Texts that share words get similar vectors."""

    def __init__(self) -> None:
        self.model_name = "fake"
        self.dimension = DIMENSION

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        vector = [0.01] * DIMENSION
        for word in text.lower().split():
            vector[sum(word.encode()) % DIMENSION] += 1.0
        return vector


class FakeReranker(Reranker):
    def __init__(self) -> None:
        pass

    def score(self, question: str, texts: list[str]) -> list[float]:
        words = set(question.lower().split())
        return [len(words & set(text.lower().split())) / len(words) for text in texts]


class FakeParser(DocumentParser):
    """Every line of the file is a chunk."""

    def __init__(self) -> None:
        super().__init__(ParserConfig("fake", 50, 10), 1)

    def parse(self, path: Path, kind: str) -> ParsedDocument:
        lines = path.read_text(encoding="utf-8").splitlines()
        return ParsedDocument([Chunk(i, line, [], None, None) for i, line in enumerate(lines)], 1)


class FakeVectors(VectorStore):
    def __init__(self) -> None:
        self.files: dict[tuple[str, str], list[Passage]] = {}
        self.available = True

    def _check(self) -> None:
        if not self.available:
            raise IndexUnavailable("down")

    def prepare(self) -> None:
        self._check()

    def is_reachable(self) -> bool:
        return self.available

    def replace_file(
        self,
        workspace_id: str,
        file_id: str,
        file_name: str,
        chunks: list[Chunk],
        embeddings: list[list[float]],
    ) -> None:
        self._check()
        self.files[workspace_id, file_id] = [
            Passage(
                chunk_id=f"{file_id}-{chunk.index}",
                file_id=file_id,
                file_name=file_name,
                text=chunk.text,
                indexed_text=chunk.indexed_text(file_name),
                heading_path=chunk.heading_path,
                page=chunk.page,
                page_end=chunk.page_end,
                score=0.0,
            )
            for chunk in chunks
        ]

    def delete_file(self, workspace_id: str, file_id: str) -> None:
        self._check()
        self.files.pop((workspace_id, file_id), None)

    def search(
        self,
        workspace_id: str,
        question: str,
        embedding: list[float],
        limit: int,
        mode: SearchMode = "hybrid",
    ) -> list[Passage]:
        self._check()
        found = [p for (ws, _), stored in self.files.items() if ws == workspace_id for p in stored]
        return found[:limit]


class FakeLlm(GroqClient):
    """Replays scripted replies and records what it was asked."""

    def __init__(self) -> None:
        super().__init__(None)
        self.replies: list[Sequence[str] | Exception] = []
        self.calls: list[tuple[str, list[Message]]] = []

    async def stream(self, model: str, messages: list[Message]) -> AsyncIterator[str | Usage]:
        self.calls.append((model, messages))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        for piece in reply:
            yield piece
        yield Usage(100, 10)


# Replacements for the parser's child process. They must be importable by name.


def crash(connection: Connection, config: ParserConfig) -> None:
    connection.recv()
    os._exit(3)


def hang(connection: Connection, config: ParserConfig) -> None:
    connection.recv()
    time.sleep(60)
