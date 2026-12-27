"""Document chunks in Qdrant. Every search and delete filters by workspace_id."""

import logging
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.ingestion.document import DOCUMENT_MODALITIES, Chunk, Modality

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 5
UPSERT_BATCH = 64
_DENSE = "dense"
_TEXT = "indexed_text"

SearchMode = Literal["dense", "hybrid"]


class IndexUnavailable(Exception):
    """Qdrant can't be reached or returned an error."""


class EmbeddingModelMismatch(Exception):
    """The collection was built with another embedding model."""


@dataclass(frozen=True)
class Passage:
    chunk_id: str
    table_index: int | None
    image: str | None
    modality: Modality
    chunk_index: int
    start_ms: int | None
    end_ms: int | None
    keyframes: list[str]
    file_id: str
    file_name: str
    text: str
    indexed_text: str
    heading_path: list[str]
    page: int | None
    page_end: int | None
    score: float


@contextmanager
def _translate_errors() -> Iterator[None]:
    try:
        yield
    except (ResponseHandlingException, UnexpectedResponse) as exc:
        raise IndexUnavailable(f"Qdrant request failed: {exc}") from exc


class VectorStore:
    def __init__(self, url: str, collection: str, embedding_model: str, dimension: int) -> None:
        self._client = QdrantClient(url=url, timeout=TIMEOUT_SECONDS, check_compatibility=False)
        self._collection = collection
        self._embedding_model = embedding_model
        self._dimension = dimension
        self._prepared = False
        self._lock = threading.Lock()

    def prepare(self) -> None:
        """Create the collection if needed and check that it matches our embedding model."""
        with self._lock:
            if not self._prepared:
                with _translate_errors():
                    self._create()
                    self._check_model()
                self._prepared = True

    def _create(self) -> None:
        if not self._client.collection_exists(self._collection):
            try:
                self._client.create_collection(
                    self._collection,
                    vectors_config={
                        _DENSE: models.VectorParams(
                            size=self._dimension, distance=models.Distance.COSINE
                        )
                    },
                    metadata={"embedding_model": self._embedding_model},
                )
            except UnexpectedResponse as exc:
                if exc.status_code != 409:  # the API and worker may both create it at once
                    raise
        # Creating an index that already exists does nothing.
        self._index(
            "workspace_id",
            models.KeywordIndexParams(type=models.KeywordIndexType.KEYWORD, is_tenant=True),
        )
        self._index("modality", models.PayloadSchemaType.KEYWORD)
        self._index("file_id", models.PayloadSchemaType.KEYWORD)
        self._index("chunk_index", models.PayloadSchemaType.INTEGER)
        self._index(
            _TEXT,
            models.TextIndexParams(
                type=models.TextIndexType.TEXT,
                lowercase=True,
                ascii_folding=True,
                stemmer=models.SnowballParams(
                    type=models.Snowball.SNOWBALL, language=models.SnowballLanguage.ENGLISH
                ),
                stopwords=models.Language.ENGLISH,
                scoring=True,
            ),
        )

    def _index(
        self, field: str, schema: models.PayloadSchemaType | models.PayloadSchemaParams
    ) -> None:
        self._client.create_payload_index(self._collection, field, schema, wait=True)

    def _check_model(self) -> None:
        metadata = self._client.get_collection(self._collection).config.metadata or {}
        built_with = metadata.get("embedding_model")
        if built_with != self._embedding_model:
            raise EmbeddingModelMismatch(
                f"Collection '{self._collection}' was built with {built_with}, but"
                f" EMBEDDING_MODEL is {self._embedding_model}. Switch back, or set a new"
                " QDRANT_COLLECTION and index the files again."
            )

    def is_reachable(self) -> bool:
        try:
            with _translate_errors():
                self._client.collection_exists(self._collection)
        except IndexUnavailable:
            return False
        return True

    def replace_file(
        self,
        workspace_id: str,
        file_id: str,
        file_name: str,
        chunks: list[Chunk],
        embeddings: list[list[float]],
    ) -> None:
        """Store a file's chunks, then drop leftovers from an earlier, longer version.

        Point IDs depend only on the file and position, so repeating this is harmless.
        """
        self.prepare()
        points = [
            models.PointStruct(
                id=str(uuid.uuid5(uuid.UUID(file_id), str(chunk.index))),
                vector={_DENSE: embedding},
                payload={
                    "workspace_id": workspace_id,
                    "file_id": file_id,
                    "file_name": file_name,
                    "modality": chunk.modality,
                    "page": chunk.page,
                    "page_end": chunk.page_end,
                    "heading_path": chunk.heading_path,
                    "chunk_index": chunk.index,
                    "table_index": chunk.table_index,
                    "image_path": chunk.image,
                    "start_ms": chunk.start_ms,
                    "end_ms": chunk.end_ms,
                    "keyframe_paths": chunk.keyframes,
                    "text": chunk.text,
                    _TEXT: chunk.indexed_text(file_name),
                },
            )
            for chunk, embedding in zip(chunks, embeddings, strict=True)
        ]
        with _translate_errors():
            for start in range(0, len(points), UPSERT_BATCH):
                self._client.upsert(
                    self._collection, points[start : start + UPSERT_BATCH], wait=True
                )
            leftovers = models.FieldCondition(
                key="chunk_index", range=models.Range(gte=len(points))
            )
            self._delete([*_file_filter(workspace_id, file_id), leftovers])

    def delete_file(self, workspace_id: str, file_id: str) -> None:
        self.prepare()
        with _translate_errors():
            self._delete(_file_filter(workspace_id, file_id))

    def _delete(self, conditions: list[models.Condition]) -> None:
        self._client.delete(
            self._collection,
            models.FilterSelector(filter=models.Filter(must=conditions)),
            wait=True,
        )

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
        """Search a workspace, or only some of its files."""
        self.prepare()
        everything: list[models.Condition] = [
            _equals("workspace_id", workspace_id),
            _one_of("modality", modalities),
        ]
        chosen = [_one_of("file_id", files)] if files is not None else []
        scope = models.Filter(must=[*everything, *chosen])
        dense = models.Prefetch(query=embedding, using=_DENSE, filter=scope, limit=limit)
        keywords = models.Prefetch(
            query=models.TextQuery(text=question),
            using=_TEXT,
            filter=scope,
            # Judge how rare a word is within this workspace, not across all of them.
            params=models.SearchParams(
                idf=models.IdfCorpusParams(corpus=models.Filter(must=everything))
            ),
            limit=limit,
        )
        with _translate_errors():
            points = self._client.query_points(
                self._collection,
                prefetch=[dense, keywords] if mode == "hybrid" else [dense],
                query=models.RrfQuery(rrf=models.Rrf()),
                query_filter=scope,
                limit=limit,
                with_payload=True,
            ).points
        return [_passage(point) for point in points]

    def get_chunks(self, workspace_id: str, file_id: str, indexes: Sequence[int]) -> list[Passage]:
        """Read chunks of a file by their position."""
        self.prepare()
        wanted = models.FieldCondition(key="chunk_index", match=models.MatchAny(any=list(indexes)))
        with _translate_errors():
            points, _ = self._client.scroll(
                self._collection,
                scroll_filter=models.Filter(must=[*_file_filter(workspace_id, file_id), wanted]),
                limit=len(indexes),
                with_payload=True,
            )
        return sorted((_passage(point) for point in points), key=lambda item: item.chunk_index)


def _equals(key: str, value: str) -> models.FieldCondition:
    return models.FieldCondition(key=key, match=models.MatchValue(value=value))


def _one_of(key: str, values: Sequence[str]) -> models.FieldCondition:
    return models.FieldCondition(key=key, match=models.MatchAny(any=list(values)))


def _file_filter(workspace_id: str, file_id: str) -> list[models.Condition]:
    return [_equals("workspace_id", workspace_id), _equals("file_id", file_id)]


def _passage(point: models.ScoredPoint | models.Record) -> Passage:
    payload = point.payload or {}
    return Passage(
        chunk_id=str(point.id),
        table_index=payload.get("table_index"),
        image=payload.get("image_path"),
        modality=payload["modality"],
        chunk_index=payload["chunk_index"],
        start_ms=payload.get("start_ms"),
        end_ms=payload.get("end_ms"),
        keyframes=payload.get("keyframe_paths") or [],
        file_id=payload["file_id"],
        file_name=payload["file_name"],
        text=payload["text"],
        indexed_text=payload[_TEXT],
        heading_path=payload["heading_path"],
        page=payload["page"],
        page_end=payload["page_end"],
        score=point.score if isinstance(point, models.ScoredPoint) else 0.0,
    )
