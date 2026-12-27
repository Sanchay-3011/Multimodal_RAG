"""Ingestion worker. Runs as its own process: python -m app.worker"""

import logging
import signal
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from app.config import Settings
from app.ingestion.captions import CaptionStore
from app.ingestion.detect import ValidationFailed, validate_file
from app.ingestion.index import index_file
from app.ingestion.media import MediaTools
from app.ingestion.parse import DocumentParser, ParserConfig
from app.ingestion.recording import RecordingReader
from app.llm.caption import Captioner
from app.llm.embeddings import Embedder
from app.llm.transcribe import Transcriber
from app.services import create_vector_store
from app.storage import metadata
from app.storage.db import connect, init_db, transaction
from app.storage.file_store import FileStore
from app.storage.metadata import ClaimedJob
from app.storage.vectors import IndexUnavailable, VectorStore

logger = logging.getLogger(__name__)


class Worker:
    def __init__(
        self,
        settings: Settings,
        parser: DocumentParser,
        embedder: Embedder,
        vectors: VectorStore,
        captioner: Captioner,
        recordings: RecordingReader,
    ) -> None:
        self._settings = settings
        self._parser = parser
        self._embedder = embedder
        self._vectors = vectors
        self._captioner = captioner
        self._recordings = recordings
        self._store = FileStore(settings.data_dir)
        self._lease_ms = int(settings.worker_lease_seconds * 1000)

    def prepare(self) -> None:
        """Set up storage and clear out leftovers from earlier crashes."""
        self._store.create_dirs()
        init_db(self._settings.db_path)
        with connect(self._settings.db_path) as conn:
            removed = self._store.remove_orphans(
                lambda name: metadata.file_exists(conn, name),
                lambda name: metadata.derived_file_in_use(conn, name),
            )
        if removed:
            logger.info("removed %d orphaned files", removed)
        self._vectors.prepare()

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
            parsed = index_file(
                job,
                self._store.raw_path(job.file_id),
                detected_type,
                self._store.tables_path(_tables_file(job)),
                self._store.images_path(_prefix(job)),
                self._store.work_path(job.file_id),
                self._parser,
                self._recordings,
                lambda stage: self._report(job, stage),
                CaptionStore(self._settings.db_path, job, self._captioner),
                self._embedder,
                self._vectors,
            )
        except ValidationFailed as exc:
            self._fail(job, exc.code, exc.message)
        except FileNotFoundError:
            self._fail(job, "file_missing", "The stored file is missing. Upload it again.")
        except IndexUnavailable:
            logger.exception("index unavailable job_id=%s file_id=%s", *_ids(job))
            self._fail(
                job,
                "index_unavailable",
                "The search index was not available. Upload it again to retry.",
            )
        except Exception:
            logger.exception("job crashed job_id=%s file_id=%s", *_ids(job))
            self._fail(
                job,
                "internal_error",
                "Unexpected error while processing. Upload it again to retry.",
            )
        else:
            with transaction(self._settings.db_path) as conn:
                owned = metadata.mark_ready(
                    conn,
                    job,
                    detected_type,
                    parsed.page_count,
                    len(parsed.chunks),
                    _tables_file(job) if parsed.tables else None,
                    parsed.tables,
                    _prefix(job) if parsed.has_images else None,
                    parsed.notes,
                )
            if owned:
                self._store.delete_work(job.file_id)
                logger.info(
                    "job ready job_id=%s file_id=%s type=%s pages=%s chunks=%d",
                    *_ids(job),
                    detected_type,
                    parsed.page_count,
                    len(parsed.chunks),
                )
            else:
                self._discard(job)

    def _report(self, job: ClaimedJob, stage: str) -> None:
        logger.info("job_id=%s stage=%s", job.job_id, stage)
        with transaction(self._settings.db_path) as conn:
            metadata.set_stage(conn, job, stage)

    def _fail(self, job: ClaimedJob, code: str, message: str) -> None:
        self._remove_partial_chunks(job)
        self._store.delete_derived(_prefix(job))
        with transaction(self._settings.db_path) as conn:
            owned = metadata.mark_failed(conn, job, code, message)
        if owned:
            logger.warning("job failed job_id=%s file_id=%s code=%s", *_ids(job), code)
        else:
            self._discard(job)

    def _remove_partial_chunks(self, job: ClaimedJob) -> None:
        with transaction(self._settings.db_path) as conn:
            if not metadata.renew_lease(conn, job, self._lease_ms):
                return  # the chunks belong to the new owner now
        try:
            self._vectors.delete_file(job.workspace_id, job.file_id)
        except IndexUnavailable:
            # Search ignores files that aren't ready, and a retry replaces the chunks.
            logger.warning("could not remove chunks of file_id=%s", job.file_id)

    def _discard(self, job: ClaimedJob) -> None:
        """The job was deleted or taken over while we worked, so drop the result."""
        logger.info("job no longer ours job_id=%s file_id=%s", *_ids(job))
        self._store.delete_derived(_prefix(job))
        with connect(self._settings.db_path) as conn:
            exists = metadata.file_exists(conn, job.file_id)
        if not exists:
            self._store.delete_raw(job.file_id)
            self._store.delete_work(job.file_id)
            self._vectors.delete_file(job.workspace_id, job.file_id)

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


def _prefix(job: ClaimedJob) -> str:
    return f"{job.file_id}.{job.claim_token}"


def _tables_file(job: ClaimedJob) -> str:
    return f"{_prefix(job)}.duckdb"


def _ids(job: ClaimedJob) -> tuple[str, str]:
    return job.job_id, job.file_id


def create_recording_reader(settings: Settings) -> RecordingReader:
    tools = MediaTools(
        settings.ffmpeg_path,
        settings.ffprobe_path,
        settings.media_timeout_seconds,
        settings.max_media_minutes,
    )
    return RecordingReader(tools, Transcriber(settings.whisper_model), settings.max_keyframes)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = threading.Event()
    # Finish the current job, then exit.
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    settings = Settings()
    embedder = Embedder(settings.embedding_model)
    parser = DocumentParser(
        ParserConfig(
            settings.embedding_model,
            settings.chunk_max_tokens,
            settings.max_pages,
            settings.max_figures,
        ),
        settings.parse_timeout_seconds,
    )
    worker = Worker(
        settings,
        parser,
        embedder,
        create_vector_store(settings, embedder),
        Captioner(settings.groq_api_key, settings.vlm_model),
        create_recording_reader(settings),
    )
    try:
        worker.prepare()
        worker.run(stop)
    except IndexUnavailable:
        sys.exit(f"Qdrant is not reachable at {settings.qdrant_url}. Run: docker compose up -d")
    finally:
        parser.close()


if __name__ == "__main__":
    main()
