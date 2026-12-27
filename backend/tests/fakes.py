"""In-memory stand-ins, so that unit tests need no models, network or Qdrant."""

import os
import time
import wave
from collections.abc import AsyncIterator, Callable, Sequence
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer
from pydantic import BaseModel

from app.ingestion.document import DOCUMENT_MODALITIES, Chunk, Modality, ParsedDocument
from app.ingestion.images import IMAGE_TYPES
from app.ingestion.media import Line, MediaTools
from app.ingestion.parse import DocumentParser, ParserConfig, _LazyReader, _read, _Request
from app.ingestion.recording import RecordingReader
from app.ingestion.tables import TABLE_TYPES
from app.llm.caption import Captioner
from app.llm.embeddings import Embedder
from app.llm.groq import GroqClient, LlmError, Message, Usage
from app.llm.rerank import Reranker
from app.llm.transcribe import Transcriber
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
    """Every line of the file is a chunk. Tables are loaded for real."""

    def __init__(self) -> None:
        super().__init__(ParserConfig("fake", 50, 10), 1)

    def parse(
        self, path: Path, kind: str, file_name: str, tables_path: Path, images_path: Path
    ) -> ParsedDocument:
        if kind in TABLE_TYPES | IMAGE_TYPES:
            request = _Request(path, kind, file_name, tables_path, images_path)
            return _read(request, _LazyReader(self._config))
        lines = path.read_text(encoding="utf-8").splitlines()
        return ParsedDocument([Chunk(i, line, [], None, None) for i, line in enumerate(lines)], 1)


class FakeVectors(VectorStore):
    def __init__(self) -> None:
        self.files: dict[tuple[str, str], list[Passage]] = {}
        self.modalities: dict[str, Modality] = {}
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
        self.modalities |= {f"{file_id}-{chunk.index}": chunk.modality for chunk in chunks}
        self.files[workspace_id, file_id] = [
            Passage(
                chunk_id=f"{file_id}-{chunk.index}",
                table_index=chunk.table_index,
                image=chunk.image,
                file_id=file_id,
                file_name=file_name,
                text=chunk.text,
                indexed_text=chunk.indexed_text(file_name),
                heading_path=chunk.heading_path,
                page=chunk.page,
                page_end=chunk.page_end,
                score=0.0,
                modality=chunk.modality,
                chunk_index=chunk.index,
                start_ms=chunk.start_ms,
                end_ms=chunk.end_ms,
                keyframes=chunk.keyframes,
            )
            for chunk in chunks
        ]

    def delete_file(self, workspace_id: str, file_id: str) -> None:
        self._check()
        self.files.pop((workspace_id, file_id), None)

    def get_chunks(self, workspace_id: str, file_id: str, indexes: Sequence[int]) -> list[Passage]:
        self._check()
        stored = self.files.get((workspace_id, file_id), [])
        return [item for item in stored if item.chunk_index in indexes]

    def search(
        self,
        workspace_id: str,
        question: str,
        embedding: list[float],
        limit: int,
        mode: SearchMode = "hybrid",
        modalities: tuple[Modality, ...] = DOCUMENT_MODALITIES,
        files: Sequence[str] | None = None,
    ) -> list[Passage]:
        self._check()
        found = [
            passage
            for (workspace, file_id), stored in self.files.items()
            if workspace == workspace_id and (files is None or file_id in files)
            for passage in stored
        ]
        return [p for p in found if self.modalities.get(p.chunk_id, "text") in modalities][:limit]


class FakeLlm(GroqClient):
    """Replays scripted replies and records what it was asked."""

    def __init__(self) -> None:
        super().__init__(None)
        self.replies: list[Sequence[str] | BaseModel | Exception] = []
        self.calls: list[tuple[str, list[Message]]] = []

    async def stream(self, model: str, messages: list[Message]) -> AsyncIterator[str | Usage]:
        self.calls.append((model, messages))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        assert not isinstance(reply, BaseModel)
        for piece in reply:
            yield piece
        yield Usage(100, 10)

    async def structured[T: BaseModel](
        self, model: str, messages: list[Message], reply: type[T]
    ) -> tuple[T, Usage]:
        self.calls.append((model, messages))
        scripted = self.replies.pop(0)
        if isinstance(scripted, Exception):
            raise scripted
        assert isinstance(scripted, reply)
        return scripted, Usage(100, 10)


class FakeCaptioner(Captioner):
    """Says what it is told to, and stops when it has no captions left."""

    def __init__(self) -> None:
        super().__init__(None, "vision-model")
        self.captions = ["a red pump"] * 10
        self.asked = 0

    def describe(self, paths: list[Path], done: Callable[[int, str], None]) -> LlmError | None:
        for position, path in enumerate(paths):
            assert path.exists()
            self.asked += 1
            if not self.captions:
                return LlmError("rate_limited", "Groq's rate limit is reached.", 900)
            done(position, self.captions.pop(0))
        return None


class FakeTranscriber(Transcriber):
    """Hears one line every ten seconds, for as long as the recording lasts."""

    def __init__(self) -> None:
        super().__init__("speech-model")
        self.calls = 0

    def transcribe(self, audio: Path) -> list[Line]:
        self.calls += 1
        with wave.open(str(audio)) as source:
            seconds = source.getnframes() // source.getframerate()
        return [
            Line(start_ms=at * 1000, end_ms=at * 1000 + 8000, text=f"Line {at}.")
            for at in range(0, seconds, 10)
        ]


class FakeRecordings(RecordingReader):
    """Runs the real ffmpeg, but not the speech model."""

    def __init__(self, max_minutes: int = 5, max_keyframes: int = 12) -> None:
        self.heard = FakeTranscriber()
        super().__init__(
            MediaTools("ffmpeg", "ffprobe", 60, max_minutes), self.heard, max_keyframes
        )


# Replacements for the parser's child process. They must be importable by name.


def crash(connection: Connection, config: ParserConfig) -> None:
    connection.recv()
    os._exit(3)


def hang(connection: Connection, config: ParserConfig) -> None:
    connection.recv()
    time.sleep(60)
