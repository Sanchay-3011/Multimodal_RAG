import logging
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from app.ingestion.document import DOCUMENT_MODALITIES, Modality
from app.llm.embeddings import Embedder
from app.llm.rerank import Reranker
from app.storage import metadata
from app.storage.db import connect
from app.storage.vectors import Passage, SearchMode, VectorStore

logger = logging.getLogger(__name__)


RECORDINGS_WITH_NEIGHBOURS = 2


class Searcher:
    def __init__(
        self,
        db_path: Path,
        embedder: Embedder,
        reranker: Reranker,
        vectors: VectorStore,
        candidates: int,
    ) -> None:
        self._db_path = db_path
        self._embedder = embedder
        self._reranker = reranker
        self._vectors = vectors
        self._candidates = candidates

    def search(
        self,
        workspace_id: str,
        question: str,
        limit: int,
        *,
        mode: SearchMode = "hybrid",
        rerank: bool = True,
        modalities: tuple[Modality, ...] = DOCUMENT_MODALITIES,
        files: Sequence[str] | None = None,
    ) -> list[Passage]:
        """Find the best passages. Blocking, so call it from a worker thread."""
        started = time.perf_counter()
        embedding = self._embedder.embed_query(question)
        found = self._vectors.search(
            workspace_id, question, embedding, self._candidates, mode, modalities, files
        )
        passages = self._only_ready(workspace_id, found)
        if rerank and passages:
            scores = self._reranker.score(question, [item.indexed_text for item in passages])
            passages = sorted(
                (replace(item, score=score) for item, score in zip(passages, scores, strict=True)),
                key=lambda item: item.score,
                reverse=True,
            )
        passages = passages[:limit]
        logger.info(
            "search modalities=%s workspace=%s found=%d kept=%s latency_ms=%d",
            modalities,
            workspace_id,
            len(found),
            [(item.chunk_id, round(item.score, 4)) for item in passages],
            (time.perf_counter() - started) * 1000,
        )
        return passages

    def neighbours(self, workspace_id: str, passages: list[Passage]) -> list[Passage]:
        """Read the pieces before and after the best recordings, as answers cross cuts."""
        have = {(item.file_id, item.chunk_index) for item in passages}
        recordings = [item for item in passages if item.modality in ("video", "audio")]
        found: list[Passage] = []
        for item in recordings[:RECORDINGS_WITH_NEIGHBOURS]:
            near = [
                index
                for index in (item.chunk_index - 1, item.chunk_index + 1)
                if index >= 0 and (item.file_id, index) not in have
            ]
            if near:
                have |= {(item.file_id, index) for index in near}
                found += self._vectors.get_chunks(workspace_id, item.file_id, near)
        return found

    def _only_ready(self, workspace_id: str, found: list[Passage]) -> list[Passage]:
        """Skip files that are deleted or still being indexed. SQLite is the authority."""
        with connect(self._db_path) as conn:
            ready = metadata.ready_file_ids(conn, workspace_id, {item.file_id for item in found})
        return [item for item in found if item.file_id in ready]
