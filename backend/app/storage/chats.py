"""Saved chats. Every query filters by workspace_id, like those for files."""

import json
import sqlite3
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, cast

from app.storage.db import now_ms

TurnStatus = Literal["working", "answered", "no_evidence", "unsupported", "failed", "stopped"]

MAX_TITLE_CHARS = 80


@dataclass(frozen=True)
class ChatRecord:
    id: str
    title: str
    updated_at: int


@dataclass(frozen=True)
class TurnRecord:
    id: str
    question: str
    status: TurnStatus
    text: str
    error: str | None
    citations: list[dict[str, object]]
    file_ids: list[str] | None  # None means that all files were searched


def start_turn(
    conn: sqlite3.Connection,
    workspace_id: str,
    chat_id: str,
    question: str,
    file_ids: Sequence[str] | None,
) -> str | None:
    """Save a question, and its chat if it is the first one. Returns the turn's ID.

    Returns None if the chat belongs to another workspace.
    """
    title = " ".join(question.split())[:MAX_TITLE_CHARS]
    now = now_ms()
    saved = conn.execute(
        "INSERT INTO chats (id, workspace_id, title, updated_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (id) DO UPDATE SET updated_at = excluded.updated_at"
        " WHERE workspace_id = excluded.workspace_id",
        (chat_id, workspace_id, title, now),
    )
    if saved.rowcount == 0:
        return None
    turn_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO turns (id, chat_id, question, status, file_ids) VALUES (?, ?, ?, ?, ?)",
        (turn_id, chat_id, question, "working", json.dumps(file_ids) if file_ids else None),
    )
    return turn_id


def finish_turn(
    conn: sqlite3.Connection,
    turn_id: str,
    status: TurnStatus,
    text: str,
    error: str | None,
    citations: list[dict[str, object]],
) -> None:
    """Does nothing if the chat was deleted in the meantime."""
    conn.execute(
        "UPDATE turns SET status = ?, text = ?, error = ?, citations = ? WHERE id = ?",
        (status, text, error, json.dumps(citations, ensure_ascii=False), turn_id),
    )


def stop_unfinished(conn: sqlite3.Connection) -> None:
    """Answers that were being written when the API went down will never finish."""
    conn.execute("UPDATE turns SET status = 'stopped' WHERE status = 'working'")


def list_chats(conn: sqlite3.Connection, workspace_id: str) -> list[ChatRecord]:
    rows = conn.execute(
        "SELECT id, title, updated_at FROM chats WHERE workspace_id = ?"
        " ORDER BY updated_at DESC, rowid DESC",
        (workspace_id,),
    )
    return [ChatRecord(row["id"], row["title"], row["updated_at"]) for row in rows]


def get_turns(conn: sqlite3.Connection, workspace_id: str, chat_id: str) -> list[TurnRecord]:
    """The turns in order. A chat always has at least one, so none means no such chat."""
    rows = conn.execute(
        "SELECT turns.* FROM turns JOIN chats ON chats.id = turns.chat_id"
        " WHERE chats.workspace_id = ? AND chats.id = ? ORDER BY turns.rowid",
        (workspace_id, chat_id),
    )
    return [
        TurnRecord(
            id=row["id"],
            question=row["question"],
            status=cast(TurnStatus, row["status"]),
            text=row["text"],
            error=row["error"],
            citations=json.loads(row["citations"]),
            file_ids=json.loads(row["file_ids"]) if row["file_ids"] else None,
        )
        for row in rows
    ]


def delete_chat(conn: sqlite3.Connection, workspace_id: str, chat_id: str) -> bool:
    deleted = conn.execute(
        "DELETE FROM chats WHERE workspace_id = ? AND id = ?", (workspace_id, chat_id)
    )
    return deleted.rowcount > 0
