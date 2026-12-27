import logging
import threading
import time

import torch
from sentence_transformers import SentenceTransformer

logger = logging.getLogger(__name__)

BATCH_SIZE = 8


def load_options() -> dict[str, object]:
    """Use half precision on a GPU. It halves the memory and is as accurate for search."""
    if torch.cuda.is_available():
        return {"device": "cuda", "model_kwargs": {"dtype": torch.float16}}
    return {"device": "cpu"}


class Embedder:
    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        self._model = SentenceTransformer(model_name, **load_options())  # type: ignore[arg-type]
        self._lock = threading.Lock()  # the model isn't safe to call from several threads
        dimension = self._model.get_embedding_dimension()
        if dimension is None:
            raise RuntimeError(f"{model_name} does not report its embedding size")
        self.dimension: int = dimension
        logger.info("loaded embedding model %s on %s", model_name, self._model.device)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        started = time.perf_counter()
        vectors = self._encode(texts, prompt_name=None)
        logger.info("embedded %d chunks in %.1fs", len(texts), time.perf_counter() - started)
        return vectors

    def embed_query(self, text: str) -> list[float]:
        # Some models expect an instruction in front of queries but not documents.
        prompt_name = "query" if self._model.prompts.get("query") else None
        return self._encode([text], prompt_name)[0]

    def _encode(self, texts: list[str], prompt_name: str | None) -> list[list[float]]:
        with self._lock:
            vectors = self._model.encode(
                texts,
                batch_size=BATCH_SIZE,
                prompt_name=prompt_name,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        result: list[list[float]] = vectors.tolist()
        return result
