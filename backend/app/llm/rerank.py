import logging
import threading

from sentence_transformers import CrossEncoder

from app.llm.embeddings import BATCH_SIZE, load_options

logger = logging.getLogger(__name__)


class Reranker:
    def __init__(self, model_name: str) -> None:
        self._model = CrossEncoder(model_name, max_length=1024, **load_options())
        self._lock = threading.Lock()
        logger.info("loaded reranker %s on %s", model_name, self._model.device)

    def score(self, question: str, texts: list[str]) -> list[float]:
        """Score each text against the question, from 0 (unrelated) to 1."""
        with self._lock:
            scores = self._model.predict(
                [(question, text) for text in texts],
                batch_size=BATCH_SIZE,
                show_progress_bar=False,
            )
        return [float(score) for score in scores]
