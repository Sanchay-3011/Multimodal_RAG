import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.api.deps import AnswererDep, SettingsDep, WorkspaceId, not_found
from app.api.schemas import ChatRequest
from app.generation.answer import Citation, Done, Event, SqlFailed
from app.generation.citations import Text
from app.generation.evidence import pictures
from app.llm.groq import LlmError, Message
from app.retrieval.tables import TableAnswer
from app.storage import chats
from app.storage.chats import TurnStatus
from app.storage.db import transaction
from app.storage.vectors import IndexUnavailable, Passage

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}/chat", tags=["chat"])


@dataclass
class _Reply:
    """An answer as it was sent, to be saved."""

    status: TurnStatus = "stopped"  # until something else is known
    text: str = ""
    error: str | None = None
    citations: list[dict[str, object]] = field(default_factory=list)


@router.post("", response_class=StreamingResponse)
async def chat(
    workspace_id: WorkspaceId, body: ChatRequest, answerer: AnswererDep, settings: SettingsDep
) -> StreamingResponse:
    """Stream the answer as server-sent events: text, citation, then done or error."""
    history = [Message(turn.role, turn.content) for turn in body.history]
    files = [str(file_id) for file_id in body.file_ids] if body.file_ids else None
    events = answerer.answer(workspace_id, body.question, history, body.source, files)
    reply = _Reply()
    stream = _stream(events, reply)
    if body.chat_id:
        turn_id = await asyncio.to_thread(
            _start, settings.db_path, workspace_id, str(body.chat_id), body.question, files
        )
        stream = _saved(stream, settings.db_path, turn_id, reply)
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _start(
    db_path: Path, workspace_id: str, chat_id: str, question: str, files: list[str] | None
) -> str:
    with transaction(db_path) as conn:
        turn_id = chats.start_turn(conn, workspace_id, chat_id, question, files)
    if turn_id is None:
        raise not_found("Chat")
    return turn_id


async def _saved(
    stream: AsyncIterator[str], db_path: Path, turn_id: str, reply: _Reply
) -> AsyncIterator[str]:
    """Save the answer when it ends, also if the reader stopped it halfway."""
    try:
        async for event in stream:
            yield event
    finally:
        # Not awaited: after a stop, this task is cancelled and may not wait for anything.
        with transaction(db_path) as conn:
            chats.finish_turn(conn, turn_id, reply.status, reply.text, reply.error, reply.citations)


async def _stream(events: AsyncIterator[Event], reply: _Reply) -> AsyncIterator[str]:
    try:
        async for event in events:
            match event:
                case Text(text):
                    reply.text += text
                    yield _sse("text", {"text": text})
                case Citation(number, cited):
                    citation = {"number": number, **_citation(cited)}
                    reply.citations.append(citation)
                    yield _sse("citation", citation)
                case Done(status, searched, usage, route):
                    reply.status = status
                    yield _sse(
                        "done",
                        {
                            "status": status,
                            "route": route,
                            "searched_question": searched,
                            "usage": {
                                "input_tokens": usage.input_tokens,
                                "output_tokens": usage.output_tokens,
                            },
                        },
                    )
    except LlmError as exc:
        yield _error(reply, exc.code, exc.message, exc.retry_after)
    except SqlFailed:
        yield _error(
            reply,
            "sql_failed",
            "I couldn't write a working query for that. Try asking it differently.",
        )
    except IndexUnavailable:
        logger.exception("search failed")
        yield _error(
            reply, "index_unavailable", "The search index is not available. Is Qdrant running?"
        )
    except Exception:
        # The response has started, so the normal error handler can't step in.
        logger.exception("chat failed")
        yield _error(reply, "internal_error", "Something went wrong on the server.")


def _citation(source: Passage | TableAnswer) -> dict[str, object]:
    if isinstance(source, Passage):
        return {
            "kind": "passage",
            "chunk_id": source.chunk_id,
            "file_id": source.file_id,
            "file_name": source.file_name,
            "page": source.page,
            "page_end": source.page_end,
            "heading_path": source.heading_path,
            "quote": source.text,
            "modality": source.modality,
            "images": pictures(source),
            "start_ms": source.start_ms,
            "end_ms": source.end_ms,
        }
    return {
        "kind": "query",
        "tables": [
            {
                "file_id": table.file_id,
                "file_name": table.file_name,
                "sheet": table.info.sheet,
                "page": table.info.page,
                "table": table.info.name,
            }
            for table in source.tables
        ],
        "sql": source.sql,
        "columns": source.result.columns,
        "rows": source.result.rows,
        "truncated": source.result.truncated,
    }


def _error(reply: _Reply, code: str, message: str, retry_after: int | None = None) -> str:
    reply.status, reply.error = "failed", message
    return _sse("error", {"code": code, "message": message, "retry_after": retry_after})


def _sse(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
