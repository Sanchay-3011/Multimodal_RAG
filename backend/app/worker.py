"""Ingestion worker. Runs as its own process: python -m app.worker"""

import logging
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from app.config import Settings
from app.ingestion.detect import ValidationFailed, validate_file
from app.storage import metadata
from app.storage.db import connect, init_db, transaction
from app.storage.file_store import FileStore
from app.storage.metadata import ClaimedJob

logger = logging.getLogger(__name__)


class Worker:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._store = FileStore(settings.data_dir)
        self._lease_ms = int(settings.worker_lease_seconds * 1000)

    def prepare(self) -> None:
        """Set up storage and clear out leftovers from earlier crashes."""
        self._store.create_dirs()
        init_db(self._settings.db_path)
        with connect(self._settings.db_path) as conn:
            removed = self._store.remove_orphans(lambda name: metadata.file_exists(conn, name))
        if removed:
            logger.info("removed %d orphaned files", removed)

    def run(self, stop: threading.Event) -> None:
        logger.info("worker started, data in %s", self._settings.data_dir)
        while not stop.is_set():
            try:
                worked = self.run_once()
            except Exception:
                # The job keeps its lease and is picked up again when that expires.
                logger.exception("worker iteration failed")
                worked = False
            if not worked:
                stop.wait(self._settings.worker_poll_seconds)
        logger.info("worker stopped")

    def run_once(self) -> bool:
        """Process one job. Returns False if there was nothing to do."""
        max_attempts = self._settings.worker_max_attempts
        with transaction(self._settings.db_path) as conn:
            exhausted = metadata.fail_exhausted_jobs(conn, max_attempts)
            job = metadata.claim_next_job(conn, self._lease_ms, max_attempts)
        if exhausted:
            logger.error("gave up on %d jobs after %d attempts", exhausted, max_attempts)
        if job is None:
            return False
        logger.info("job started job_id=%s file_id=%s attempt=%d", *_ids(job), job.attempts)
        with self._heartbeat(job):
            self._process(job)
        return True

    def _process(self, job: ClaimedJob) -> None:
        try:
            detected_type = validate_file(
                self._store.raw_path(job.file_id),
                job.extension,
                max_unpacked_bytes=self._settings.max_unpacked_bytes,
                max_archive_entries=self._settings.max_archive_entries,
            )
        except ValidationFailed as exc:
            self._fail(job, exc.code, exc.message)
        except FileNotFoundError:
            self._fail(job, "file_missing", "The stored file is missing. Upload it again.")
        except Exception:
            logger.exception("job crashed job_id=%s file_id=%s", *_ids(job))
            self._fail(
                job,
                "internal_error",
                "Unexpected error while processing. Upload it again to retry.",
            )
        else:
            with transaction(self._settings.db_path) as conn:
                owned = metadata.mark_ready(conn, job, detected_type)
            if owned:
                logger.info("job ready job_id=%s file_id=%s type=%s", *_ids(job), detected_type)
            else:
                self._discard(job)

    def _fail(self, job: ClaimedJob, code: str, message: str) -> None:
        with transaction(self._settings.db_path) as conn:
            owned = metadata.mark_failed(conn, job, code, message)
        if owned:
            logger.warning("job failed job_id=%s file_id=%s code=%s", *_ids(job), code)
        else:
            self._discard(job)

    def _discard(self, job: ClaimedJob) -> None:
        """The job was deleted or taken over while we worked, so drop the result."""
        logger.info("job no longer ours job_id=%s file_id=%s", *_ids(job))
        with connect(self._settings.db_path) as conn:
            exists = metadata.file_exists(conn, job.file_id)
        if not exists:
            self._store.delete_raw(job.file_id)

    @contextmanager
    def _heartbeat(self, job: ClaimedJob) -> Iterator[None]:
        """Keep renewing the lease in the background while the job runs."""
        done = threading.Event()

        def beat() -> None:
            while not done.wait(self._settings.worker_lease_seconds / 3):
                try:
                    with transaction(self._settings.db_path) as conn:
                        if not metadata.renew_lease(conn, job, self._lease_ms):
                            return
                except Exception:
                    logger.exception("heartbeat failed job_id=%s", job.job_id)

        thread = threading.Thread(target=beat, name="heartbeat", daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join()


def _ids(job: ClaimedJob) -> tuple[str, str]:
    return job.job_id, job.file_id


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = threading.Event()
    # Finish the current job, then exit.
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    worker = Worker(Settings())
    worker.prepare()
    worker.run(stop)


if __name__ == "__main__":
    main()
