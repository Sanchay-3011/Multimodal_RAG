"""Describe images with the vision model. Used by the worker, which isn't async."""

import asyncio
import hashlib
import logging
from collections.abc import Callable
from pathlib import Path

from pydantic import SecretStr

from app.llm.groq import GroqClient, LlmError, Message
from app.prompts import load_prompt

logger = logging.getLogger(__name__)

MAX_WAIT_SECONDS = 90
MAX_WAITS = 5


class Captioner:
    def __init__(self, api_key: SecretStr | None, model: str) -> None:
        self._api_key = api_key
        self.model_name = model

    def describe(self, paths: list[Path], done: Callable[[int, str], None]) -> LlmError | None:
        """Describe each image and report it through done(position, caption).

        Stops at the first error that waiting a little can't fix, and returns it. The
        captions reported before that are still good.
        """
        return asyncio.run(self._describe(paths, done))

    async def _describe(
        self, paths: list[Path], done: Callable[[int, str], None]
    ) -> LlmError | None:
        client = GroqClient(self._api_key)
        try:
            for position, path in enumerate(paths):
                done(position, await self._one(client, path))
        except LlmError as exc:
            logger.warning("captioning stopped code=%s", exc.code)
            return exc
        finally:
            await client.close()
        return None

    async def _one(self, client: GroqClient, path: Path) -> str:
        messages = [
            Message("system", load_prompt("caption")),
            Message("user", "Describe this image.", (path.read_bytes(),)),
        ]
        for _ in range(MAX_WAITS):
            try:
                text, usage = await client.complete(self.model_name, messages)
                logger.info(
                    "caption tokens_in=%d tokens_out=%d", usage.input_tokens, usage.output_tokens
                )
                return text.strip()
            except LlmError as exc:
                if exc.code != "rate_limited" or (exc.retry_after or 0) > MAX_WAIT_SECONDS:
                    raise
                await asyncio.sleep((exc.retry_after or 20) + 1)
        raise LlmError("rate_limited", "Groq's rate limit is reached. Try again later.")


def image_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
