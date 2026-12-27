"""All file and job queries. Every query made for a user filters by workspace_id."""

import json
import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal, cast

from pydantic import TypeAdapter

from app.ingestion.document import TableInfo
from app.storage.db import now_ms

_TABLES = TypeAdapter(list[TableInfo])

JobState = Literal["queued", "processing", "ready", "failed"]


@dataclass(frozen=True)
class JobRecord:
    id: str
    file_id: str
    workspace_id: str
    state: JobState
    error_code: str | None
    error_message: str | None
    attempts: int
    created_at: int
    started_at: int | None
    finished_at: int | None
    stage: str | None = None  # what the worker is doing, for long jobs


@dataclass(frozen=True)
class FileRecord:
    id: str
    workspace_id: str
    file_name: str
    extension: str
    sha256: str
    size_bytes: int
    detected_type: str | None
    created_at: int
    page_count: int | None = None
    chunk_count: int | None = None
    tables_file: str | None = None
    tables: list[TableInfo] | None = None
    images_prefix: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ClaimedJob:
    job_id: str
    file_id: str
    workspace_id: str
    file_name: str
    extension: str
    attempts: int
    claim_token: str


def _file(row: sqlite3.Row) -> FileRecord:
    return FileRecord(
        id=row["id"],
        workspace_id=row["workspace_id"],
        file_name=row["file_name"],
        extension=row["extension"],
        sha256=row["sha256"],
        size_bytes=row["size_bytes"],
        detected_type=row["detected_type"],
        created_at=row["created_at"],
        page_count=row["page_count"],
        chunk_count=row["chunk_count"],
        tables_file=row["tables_file"],
        tables=_TABLES.validate_json(row["tables"]) if row["tables"] else None,
        images_prefix=row["images_prefix"],
        notes=json.loads(row["notes"]) if row["notes"] else [],
    )


def _job(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        id=row["id"],
        file_id=row["file_id"],
        workspace_id=row["workspace_id"],
        state=cast(JobState, row["state"]),
        error_code=row["error_code"],
        error_message=row["error_message"],
        attempts=row["attempts"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        stage=row["stage"] if row["state"] == "processing" else None,
    )


# Files


def insert_file(conn: sqlite3.Connection, record: FileRecord) -> None:
    conn.execute(
        "INSERT INTO files (id, workspace_id, file_name, extension, sha256, size_bytes,"
        " detected_type, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record.id,
            record.workspace_id,
            record.file_name,
            record.extension,
            record.sha256,
            record.size_bytes,
            record.detected_type,
            record.created_at,
        ),
    )


def rename_for_retry(
    conn: sqlite3.Connection, workspace_id: str, file_id: str, file_name: str, extension: str
) -> None:
    conn.execute(
        "UPDATE files SET file_name = ?, extension = ?, detected_type = NULL,"
        " page_count = NULL, chunk_count = NULL, tables_file = NULL, tables = NULL,"
        " images_prefix = NULL, notes = NULL"
        " WHERE workspace_id = ? AND id = ?",
        (file_name, extension, workspace_id, file_id),
    )


def get_file(conn: sqlite3.Connection, workspace_id: str, file_id: str) -> FileRecord | None:
    row = conn.execute(
        "SELECT * FROM files WHERE workspace_id = ? AND id = ?", (workspace_id, file_id)
    ).fetchone()
    return _file(row) if row else None


def find_by_hash(conn: sqlite3.Connection, workspace_id: str, sha256: str) -> FileRecord | None:
    row = conn.execute(
        "SELECT * FROM files WHERE workspace_id = ? AND sha256 = ?", (workspace_id, sha256)
    ).fetchone()
    return _file(row) if row else None


def list_files(conn: sqlite3.Connection, workspace_id: str) -> list[FileRecord]:
    rows = conn.execute(
        "SELECT * FROM files WHERE workspace_id = ? ORDER BY created_at DESC, rowid DESC",
        (workspace_id,),
    ).fetchall()
    return [_file(row) for row in rows]


