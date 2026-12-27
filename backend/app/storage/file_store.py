"""Raw files on disk. Names are always generated here, never taken from the user."""

import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

ORPHAN_AGE_SECONDS = 3600


class FileStore:
    def __init__(self, data_dir: Path) -> None:
        self._incoming = data_dir / "incoming"
        self._raw = data_dir / "raw"

    def create_dirs(self) -> None:
        self._incoming.mkdir(parents=True, exist_ok=True)
        self._raw.mkdir(parents=True, exist_ok=True)

    def new_incoming_path(self) -> Path:
        return self._incoming / f"{uuid.uuid4()}.part"

    def raw_path(self, file_id: str) -> Path:
        return self._raw / file_id

    def publish(self, incoming: Path, file_id: str) -> None:
        """Move a finished upload into place atomically."""
        incoming.replace(self.raw_path(file_id))

    def delete_raw(self, file_id: str) -> None:
        """Delete a raw file.

        Windows refuses while the worker has the file open. In that case the worker
        deletes it when it finds the record gone, and startup cleanup is the backstop.
        """
        try:
            self.raw_path(file_id).unlink(missing_ok=True)
        except PermissionError:
            logger.warning("raw file is in use, leaving it for cleanup file_id=%s", file_id)

    def remove_orphans(self, is_known: Callable[[str], bool]) -> int:
        """Remove old partial uploads and raw files that have no database record."""
        cutoff = time.time() - ORPHAN_AGE_SECONDS
        candidates = [
            *self._incoming.iterdir(),
            *(path for path in self._raw.iterdir() if not is_known(path.name)),
        ]
        removed = 0
        for path in candidates:
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                logger.warning("could not remove orphan %s", path.name, exc_info=True)
        return removed
