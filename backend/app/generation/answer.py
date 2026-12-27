import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal

from app.generation.citations import CitationFilter, Cite, Text
from app.generation.prompt import answer_messages, rewrite_messages
from app.llm.groq import GroqClient, Message, Usage
from app.retrieval.search import Searcher
from app.storage.vectors import Passage

logger = logging.getLogger(__name__)

NO_ANSWER = "NO_ANSWER"
NO_EVIDENCE_TEXT = "I couldn't find an answer to that in your files."

Status = Literal["answered", "no_evidence", "unsupported"]


@dataclass(frozen=True)
class Citation:
    number: int
    passage: Passage


@dataclass(frozen=True)
class Done:
    status: Status
    question: str  # as searched, after any rewriting
    usage: Usage


Event = Text | Citation | Done


class Answerer:
    def __init__(
        self,
        searcher: Searcher,
        llm: GroqClient,
        answer_model: str,
        rewrite_model: str,
        passages: int,
    ) -> None:
        self._searcher = searcher
        self._llm = llm
        self._answer_model = answer_model
        self._rewrite_model = rewrite_model
        self._passages = passages

    async def answer(
        self, workspace_id: str, question: str, history: list[Message]
    ) -> AsyncIterator[Event]:
        started = time.perf_counter()
        usage = Usage()
        if history:
            rewritten, usage = await self._llm.complete(
                self._rewrite_model, rewrite_messages(question, history)
            )
            question = rewritten.strip() or question
        passages = await asyncio.to_thread(
            self._searcher.search, workspace_id, question, self._passages
        )
        status: Status = "no_evidence"
        rejected: list[int] = []
        if not passages:
            yield Text(NO_EVIDENCE_TEXT)
        else:
            citations = CitationFilter(len(passages))
            opening = ""  # held back until we know that it isn't NO_ANSWER
            refused: bool | None = None
            async for item in self._llm.stream(
                self._answer_model, answer_messages(question, passages)
            ):
                if isinstance(item, Usage):
                    usage += item
                    continue
                if refused is None:
                    opening += item
                    if NO_ANSWER.startswith(opening.strip()):
                        continue
                    refused = opening.strip().startswith(NO_ANSWER)
                    item = opening.lstrip()
                if not refused:
                    for event in _events(citations.feed(item), passages):
                        yield event
            if refused is False:
                for event in _events(citations.finish(), passages):
                    yield event
                status = "answered" if citations.cited else "unsupported"
                rejected = citations.rejected
            else:  # NO_ANSWER, or nothing at all
                yield Text(NO_EVIDENCE_TEXT)
        logger.info(
            "answer workspace=%s status=%s passages=%d rejected_citations=%s"
            " input_tokens=%d output_tokens=%d latency_ms=%d",
            workspace_id,
            status,
            len(passages),
            rejected,
            usage.input_tokens,
            usage.output_tokens,
            (time.perf_counter() - started) * 1000,
        )
        yield Done(status, question, usage)


def _events(items: list[Text | Cite], passages: list[Passage]) -> list[Event]:
    return [
        Citation(item.number, passages[item.number - 1]) if isinstance(item, Cite) else item
        for item in items
    ]
