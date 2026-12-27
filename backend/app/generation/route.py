"""Decide whether a question goes to the tables, the documents or both."""

import logging
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.generation.prompt import route_messages
from app.llm.groq import GroqClient, LlmError, Usage
from app.retrieval.tables import Table
from app.storage.vectors import Passage

logger = logging.getLogger(__name__)

RouteName = Literal["sql", "vector", "both"]


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: RouteName
    order: Literal["parallel", "tables_first", "documents_first"]
    table_question: str
    document_question: str
    tables: list[str]


async def choose_route(
    llm: GroqClient, model: str, question: str, tables: list[Table], passages: list[Passage]
) -> tuple[Route, Usage]:
    """Ask the model only if there is a choice. If it can't be asked, use both."""
    both = Route(
        route="both",
        order="parallel",
        table_question=question,
        document_question=question,
        tables=[],
    )
    if not tables or not passages:
        only: RouteName = "sql" if tables else "vector"
        return both.model_copy(update={"route": only}), Usage()
    try:
        route, usage = await llm.structured(
            model, route_messages(question, tables, passages), Route
        )
    except LlmError as exc:
        logger.warning("routing failed code=%s, using both", exc.code)
        return both, Usage()
    known = {table.info.name for table in tables}
    return (
        route.model_copy(
            update={
                "table_question": route.table_question.strip() or question,
                "document_question": route.document_question.strip() or question,
                "tables": [name for name in route.tables if name in known],
            }
        ),
        usage,
    )
