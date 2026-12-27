"""Find the uploaded tables that a question is about, and query them."""

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from app.ingestion.document import TableInfo
from app.retrieval.search import Searcher
from app.retrieval.sql_check import check_sql
from app.retrieval.sql_run import Limits, QueryResult, Source, run_query
from app.storage import metadata
from app.storage.db import connect
from app.storage.file_store import FileStore

logger = logging.getLogger(__name__)

# About 4,000 tokens, which leaves room within Groq's 8,000 per minute.
MAX_CARD_CHARS = 12_000


@dataclass(frozen=True)
class Table:
    file_id: str
    file_name: str
    info: TableInfo  # its name is unique among the tables found together
    path: Path


@dataclass(frozen=True)
class TableAnswer:
    sql: str
    tables: list[Table]
    result: QueryResult


class TableSearcher:
    def __init__(
        self, db_path: Path, store: FileStore, searcher: Searcher, limit: int, limits: Limits
    ) -> None:
        self._db_path = db_path
        self._store = store
        self._searcher = searcher
        self._limit = limit
        self._limits = limits

    def find(
        self, workspace_id: str, question: str, files: Sequence[str] | None = None
    ) -> list[Table]:
        """Find the best tables. Blocking, so call it from a worker thread."""
        cards = self._searcher.search(
            workspace_id, question, self._limit, modalities=("table",), files=files
        )
        tables: list[Table] = []
        with connect(self._db_path) as conn:
            for card in cards:
                file = metadata.get_file(conn, workspace_id, card.file_id)
                if file is None or not file.tables or not file.tables_file:
                    continue
                if card.table_index is None or card.table_index >= len(file.tables):
                    continue
                info = file.tables[card.table_index]
                path = self._store.tables_path(file.tables_file)
                tables.append(Table(file.id, file.file_name, info, path))
        return _unique_names(tables)

    def query(self, sql: str, tables: list[Table]) -> TableAnswer:
        """Check and run generated SQL. Raises SqlRejected or QueryFailed."""
        started = time.perf_counter()
        by_name = {table.info.name: table for table in tables}
        checked, used = check_sql(sql, by_name)
        sources = [Source(name, by_name[name].path, by_name[name].info.stored_as) for name in used]
        result = run_query(checked, sources, self._limits)
        logger.info(
            "sql tables=%s rows=%d truncated=%s latency_ms=%d sql=%s",
            sorted(used),
            len(result.rows),
            result.truncated,
            (time.perf_counter() - started) * 1000,
            " ".join(checked.split()),
        )
        return TableAnswer(
            checked, [table for name, table in by_name.items() if name in used], result
        )


def _unique_names(tables: list[Table]) -> list[Table]:
    """Two files may both hold a table called "orders"."""
    taken: set[str] = set()
    renamed = []
    for table in tables:
        name, suffix = table.info.name, 2
        while name in taken:
            name, suffix = f"{table.info.name}_{suffix}", suffix + 1
        taken.add(name)
        renamed.append(replace(table, info=table.info.model_copy(update={"name": name})))
    return renamed


def table_cards(tables: list[Table]) -> list[str]:
    """Describe the tables, leaving out examples if they would not fit in the prompt."""
    for detail in (True, False):
        cards = [table.info.describe(examples=detail) for table in tables]
        if sum(map(len, cards)) <= MAX_CARD_CHARS:
            return cards
    share = MAX_CARD_CHARS // len(cards)
    return [card if len(card) <= share else f"{card[:share]}\n(more columns cut)" for card in cards]