def delete_file(conn: sqlite3.Connection, workspace_id: str, file_id: str) -> bool:
    """Delete a file record. Its jobs go with it."""
    cursor = conn.execute(
        "DELETE FROM files WHERE workspace_id = ? AND id = ?", (workspace_id, file_id)
    )
    return cursor.rowcount > 0


def ready_file_ids(
    conn: sqlite3.Connection, workspace_id: str, file_ids: Iterable[str]
) -> set[str]:
    """Return which of these files exist in the workspace and finished indexing."""
    rows = conn.execute(
        "SELECT DISTINCT file_id FROM jobs WHERE workspace_id = ? AND state = 'ready'"
        " AND file_id IN (SELECT value FROM json_each(?))",
        (workspace_id, json.dumps(list(file_ids))),
    ).fetchall()
    return {row["file_id"] for row in rows}


def file_exists(conn: sqlite3.Connection, file_id: str) -> bool:
    """Internal cleanup check, not reachable from the API."""
    return conn.execute("SELECT 1 FROM files WHERE id = ?", (file_id,)).fetchone() is not None


def derived_file_in_use(conn: sqlite3.Connection, name: str) -> bool:
    """Internal cleanup check, not reachable from the API."""
    row = conn.execute(
        "SELECT 1 FROM files WHERE id = ?1"
        " AND (tables_file = ?2 OR substr(?2, 1, length(images_prefix)) = images_prefix)",
        (name.split(".")[0], name),
    ).fetchone()
    return row is not None


# Jobs


def insert_job(conn: sqlite3.Connection, workspace_id: str, file_id: str) -> str:
    job_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO jobs (id, file_id, workspace_id, state, created_at)"
        " VALUES (?, ?, ?, 'queued', ?)",
        (job_id, file_id, workspace_id, now_ms()),
    )
    return job_id


def get_job(conn: sqlite3.Connection, workspace_id: str, job_id: str) -> JobRecord | None:
    row = conn.execute(
        "SELECT * FROM jobs WHERE workspace_id = ? AND id = ?", (workspace_id, job_id)
    ).fetchone()
    return _job(row) if row else None


def latest_job(conn: sqlite3.Connection, workspace_id: str, file_id: str) -> JobRecord:
    """Return the newest job for a file. Every file is created together with one."""
    row = conn.execute(
        "SELECT * FROM jobs WHERE workspace_id = ? AND file_id = ? ORDER BY rowid DESC LIMIT 1",
        (workspace_id, file_id),
    ).fetchone()
    return _job(row)


def claim_next_job(conn: sqlite3.Connection, lease_ms: int, max_attempts: int) -> ClaimedJob | None:
    """Claim the oldest job that is queued, or whose worker stopped renewing its lease."""
    now = now_ms()
    token = str(uuid.uuid4())
    rows = conn.execute(
        "UPDATE jobs SET state = 'processing', claim_token = ?, lease_expires_at = ?,"
        " stage = NULL, attempts = attempts + 1, started_at = COALESCE(started_at, ?)"
        " WHERE id = ("
        "   SELECT id FROM jobs"
        "   WHERE (state = 'queued' OR (state = 'processing' AND lease_expires_at <= ?))"
        "     AND attempts < ?"
        "   ORDER BY created_at, rowid LIMIT 1)"
        " RETURNING id, file_id, attempts",
        (token, now + lease_ms, now, now, max_attempts),
    ).fetchall()
    if not rows:
        return None
    row = rows[0]
    file = conn.execute(
        "SELECT workspace_id, file_name, extension FROM files WHERE id = ?", (row["file_id"],)
    ).fetchone()
    return ClaimedJob(
        job_id=row["id"],
        file_id=row["file_id"],
        workspace_id=file["workspace_id"],
        file_name=file["file_name"],
        extension=file["extension"],
        attempts=row["attempts"],
        claim_token=token,
    )


