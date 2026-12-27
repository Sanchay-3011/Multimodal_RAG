import json
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.api.deps import AnswererDep, WorkspaceId
from app.api.schemas import ChatRequest
from app.generation.answer import Answerer, Citation, Done
from app.generation.citations import Text
from app.llm.groq import LlmError, Message
from app.storage.vectors import IndexUnavailable

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}/chat", tags=["chat"])


@router.post("", response_class=StreamingResponse)
async def chat(
    workspace_id: WorkspaceId, body: ChatRequest, answerer: AnswererDep
) -> StreamingResponse:
    """Stream the answer as server-sent events: text, citation, then done or error."""
    history = [Message(turn.role, turn.content) for turn in body.history]
    return StreamingResponse(
        _stream(answerer, workspace_id, body.question, history),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _stream(
    answerer: Answerer, workspace_id: str, question: str, history: list[Message]
) -> AsyncIterator[str]:
    try:
        async for event in answerer.answer(workspace_id, question, history):
            match event:
                case Text(text):
                    yield _sse("text", {"text": text})
                case Citation(number, passage):
                    yield _sse(
                        "citation",
                        {
                            "number": number,
                            "chunk_id": passage.chunk_id,
                            "file_id": passage.file_id,
                            "file_name": passage.file_name,
                            "page": passage.page,
                            "page_end": passage.page_end,
                            "heading_path": passage.heading_path,
                            "quote": passage.text,
                        },
                    )
                case Done(status, searched, usage):
                    yield _sse(
                        "done",
                        {
                            "status": status,
                            "searched_question": searched,
                            "usage": {
                                "input_tokens": usage.input_tokens,
                                "output_tokens": usage.output_tokens,
                            },
                        },
                    )
    except LlmError as exc:
        yield _sse(
            "error", {"code": exc.code, "message": exc.message, "retry_after": exc.retry_after}
        )
    except IndexUnavailable:
        logger.exception("search failed")
        yield _error("index_unavailable", "The search index is not available. Is Qdrant running?")
    except Exception:
        # The response has started, so the normal error handler can't step in.
        logger.exception("chat failed")
        yield _error("internal_error", "Something went wrong on the server.")


def _error(code: str, message: str) -> str:
    return _sse("error", {"code": code, "message": message, "retry_after": None})


def _sse(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
