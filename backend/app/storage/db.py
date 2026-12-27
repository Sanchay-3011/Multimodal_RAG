import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def _retry_unsupported(*extensions: str) -> str:
    """Queue files again that were uploaded before their type was supported."""
    return f"""
    UPDATE jobs SET state = 'queued', attempts = 0, started_at = NULL, finished_at = NULL,
                    error_code = NULL, error_message = NULL
      WHERE state = 'failed' AND error_code = 'not_supported_yet'
        AND rowid = (SELECT max(newer.rowid) FROM jobs newer WHERE newer.file_id = jobs.file_id)
        AND file_id IN (SELECT id FROM files WHERE extension IN {extensions})
    """  # noqa: S608


_VERSION_1 = (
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

_VERSION_2 = (
    "ALTER TABLE files ADD COLUMN page_count INTEGER",
    "ALTER TABLE files ADD COLUMN chunk_count INTEGER",
    # Files accepted before search existed still need to be indexed.
    """
    UPDATE jobs SET state = 'queued', attempts = 0, started_at = NULL, finished_at = NULL
      WHERE state = 'ready'
    """,
)

_VERSION_3 = (
    "ALTER TABLE files ADD COLUMN tables_file TEXT",
    "ALTER TABLE files ADD COLUMN tables TEXT",
    # Structured files uploaded before they were supported can be loaded now.
    _retry_unsupported("csv", "xlsx", "json", "parquet"),
)

_VERSION_4 = (
    "ALTER TABLE files ADD COLUMN images_prefix TEXT",
    "ALTER TABLE files ADD COLUMN notes TEXT",
    # Captions cost quota, so a retry of the same file reuses them.
    """
    CREATE TABLE captions (
      file_id    TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
      image_hash TEXT NOT NULL,
      model      TEXT NOT NULL,
      caption    TEXT NOT NULL,
      PRIMARY KEY (file_id, image_hash, model)
    )
    """,
    _retry_unsupported("png", "jpg", "jpeg", "webp", "gif"),
)

_VERSION_5 = (
    "ALTER TABLE jobs ADD COLUMN stage TEXT",
    _retry_unsupported("mp4", "mov", "mkv", "webm", "mp3", "wav", "m4a", "flac", "ogg"),
)

_VERSION_6 = (
    """
    CREATE TABLE chats (
      id           TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      title        TEXT NOT NULL,
      updated_at   INTEGER NOT NULL
    )
    """,
    "CREATE INDEX chats_recent ON chats(workspace_id, updated_at)",
    """
    CREATE TABLE turns (
      id        TEXT PRIMARY KEY,
      chat_id   TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
      question  TEXT NOT NULL,
      status    TEXT NOT NULL,
      text      TEXT NOT NULL DEFAULT '',
      error     TEXT,
      citations TEXT NOT NULL DEFAULT '[]',
      file_ids  TEXT
    )
    """,
    "CREATE INDEX turns_of_chat ON turns(chat_id)",
)

# Entry N upgrades the database from version N to N + 1.
_MIGRATIONS = (_VERSION_1, _VERSION_2, _VERSION_3, _VERSION_4, _VERSION_5, _VERSION_6)
SCHEMA_VERSION = len(_MIGRATIONS)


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
    """Create or upgrade the schema. The API and worker may both call this at once."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
    with transaction(db_path) as conn:
        version: int = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"{db_path} has schema version {version}, but this code expects {SCHEMA_VERSION}"
            )
        for migration in _MIGRATIONS[version:]:
            for statement in migration:
                conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