def set_stage(conn: sqlite3.Connection, job: ClaimedJob, stage: str) -> None:
    conn.execute(
        "UPDATE jobs SET stage = ? WHERE id = ? AND claim_token = ?",
        (stage, job.job_id, job.claim_token),
    )


def renew_lease(conn: sqlite3.Connection, job: ClaimedJob, lease_ms: int) -> bool:
    cursor = conn.execute(
        "UPDATE jobs SET lease_expires_at = ?"
        " WHERE id = ? AND claim_token = ? AND state = 'processing'",
        (now_ms() + lease_ms, job.job_id, job.claim_token),
    )
    return cursor.rowcount > 0


def mark_ready(
    conn: sqlite3.Connection,
    job: ClaimedJob,
    detected_type: str,
    page_count: int | None,
    chunk_count: int,
    tables_file: str | None = None,
    tables: list[TableInfo] | None = None,
    images_prefix: str | None = None,
    notes: list[str] | None = None,
) -> bool:
    """Finish a job. Returns False if this worker no longer owns it."""
    cursor = conn.execute(
        "UPDATE jobs SET state = 'ready', finished_at = ?, claim_token = NULL,"
        " lease_expires_at = NULL"
        " WHERE id = ? AND claim_token = ? AND state = 'processing'",
        (now_ms(), job.job_id, job.claim_token),
    )
    if cursor.rowcount == 0:
        return False
    conn.execute(
        "UPDATE files SET detected_type = ?, page_count = ?, chunk_count = ?,"
        " tables_file = ?, tables = ?, images_prefix = ?, notes = ? WHERE id = ?",
        (
            detected_type,
            page_count,
            chunk_count,
            tables_file,
            _TABLES.dump_json(tables).decode() if tables else None,
            images_prefix,
            json.dumps(notes) if notes else None,
            job.file_id,
        ),
    )
    return True


def get_caption(conn: sqlite3.Connection, file_id: str, image: str, model: str) -> str | None:
    row = conn.execute(
        "SELECT caption FROM captions WHERE file_id = ? AND image_hash = ? AND model = ?",
        (file_id, image, model),
    ).fetchone()
    return row["caption"] if row else None


def save_caption(
    conn: sqlite3.Connection, job: ClaimedJob, image: str, model: str, caption: str
) -> None:
    """Keep a caption for retries, if the file still exists and this worker owns the job."""
    conn.execute(
        "INSERT OR REPLACE INTO captions (file_id, image_hash, model, caption)"
        " SELECT file_id, ?, ?, ? FROM jobs WHERE id = ? AND claim_token = ?",
        (image, model, caption, job.job_id, job.claim_token),
    )


def mark_failed(conn: sqlite3.Connection, job: ClaimedJob, code: str, message: str) -> bool:
    """Fail a job. Returns False if this worker no longer owns it."""
    cursor = conn.execute(
        "UPDATE jobs SET state = 'failed', error_code = ?, error_message = ?, finished_at = ?,"
        " claim_token = NULL, lease_expires_at = NULL"
        " WHERE id = ? AND claim_token = ? AND state = 'processing'",
        (code, message, now_ms(), job.job_id, job.claim_token),
    )
    return cursor.rowcount > 0


def fail_exhausted_jobs(conn: sqlite3.Connection, max_attempts: int) -> int:
    """Fail jobs whose worker died on every allowed attempt."""
    now = now_ms()
    cursor = conn.execute(
        "UPDATE jobs SET state = 'failed', error_code = 'worker_crashed',"
        " error_message = 'Processing stopped unexpectedly ' || attempts || ' times."
        " Upload the file again to retry.',"
        " finished_at = ?, claim_token = NULL, lease_expires_at = NULL"
        " WHERE state = 'processing' AND lease_expires_at <= ? AND attempts >= ?",
        (now, now, max_attempts),
    )
    return cursor.rowcount
