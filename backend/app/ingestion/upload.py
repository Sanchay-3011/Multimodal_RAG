import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import BinaryIO

from app.config import Settings
from app.ingestion.detect import ACCEPTED_TYPES, CHUNK_BYTES
from app.storage import metadata
from app.storage.db import now_ms, transaction
from app.storage.file_store import FileStore
from app.storage.metadata import FileRecord, JobRecord

MAX_NAME_CHARS = 255


class UploadRejected(Exception):
    """The upload was refused. The message is shown to the user."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class UploadResult:
    job: JobRecord
    duplicate: bool


def accept_upload(
    settings: Settings, store: FileStore, workspace_id: str, raw_name: str, source: BinaryIO
) -> UploadResult:
    """Store an upload and queue a job, or return the existing file if it is a duplicate."""
    file_name = _display_name(raw_name)
    extension = PurePosixPath(file_name).suffix.lower().removeprefix(".")
    if extension not in ACCEPTED_TYPES:
        supported = ", ".join(f".{ext}" for ext in ACCEPTED_TYPES)
        found = f".{extension} files are" if extension else "Files without an extension are"
        raise UploadRejected(
            415, "unsupported_type", f"{found} not supported. Supported types: {supported}."
        )

    incoming = store.new_incoming_path()
    try:
        sha256, size = _save_and_hash(source, incoming, settings)
        return _register(
            settings, store, workspace_id, file_name, extension, sha256, size, incoming
        )
    finally:
        incoming.unlink(missing_ok=True)


def _display_name(raw_name: str) -> str:
    """Drop any path and control characters. The result is only ever displayed."""
    name = PureWindowsPath(raw_name).name  # splits on both / and \
    cleaned = "".join(char for char in name if char.isprintable()).strip()
    return cleaned[-MAX_NAME_CHARS:]


def _save_and_hash(source: BinaryIO, target: Path, settings: Settings) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with target.open("xb") as out:
        while chunk := source.read(CHUNK_BYTES):
            size += len(chunk)
            if size > settings.max_upload_bytes:
                raise too_large(settings)
            digest.update(chunk)
            out.write(chunk)
    if size == 0:
        raise UploadRejected(400, "empty_file", "The file is empty.")
    return digest.hexdigest(), size


def too_large(settings: Settings) -> UploadRejected:
    return UploadRejected(
        413, "file_too_large", f"File is larger than the {settings.max_upload_mb} MB limit."
    )


def _register(
    settings: Settings,
    store: FileStore,
    workspace_id: str,
    file_name: str,
    extension: str,
    sha256: str,
    size: int,
    incoming: Path,
) -> UploadResult:
    new_file_id: str | None = None
    try:
        with transaction(settings.db_path) as conn:
            existing = metadata.find_by_hash(conn, workspace_id, sha256)
            if existing:
                job = metadata.latest_job(conn, workspace_id, existing.id)
                if job.state != "failed":
                    return UploadResult(job, duplicate=True)
                # A failed file may have had the wrong name, so take the new one and retry.
                file_id = existing.id
                metadata.rename_for_retry(conn, workspace_id, file_id, file_name, extension)
            else:
                file_id = new_file_id = str(uuid.uuid4())
                metadata.insert_file(
                    conn,
                    FileRecord(
                        id=file_id,
                        workspace_id=workspace_id,
                        file_name=file_name,
                        extension=extension,
                        sha256=sha256,
                        size_bytes=size,
                        detected_type=None,
                        created_at=now_ms(),
                    ),
                )
            # Publish before commit, so a job is never visible without its file.
            store.publish(incoming, file_id)
            metadata.insert_job(conn, workspace_id, file_id)
            return UploadResult(metadata.latest_job(conn, workspace_id, file_id), duplicate=False)
    except BaseException:
        if new_file_id:
            store.delete_raw(new_file_id)
        raise
