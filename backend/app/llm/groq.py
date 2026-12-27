"""The only place that talks to Groq."""

import base64
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal

import groq
from groq.types.chat import ChatCompletionContentPartParam, ChatCompletionMessageParam
from pydantic import BaseModel, SecretStr, ValidationError

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 60.0
# Reasoning tokens count towards this limit too.
MAX_OUTPUT_TOKENS = 4096


class LlmError(Exception):
    """A model call failed. The message is safe to show to the user."""

    def __init__(self, code: str, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str
    images: tuple[bytes, ...] = ()  # JPEG, for a user message


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens
        )


class GroqClient:
    def __init__(self, api_key: SecretStr | None) -> None:
        # One retry covers a brief hiccup. Longer waits are reported to the user instead.
        self._client = (
            groq.AsyncGroq(
                api_key=api_key.get_secret_value(), timeout=TIMEOUT_SECONDS, max_retries=1
            )
            if api_key and api_key.get_secret_value()
            else None
        )

    async def close(self) -> None:
        if self._client:
            await self._client.close()

    async def stream(self, model: str, messages: list[Message]) -> AsyncIterator[str | Usage]:
        """Yield pieces of the answer, then the token usage."""
        if self._client is None:
            raise _not_configured()
        started = time.perf_counter()
        usage = Usage()
        finish_reason: str | None = None
        try:
            chunks = await self._client.chat.completions.create(
                model=model,
                messages=[_param(message) for message in messages],
                stream=True,
                temperature=0,
                reasoning_effort="low",
                include_reasoning=False,
                max_completion_tokens=MAX_OUTPUT_TOKENS,
            )
            async with chunks:
                async for chunk in chunks:
                    reported = chunk.usage or (chunk.x_groq.usage if chunk.x_groq else None)
                    if reported:
                        usage = Usage(reported.prompt_tokens, reported.completion_tokens)
                    for choice in chunk.choices:
                        finish_reason = choice.finish_reason or finish_reason
                        if choice.delta.content:
                            yield choice.delta.content
        except groq.APIError as exc:
            raise _translate(exc) from exc
        _log_call(model, usage, finish_reason, started)
        if finish_reason != "stop":
            raise LlmError("answer_cut_off", "The answer was cut off before it finished.")
        yield usage

    async def structured[T: BaseModel](
        self, model: str, messages: list[Message], reply: type[T]
    ) -> tuple[T, Usage]:
        """Get a reply that follows a schema. Groq can't stream these."""
        if self._client is None:
            raise _not_configured()
        started = time.perf_counter()
        try:
            completion = await self._client.chat.completions.create(
                model=model,
                messages=[_param(message) for message in messages],
                temperature=0,
                reasoning_effort="low",
                include_reasoning=False,
                max_completion_tokens=MAX_OUTPUT_TOKENS,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": reply.__name__,
                        "strict": True,
                        "schema": reply.model_json_schema(),
                    },
                },
            )
        except groq.APIError as exc:
            raise _translate(exc) from exc
        reported = completion.usage
        usage = Usage(reported.prompt_tokens, reported.completion_tokens) if reported else Usage()
        choice = completion.choices[0]
        _log_call(model, usage, choice.finish_reason, started)
        try:
            return reply.model_validate_json(choice.message.content or ""), usage
        except ValidationError as exc:
            raise LlmError("llm_failed", "Groq returned an unusable reply.") from exc

    async def complete(self, model: str, messages: list[Message]) -> tuple[str, Usage]:
        parts: list[str] = []
        usage = Usage()
        async for item in self.stream(model, messages):
            if isinstance(item, Usage):
                usage = item
            else:
                parts.append(item)
        return "".join(parts), usage


def _not_configured() -> LlmError:
    return LlmError(
        "llm_not_configured", "GROQ_API_KEY is not set. Add it to .env and restart the API."
    )


def _log_call(model: str, usage: Usage, finish_reason: str | None, started: float) -> None:
    logger.info(
        "llm model=%s input_tokens=%d output_tokens=%d finish=%s latency_ms=%d",
        model,
        usage.input_tokens,
        usage.output_tokens,
        finish_reason,
        (time.perf_counter() - started) * 1000,
    )


def _param(message: Message) -> ChatCompletionMessageParam:
    if message.images:
        parts: list[ChatCompletionContentPartParam] = [{"type": "text", "text": message.content}]
        for image in message.images:
            url = f"data:image/jpeg;base64,{base64.b64encode(image).decode()}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        return {"role": "user", "content": parts}
    if message.role == "system":
        return {"role": "system", "content": message.content}
    if message.role == "user":
        return {"role": "user", "content": message.content}
    return {"role": "assistant", "content": message.content}


def _translate(exc: groq.APIError) -> LlmError:
    if isinstance(exc, groq.RateLimitError):
        seconds = _retry_after(exc.response.headers.get("retry-after"))
        wait = f"Try again in {seconds} seconds." if seconds else "Try again later."
        return LlmError("rate_limited", f"Groq's rate limit is reached. {wait}", seconds)
    if isinstance(exc, groq.AuthenticationError | groq.PermissionDeniedError):
        return LlmError("llm_auth_failed", "Groq rejected the API key. Check GROQ_API_KEY.")
    if isinstance(exc, groq.APIStatusError) and exc.status_code == 413:
        return LlmError("too_large", "The question and its evidence are too long for Groq.")
    if isinstance(exc, groq.APIConnectionError):
        return LlmError("llm_unreachable", "Groq could not be reached. Check the connection.")
    logger.error("groq request failed: %s", exc)
    return LlmError("llm_failed", "Groq could not answer this request.")


def _retry_after(value: str | None) -> int | None:
    try:
        return max(1, round(float(value))) if value else None
    except ValueError:
        return None
