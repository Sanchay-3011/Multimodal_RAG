import asyncio
import logging
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.generation.citations import CitationFilter, Cite, Text
from app.generation.prompt import (
    answer_messages,
    rewrite_messages,
    sql_messages,
    table_answer_messages,
)
from app.llm.groq import GroqClient, Message, Usage
from app.retrieval.search import Searcher
from app.retrieval.sql_check import SqlRejected
from app.retrieval.sql_run import QueryFailed
from app.retrieval.tables import Table, TableAnswer, TableSearcher, table_cards
from app.storage.vectors import Passage

logger = logging.getLogger(__name__)

NO_ANSWER = "NO_ANSWER"
NO_EVIDENCE_TEXT = "I couldn't find an answer to that in your files."
SQL_RETRIES = 2

Status = Literal["answered", "no_evidence", "unsupported"]
SourceKind = Literal["documents", "tables"]


@dataclass(frozen=True)
class Citation:
    number: int
    source: Passage | TableAnswer


@dataclass(frozen=True)
class Done:
    status: Status
    question: str  # as searched, after any rewriting
    usage: Usage


Event = Text | Citation | Done


class SqlFailed(Exception):
    """The model never managed to write a query that works."""


class SqlPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    can_answer: bool
    sql: str


@dataclass(frozen=True)
class Models:
    answer: str
    rewrite: str
    sql: str


@dataclass
class _Outcome:
    """What the steps of one answer add up to."""

    status: Status = "no_evidence"
    usage: Usage = field(default_factory=Usage)
    sources: int = 0
    rejected: list[int] = field(default_factory=list)


class Answerer:
    def __init__(
        self,
        searcher: Searcher,
        tables: TableSearcher,
        llm: GroqClient,
        models: Models,
        passages: int,
    ) -> None:
        self._searcher = searcher
        self._tables = tables
        self._llm = llm
        self._models = models
        self._passages = passages

    async def answer(
        self,
        workspace_id: str,
        question: str,
        history: list[Message],
        source: SourceKind = "documents",
    ) -> AsyncIterator[Event]:
        started = time.perf_counter()
        outcome = _Outcome()
        if history:
            rewritten, usage = await self._llm.complete(
                self._models.rewrite, rewrite_messages(question, history)
            )
            outcome.usage += usage
            question = rewritten.strip() or question
        steps = self._from_documents if source == "documents" else self._from_tables
        async for event in steps(workspace_id, question, outcome):
            yield event
        if outcome.status == "no_evidence":
            yield Text(NO_EVIDENCE_TEXT)
        logger.info(
            "answer route=%s workspace=%s status=%s sources=%d rejected_citations=%s"
            " input_tokens=%d output_tokens=%d latency_ms=%d",
            source,
            workspace_id,
            outcome.status,
            outcome.sources,
            outcome.rejected,
            outcome.usage.input_tokens,
            outcome.usage.output_tokens,
            (time.perf_counter() - started) * 1000,
        )
        yield Done(outcome.status, question, outcome.usage)

    async def _from_documents(
        self, workspace_id: str, question: str, outcome: _Outcome
    ) -> AsyncIterator[Event]:
        passages = await asyncio.to_thread(
            self._searcher.search, workspace_id, question, self._passages
        )
        if passages:
            async for event in self._write(answer_messages(question, passages), passages, outcome):
                yield event

    async def _from_tables(
        self, workspace_id: str, question: str, outcome: _Outcome
    ) -> AsyncIterator[Event]:
        tables = await asyncio.to_thread(self._tables.find, workspace_id, question)
        if not tables:
            return
        found = await self._query(question, tables, outcome)
        if found:
            messages = table_answer_messages(question, found)
            async for event in self._write(messages, [found], outcome):
                yield event

    async def _query(
        self, question: str, tables: list[Table], outcome: _Outcome
    ) -> TableAnswer | None:
        """Have the model write a query and run it. None means the tables can't answer."""
        cards = table_cards(tables)
        failures: list[tuple[str, str]] = []
        while len(failures) <= SQL_RETRIES:
            plan, usage = await self._llm.structured(
                self._models.sql, sql_messages(question, cards, failures), SqlPlan
            )
            outcome.usage += usage
            if not plan.can_answer:
                return None
            try:
                return await asyncio.to_thread(self._tables.query, plan.sql, tables)
            except (SqlRejected, QueryFailed) as exc:
                logger.warning("sql failed error=%s sql=%s", exc, " ".join(plan.sql.split()))
                failures.append((plan.sql, str(exc)))
        raise SqlFailed

    async def _write(
        self,
        messages: list[Message],
        sources: Sequence[Passage | TableAnswer],
        outcome: _Outcome,
    ) -> AsyncIterator[Event]:
        """Stream the answer, checking its citations. A refusal yields nothing."""
        outcome.sources = len(sources)
        citations = CitationFilter(len(sources))
        opening = ""  # held back until we know that it isn't NO_ANSWER
        refused: bool | None = None
        async for item in self._llm.stream(self._models.answer, messages):
            if isinstance(item, Usage):
                outcome.usage += item
                continue
            if refused is None:
                opening += item
                if NO_ANSWER.startswith(opening.strip()):
                    continue
                refused = opening.strip().startswith(NO_ANSWER)
                item = opening.lstrip()
            if not refused:
                for event in _events(citations.feed(item), sources):
                    yield event
        if refused is not False:  # NO_ANSWER, or nothing at all
            return
        for event in _events(citations.finish(), sources):
            yield event
        outcome.status = "answered" if citations.cited else "unsupported"
        outcome.rejected = citations.rejected


def _events(items: list[Text | Cite], sources: Sequence[Passage | TableAnswer]) -> list[Event]:
    return [
        Citation(item.number, sources[item.number - 1]) if isinstance(item, Cite) else item
        for item in items
    ]
