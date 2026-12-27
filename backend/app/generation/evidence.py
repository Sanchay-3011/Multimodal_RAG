"""Load the pictures behind image passages, so the answer model can look at them."""

import logging
from collections.abc import Sequence

from app.retrieval.tables import TableAnswer
from app.storage.file_store import FileStore
from app.storage.vectors import Passage

logger = logging.getLogger(__name__)

Images = dict[str, bytes]  # by name, in the order they are attached


MAX_KEYFRAMES = 3  # of one piece of a video


def pictures(passage: Passage) -> list[str]:
    return [passage.image] if passage.image else passage.keyframes


class ImageReader:
    def __init__(self, store: FileStore, limit: int) -> None:
        self._store = store
        self._limit = limit

    def read(self, sources: Sequence[Passage | TableAnswer]) -> Images:
        """Read the images of the best passages. Blocking, so call it from a thread."""
        names = [
            name
            for item in sources
            if isinstance(item, Passage)
            for name in pictures(item)[:MAX_KEYFRAMES]
        ]
        images: Images = {}
        for name in list(dict.fromkeys(names))[: self._limit]:
            try:
                images[name] = self._store.images_path(name).read_bytes()
            except OSError:
                logger.warning("image is missing %s", name)
        return images
