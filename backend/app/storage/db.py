import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = (
    """
    CREATE TABLE files (
      id            TEXT PRIMARY KEY,
      workspace_id  TEXT NOT NULL,
      file_name     TEXT NOT NULL,
      extension     TEXT NOT NULL,
      sha256        TEXT NOT NULL,
      size_bytes    INTEGER NOT NULL,
      detected_type TEXT,
      created_at    INTEGER NOT NULL,
      UNIQUE (workspace_id, sha256)
    )
    """,
    """
    CREATE TABLE jobs (
      id               TEXT PRIMARY KEY,
      file_id          TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
      workspace_id     TEXT NOT NULL,
      state            TEXT NOT NULL
                       CHECK (state IN ('queued', 'processing', 'ready', 'failed')),
      error_code       TEXT,
      error_message    TEXT,
      attempts         INTEGER NOT NULL DEFAULT 0,
      claim_token      TEXT,
      lease_expires_at INTEGER,
      created_at       INTEGER NOT NULL,
      started_at       INTEGER,
      finished_at      INTEGER
    )
    """,
    "CREATE INDEX jobs_pickup ON jobs(state, created_at)",
    """
    CREATE UNIQUE INDEX one_active_job ON jobs(file_id)
      WHERE state IN ('queued', 'processing')
    """,
)


def now_ms() -> int:
    return time.time_ns() // 1_000_000


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a short-lived connection in autocommit mode."""
    conn = sqlite3.connect(db_path, timeout=10, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Run a write transaction, taking the write lock up front."""
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def init_db(db_path: Path) -> None:
    """Create the schema if needed. The API and worker may both call this at once."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
    with transaction(db_path) as conn:
        version: int = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version != 0:
            raise RuntimeError(
                f"{db_path} has schema version {version}, but this code expects {SCHEMA_VERSION}"
            )
        for statement in _SCHEMA:
            conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
