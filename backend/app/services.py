"""Build the long-lived objects that the API needs. Loading the models takes a while."""

import logging
from dataclasses import dataclass

from app.config import Settings
from app.generation.answer import Answerer, Models
from app.generation.evidence import ImageReader
from app.llm.embeddings import Embedder
from app.llm.groq import GroqClient
from app.llm.rerank import Reranker
from app.retrieval.search import Searcher
from app.retrieval.sql_run import Limits
from app.retrieval.tables import TableSearcher
from app.storage.file_store import FileStore
from app.storage.vectors import IndexUnavailable, VectorStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Services:
    vectors: VectorStore
    searcher: Searcher
    answerer: Answerer
    llm: GroqClient


def create_vector_store(settings: Settings, embedder: Embedder) -> VectorStore:
    return VectorStore(
        settings.qdrant_url,
        settings.qdrant_collection,
        embedder.model_name,
        embedder.dimension,
    )


def create_services(settings: Settings) -> Services:
    embedder = Embedder(settings.embedding_model)
    vectors = create_vector_store(settings, embedder)
    try:
        vectors.prepare()
    except IndexUnavailable:
        # Uploads and status still work without it, and /health reports the problem.
        logger.warning("Qdrant is not reachable at %s", settings.qdrant_url)
    searcher = Searcher(
        settings.db_path,
        embedder,
        Reranker(settings.reranker_model),
        vectors,
        settings.search_candidates,
    )
    llm = GroqClient(settings.groq_api_key)
    return Services(vectors, searcher, create_answerer(settings, searcher, llm), llm)


def create_answerer(settings: Settings, searcher: Searcher, llm: GroqClient) -> Answerer:
    tables = TableSearcher(
        settings.db_path,
        FileStore(settings.data_dir),
        searcher,
        settings.sql_tables,
        Limits(settings.sql_timeout_seconds, settings.sql_memory_mb, settings.sql_max_rows),
    )
    models = Models(
        answer=settings.llm_model,
        rewrite=settings.llm_rewrite_model,
        sql=settings.llm_sql_model,
        router=settings.llm_router_model,
    )
    return Answerer(
        searcher,
        tables,
        llm,
        models,
        settings.answer_passages,
        ImageReader(FileStore(settings.data_dir), settings.answer_images),
    )
