"""Raw files on disk. Names are always generated here, never taken from the user."""

import logging
import shutil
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
        self._tables = data_dir / "tables"
        self._images = data_dir / "images"
        self._work = data_dir / "work"

    def create_dirs(self) -> None:
        self._incoming.mkdir(parents=True, exist_ok=True)
        self._raw.mkdir(parents=True, exist_ok=True)
        self._tables.mkdir(parents=True, exist_ok=True)
        self._images.mkdir(parents=True, exist_ok=True)
        self._work.mkdir(parents=True, exist_ok=True)

    def new_incoming_path(self) -> Path:
        return self._incoming / f"{uuid.uuid4()}.part"

    def raw_path(self, file_id: str) -> Path:
        return self._raw / file_id

    def tables_path(self, name: str) -> Path:
        return self._tables / name

    def images_path(self, name: str) -> Path:
        return self._images / name

    def work_path(self, file_id: str) -> Path:
        """A folder for finished steps of a long job, so that a retry can go on from there."""
        return self._work / file_id

    def delete_work(self, file_id: str) -> None:
        shutil.rmtree(self.work_path(file_id), ignore_errors=True)

    def delete_derived(self, prefix: str) -> None:
        """Delete the table and image files whose name starts with this.

        A name is the file ID and the claim token of the job that made it. Each job makes
        its own, because Windows can't replace a file that a query has open.
        """
        for path in [*self._tables.glob(f"{prefix}*"), *self._images.glob(f"{prefix}*")]:
            try:
                path.unlink(missing_ok=True)
            except PermissionError:
                logger.warning("file is in use, leaving it for cleanup %s", path.name)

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

    def remove_orphans(
        self, is_known: Callable[[str], bool], is_current: Callable[[str], bool]
    ) -> int:
        """Remove old partial uploads, and stored files the database doesn't know."""
        cutoff = time.time() - ORPHAN_AGE_SECONDS
        candidates = [
            *self._incoming.iterdir(),
            *(path for path in self._raw.iterdir() if not is_known(path.name)),
            *(path for path in self._tables.iterdir() if not is_current(path.name)),
            *(path for path in self._images.iterdir() if not is_current(path.name)),
        ]
        removed = 0
        for path in candidates:
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                logger.warning("could not remove orphan %s", path.name, exc_info=True)
        for folder in self._work.iterdir():
            if not is_known(folder.name):
                self.delete_work(folder.name)
                removed += 1
        return removed
