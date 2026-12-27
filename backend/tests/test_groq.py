import asyncio
import json
from collections.abc import Callable
from typing import Any

import groq
import httpx
import pytest
from pydantic import SecretStr

from app.generation.answer import SqlPlan
from app.llm.groq import GroqClient, LlmError, Message, Usage

ASK = [Message("system", "Be brief."), Message("user", "Hi")]


def client(handler: Callable[[httpx.Request], httpx.Response]) -> GroqClient:
    result = GroqClient(SecretStr("test-key"))
    result._client = groq.AsyncGroq(
        api_key="test-key",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return result


def chunk(delta: dict[str, str], finish: str | None = None, **extra: object) -> str:
    body = {
        "id": "x",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        **extra,
    }
    return f"data: {json.dumps(body)}\n\n"


def reply(finish: str) -> httpx.Response:
    usage = {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}
    body = (
        chunk({"role": "assistant", "content": "Hel"})
        + chunk({"content": "lo"})
        + chunk({}, finish, x_groq={"id": "r", "usage": usage})
        + "data: [DONE]\n\n"
    )
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)


def test_streams_text_and_usage() -> None:
    sent: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return reply("stop")

    assert asyncio.run(client(handler).complete("m", ASK)) == ("Hello", Usage(5, 2))
    assert sent[0]["model"] == "m"
    assert sent[0]["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Hi"},
    ]


def failure(handler: Callable[[httpx.Request], httpx.Response]) -> LlmError:
    with pytest.raises(LlmError) as caught:
        asyncio.run(client(handler).complete("m", ASK))
    return caught.value


def test_cut_off_answer_is_an_error() -> None:
    assert failure(lambda _: reply("length")).code == "answer_cut_off"


def test_errors_are_translated() -> None:
    limited = failure(lambda _: httpx.Response(429, headers={"retry-after": "7.4"}, json={}))
    assert (limited.code, limited.retry_after) == ("rate_limited", 7)
    assert "7 seconds" in limited.message
    unknown_wait = failure(lambda _: httpx.Response(429, json={}))
    assert (unknown_wait.code, unknown_wait.retry_after) == ("rate_limited", None)
    assert failure(lambda _: httpx.Response(401, json={})).code == "llm_auth_failed"
    assert failure(lambda _: httpx.Response(500, json={})).code == "llm_failed"

    def offline(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    assert failure(offline).code == "llm_unreachable"


def test_missing_key() -> None:
    with pytest.raises(LlmError) as caught:
        asyncio.run(GroqClient(None).complete("m", ASK))
    assert caught.value.code == "llm_not_configured"


def plain(content: str) -> httpx.Response:
    message = {"role": "assistant", "content": content}
    body = {
        "id": "x",
        "object": "chat.completion",
        "created": 1,
        "model": "m",
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
    }
    return httpx.Response(200, json=body)


def test_structured_reply_uses_a_strict_schema() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return plain('{"can_answer": true, "sql": "SELECT 1"}')

    plan, usage = asyncio.run(client(handler).structured("m", ASK, SqlPlan))
    assert (plan.can_answer, plan.sql, usage) == (True, "SELECT 1", Usage(5, 2))
    schema = sent[0]["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert schema["schema"]["additionalProperties"] is False
    assert schema["schema"]["required"] == ["can_answer", "sql"]


def test_structured_reply_that_breaks_the_schema() -> None:
    with pytest.raises(LlmError) as caught:
        asyncio.run(client(lambda _: plain('{"sql": 5}')).structured("m", ASK, SqlPlan))
    assert caught.value.code == "llm_failed"


def test_images_are_sent_with_the_text() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return reply("stop")

    asyncio.run(client(handler).complete("m", [Message("user", "What?", (b"abc",))]))
    [message] = sent[0]["messages"]
    assert message["content"] == [
        {"type": "text", "text": "What?"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,YWJj"}},
    ]
    assert failure(lambda _: httpx.Response(413, json={})).code == "too_large"
