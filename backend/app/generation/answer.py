import asyncio
import logging
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.generation.citations import CitationFilter, Cite, Text
from app.generation.evidence import ImageReader, Images
from app.generation.prompt import (
    answer_messages,
    combined_answer_messages,
    rewrite_messages,
    sql_messages,
    table_answer_messages,
)
from app.generation.route import Route, RouteName, choose_route
from app.llm.groq import GroqClient, LlmError, Message, Usage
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
SourceKind = Literal["auto", "documents", "tables"]

MAX_LOOKUP_CHARS = 300


@dataclass(frozen=True)
class Scope:
    """Where to look for an answer."""

    workspace_id: str
    files: Sequence[str] | None = None  # None means all files


@dataclass(frozen=True)
class Citation:
    number: int
    source: Passage | TableAnswer


@dataclass(frozen=True)
class Done:
    status: Status
    question: str  # as searched, after any rewriting
    usage: Usage
    route: RouteName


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
    router: str


@dataclass
class _Outcome:
    """What the steps of one answer add up to."""

    status: Status = "no_evidence"
    usage: Usage = field(default_factory=Usage)
    route: RouteName = "vector"
    rejected: list[int] = field(default_factory=list)


class Answerer:
    def __init__(
        self,
        searcher: Searcher,
        tables: TableSearcher,
        llm: GroqClient,
        models: Models,
        passages: int,
        images: ImageReader,
    ) -> None:
        self._searcher = searcher
        self._tables = tables
        self._llm = llm
        self._models = models
        self._passages = passages
        self._images = images

    async def answer(
        self,
        workspace_id: str,
        question: str,
        history: list[Message],
        source: SourceKind = "auto",
        files: Sequence[str] | None = None,  # None means all files
    ) -> AsyncIterator[Event]:
        started = time.perf_counter()
        outcome = _Outcome()
        if history:
            rewritten, usage = await self._llm.complete(
                self._models.rewrite, rewrite_messages(question, history)
            )
            outcome.usage += usage
            question = rewritten.strip() or question
        sources = await self._gather(Scope(workspace_id, files), question, source, outcome)
        if sources:
            async for event in self._write(question, sources, outcome):
                yield event
        if outcome.status == "no_evidence":
            yield Text(NO_EVIDENCE_TEXT)
        logger.info(
            "answer route=%s workspace=%s status=%s sources=%d rejected_citations=%s"
            " input_tokens=%d output_tokens=%d latency_ms=%d",
            outcome.route,
            workspace_id,
            outcome.status,
            len(sources),
            outcome.rejected,
            outcome.usage.input_tokens,
            outcome.usage.output_tokens,
            (time.perf_counter() - started) * 1000,
        )
        yield Done(outcome.status, question, outcome.usage, outcome.route)

    async def _gather(
        self, scope: Scope, question: str, source: SourceKind, outcome: _Outcome
    ) -> list[Passage | TableAnswer]:
        """Collect the evidence for an answer, from the tables, the documents or both."""
        # Searching is local and cheap, so look in both places before choosing.
        tables = [] if source == "documents" else await self._find_tables(scope, question)
        passages = [] if source == "tables" else await self._search(scope, question)
        route, usage = await choose_route(
            self._llm, self._models.router, question, tables, passages
        )
        outcome.usage += usage
        outcome.route = route.route
        logger.info("route=%s order=%s tables=%s", route.route, route.order, route.tables)
        if route.route == "vector":
            return [*passages]
        if route.route == "sql":
            found = await self._query(question, _chosen(tables, route), outcome)
            return [found] if found else []

        if route.document_question != question:
            passages = await self._search(scope, route.document_question)
        context = passages if route.order == "documents_first" else []
        result: TableAnswer | None = None
        try:
            result = await self._query(
                route.table_question, _chosen(tables, route), outcome, context
            )
        except SqlFailed:
            logger.warning("no working query, answering from the documents alone")
        if result and route.order == "tables_first":
            passages = await self._search(
                scope, f"{route.document_question} {_result_text(result)}"
            )
        return [*([result] if result else []), *passages]

    async def route(self, workspace_id: str, question: str) -> Route:
        """Choose a route without answering, so that evals can check it."""
        tables = await self._find_tables(Scope(workspace_id), question)
        passages = await self._search(Scope(workspace_id), question)
        route, _ = await choose_route(self._llm, self._models.router, question, tables, passages)
        return route

    async def _find_tables(self, scope: Scope, question: str) -> list[Table]:
        return await asyncio.to_thread(self._tables.find, scope.workspace_id, question, scope.files)

    async def _search(self, scope: Scope, question: str) -> list[Passage]:
        def find() -> list[Passage]:
            found = self._searcher.search(
                scope.workspace_id, question, self._passages, files=scope.files
            )
            return found + self._searcher.neighbours(scope.workspace_id, found)

        return await asyncio.to_thread(find)

    async def _query(
        self,
        question: str,
        tables: list[Table],
        outcome: _Outcome,
        context: Sequence[Passage] = (),
    ) -> TableAnswer | None:
        """Have the model write a query and run it. None means the tables can't answer."""
        cards = table_cards(tables)
        failures: list[tuple[str, str]] = []
        while len(failures) <= SQL_RETRIES:
            plan, usage = await self._llm.structured(
                self._models.sql, sql_messages(question, cards, failures, context), SqlPlan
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
        question: str,
        sources: Sequence[Passage | TableAnswer],
        outcome: _Outcome,
    ) -> AsyncIterator[Event]:
        """Stream the answer, checking its citations. A refusal yields nothing."""
        citations = CitationFilter(len(sources))
        opening = ""  # held back until we know that it isn't NO_ANSWER
        refused: bool | None = None
        async for item in self._reply(question, sources):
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

    async def _reply(
        self, question: str, sources: Sequence[Passage | TableAnswer]
    ) -> AsyncIterator[str | Usage]:
        """Stream the model's answer. If images make the request too large, go without."""
        images = await asyncio.to_thread(self._images.read, sources)
        started = False
        try:
            async for item in self._llm.stream(
                self._models.answer, _messages(question, sources, images)
            ):
                started = True
                yield item
            return
        except LlmError as exc:
            if started or not images or exc.code != "too_large":
                raise
        logger.warning("request too large, answering from the image descriptions alone")
        async for item in self._llm.stream(self._models.answer, _messages(question, sources, {})):
            yield item


def _messages(
    question: str, sources: Sequence[Passage | TableAnswer], images: Images
) -> list[Message]:
    passages = [item for item in sources if isinstance(item, Passage)]
    if len(passages) == len(sources):
        return answer_messages(question, passages, images)
    if len(sources) == 1 and isinstance(sources[0], TableAnswer):
        return table_answer_messages(question, sources[0])
    return combined_answer_messages(question, sources, images)


def _chosen(tables: list[Table], route: Route) -> list[Table]:
    return [table for table in tables if table.info.name in route.tables] or tables


def _result_text(answer: TableAnswer) -> str:
    """The words of a result, to search the documents for what it names."""
    words = [str(cell) for row in answer.result.rows for cell in row if isinstance(cell, str)]
    return " ".join(dict.fromkeys(words))[:MAX_LOOKUP_CHARS]


def _events(items: list[Text | Cite], sources: Sequence[Passage | TableAnswer]) -> list[Event]:
    return [
        Citation(item.number, sources[item.number - 1]) if isinstance(item, Cite) else item
        for item in items
    ]
