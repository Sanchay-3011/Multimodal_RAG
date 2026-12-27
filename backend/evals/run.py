"""Run the golden questions: python -m evals.run [--answers documents|tables|mixed|all] [--routes]

Search is scored locally and costs nothing. --answers also asks Groq and spaces the
requests out to stay under its per-minute limits.
"""

import argparse
import asyncio
import json
import logging
import re
import statistics
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from qdrant_client import QdrantClient

from app.config import Settings
from app.generation.answer import Citation, Done, SourceKind, SqlFailed
from app.generation.citations import Text
from app.ingestion.parse import DocumentParser, ParserConfig
from app.ingestion.upload import accept_upload
from app.llm.caption import Captioner
from app.llm.embeddings import Embedder
from app.llm.groq import LlmError
from app.retrieval.tables import TableAnswer
from app.services import Services, create_services, create_vector_store
from app.storage import metadata
from app.storage.db import connect
from app.storage.file_store import FileStore
from app.storage.vectors import Passage, SearchMode
from app.worker import Worker, create_recording_reader

HERE = Path(__file__).parent
WORKSPACE = "evals"
SETUPS: list[tuple[str, SearchMode, bool]] = [
    ("dense", "dense", False),
    ("hybrid", "hybrid", False),
    ("dense + rerank", "dense", True),
    ("hybrid + rerank", "hybrid", True),
]


@dataclass(frozen=True)
class Golden:
    id: str
    question: str
    file: str | None  # None means that the files don't hold the answer
    evidence: str | None
    answer: list[str]  # patterns that must all appear
    wrong: list[str]  # patterns that must not appear, such as a similar product's value


@dataclass(frozen=True)
class GoldenTable:
    id: str
    question: str
    files: list[str]  # every file the query needs. Empty means there is no answer.
    answer: list[str]
    wrong: list[str]


@dataclass(frozen=True)
class Reply:
    text: str
    files: set[str]
    result: TableAnswer | None
    status: str
    route: str


def load_tables(name: str) -> list[GoldenTable]:
    lines = (HERE / name).read_text(encoding="utf-8").splitlines()
    return [GoldenTable(**json.loads(line)) for line in lines]


def load_golden() -> list[Golden]:
    lines = (HERE / "golden.jsonl").read_text(encoding="utf-8").splitlines()
    return [Golden(**json.loads(line)) for line in lines]


def ingest(settings: Settings) -> None:
    """Send the corpus through the real upload and worker code."""
    embedder = Embedder(settings.embedding_model)
    parser = DocumentParser(
        ParserConfig(
            settings.embedding_model,
            settings.chunk_max_tokens,
            settings.max_pages,
            settings.max_figures,
        ),
        settings.parse_timeout_seconds,
    )
    worker = Worker(
        settings,
        parser,
        embedder,
        create_vector_store(settings, embedder),
        Captioner(settings.groq_api_key, settings.vlm_model),
        create_recording_reader(settings),
    )
    worker.prepare()
    store = FileStore(settings.data_dir)
    for path in sorted((HERE / "corpus").iterdir()):
        with path.open("rb") as file:
            accept_upload(settings, store, WORKSPACE, path.name, file)
    try:
        while worker.run_once():
            pass
    finally:
        parser.close()
    with connect(settings.db_path) as conn:
        for item in metadata.list_files(conn, WORKSPACE):
            job = metadata.latest_job(conn, WORKSPACE, item.id)
            if job.state != "ready":
                raise SystemExit(f"{item.file_name}: {job.state}")
            print(f"  {item.file_name}: {item.chunk_count} chunks")


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower()


def score_search(services: Services, golden: list[Golden], limit: int) -> None:
    answerable = [item for item in golden if item.evidence]
    print(f"\nSearch, {len(answerable)} answerable questions")
    print(f"{'setup':<17}{'recall@1':>9}{f'recall@{limit}':>10}{'MRR':>7}{'ms':>6}  missed")
    for name, mode, rerank in SETUPS:
        ranks: list[int | None] = []
        latencies: list[float] = []
        for item in answerable:
            started = time.perf_counter()
            found = services.searcher.search(
                WORKSPACE, item.question, limit, mode=mode, rerank=rerank
            )
            latencies.append((time.perf_counter() - started) * 1000)
            hits = [
                rank
                for rank, passage in enumerate(found, start=1)
                if passage.file_name == item.file
                and _squash(item.evidence or "") in _squash(passage.text)
            ]
            ranks.append(hits[0] if hits else None)
        missed = [item.id for item, rank in zip(answerable, ranks, strict=True) if rank is None]
        print(
            f"{name:<17}{ranks.count(1) / len(ranks):>9.2f}"
            f"{1 - len(missed) / len(ranks):>10.2f}"
            f"{statistics.mean(1 / rank if rank else 0 for rank in ranks):>7.2f}"
            f"{statistics.median(latencies):>6.0f}  {', '.join(missed) or '-'}"
        )


def score_table_search(services: Services, golden: list[GoldenTable], limit: int) -> None:
    answerable = [item for item in golden if item.files]
    missed = []
    for item in answerable:
        found = services.searcher.search(WORKSPACE, item.question, limit, modalities=("table",))
        if not set(item.files) <= {card.file_name for card in found}:
            missed.append(item.id)
    print(f"\nTable search, {len(answerable)} answerable questions")
    print(f"every needed file in the top {limit}: {1 - len(missed) / len(answerable):.2f}", end="")
    print(f"  missed {', '.join(missed) or '-'}")


async def score_answers(services: Services, golden: list[Golden], pause: float) -> None:
    print("\nDocument answers")
    correct = cited = refused = 0
    answerable = sum(1 for item in golden if item.file)
    for position, item in enumerate(golden):
        reply = await _ask(services, item.id, item.question, "documents", pause if position else 0)
        if item.file is None:
            good = reply.status == "no_evidence"
            refused += good
        else:
            right = reply.status == "answered" and _matches(reply.text, item.answer, item.wrong)
            correct += right
            cited += item.file in reply.files
            good = right and item.file in reply.files
        print(
            f"{'ok  ' if good else 'FAIL'} {item.id} [{reply.status}] {_squash(reply.text)[:160]}"
        )
    print(f"\ncorrect answers   {correct}/{answerable}")
    print(f"right file cited  {cited}/{answerable}")
    print(f"correct refusals  {refused}/{len(golden) - answerable}")


async def score_routes(
    services: Services, settings: Settings, expected: list[tuple[str, str, str]], pause: float
) -> None:
    """Check only the choice of route. This doesn't use the answer model's quota."""
    print(f"\nRoutes, chosen by {settings.llm_router_model}")
    good = 0
    for position, (name, question, wanted) in enumerate(expected):
        await asyncio.sleep(pause if position else 0)
        route = await services.answerer.route(WORKSPACE, question)
        # Using both costs more but still finds the evidence.
        good += route.route == wanted
        if route.route != wanted:
            print(f"  {name}: wanted {wanted}, got {route.route}")
        elif wanted == "both":
            print(f"  {name}: {route.order} | {route.table_question} | {route.document_question}")
    print(f"right route  {good}/{len(expected)}")


async def score_mixed_answers(services: Services, golden: list[GoldenTable], pause: float) -> None:
    print("\nMixed answers")
    correct = cited = 0
    for position, item in enumerate(golden):
        reply = await _ask(services, item.id, item.question, "auto", pause if position else 0)
        good = reply.status == "answered" and _matches(reply.text, item.answer, item.wrong)
        correct += good
        cited += set(item.files) <= reply.files
        print(f"{'ok  ' if good else 'FAIL'} {item.id} [{reply.route}] {_squash(reply.text)[:300]}")
        print(f"       cited {', '.join(sorted(reply.files))}")
    print(f"\ncorrect answers       {correct}/{len(golden)}")
    print(f"all files cited       {cited}/{len(golden)}")


async def score_table_answers(services: Services, golden: list[GoldenTable], pause: float) -> None:
    print("\nTable answers")
    correct = results = refused = 0
    answerable = sum(1 for item in golden if item.files)
    for position, item in enumerate(golden):
        reply = await _ask(services, item.id, item.question, "tables", pause if position else 0)
        if not item.files:
            good = reply.status == "no_evidence"
            refused += good
        else:
            good = reply.status == "answered" and _matches(reply.text, item.answer, item.wrong)
            correct += good
            rows = json.dumps(reply.result.result.rows) if reply.result else ""
            results += _matches(rows, item.answer, item.wrong)
        print(
            f"{'ok  ' if good else 'FAIL'} {item.id} [{reply.status}] {_squash(reply.text)[:200]}"
        )
        if reply.result:
            print(f"       {_squash(reply.result.sql)[:400]}")
            print(f"       rows {json.dumps(reply.result.result.rows, ensure_ascii=False)[:200]}")
    print(f"\ncorrect SQL results  {results}/{answerable}")
    print(f"correct answers      {correct}/{answerable}")
    print(f"correct refusals     {refused}/{len(golden) - answerable}")


def _matches(text: str, wanted: list[str], unwanted: list[str]) -> bool:
    text = re.sub(r"(?<=\d)[,\s](?=\d{3}\b)", "", text)  # 1,234 and 1 234 count as 1234
    return all(re.search(pattern, text, re.IGNORECASE) for pattern in wanted) and not any(
        re.search(pattern, text, re.IGNORECASE) for pattern in unwanted
    )


async def _ask(
    services: Services, name: str, question: str, source: SourceKind, pause: float
) -> Reply:
    await asyncio.sleep(pause)
    while True:
        try:
            return await _ask_once(services, question, source)
        except LlmError as exc:
            if exc.code != "rate_limited" or (exc.retry_after or 0) > 120:
                raise SystemExit(f"stopped at {name}: {exc.message}") from exc
            await asyncio.sleep((exc.retry_after or 30) + 1)
        except SqlFailed:
            return Reply("", set(), None, "sql_failed", "sql")


async def _ask_once(services: Services, question: str, source: SourceKind) -> Reply:
    text = ""
    files: set[str] = set()
    result: TableAnswer | None = None
    async for event in services.answerer.answer(WORKSPACE, question, [], source):
        match event:
            case Text(piece):
                text += piece
            case Citation(_, TableAnswer() as result):
                files |= {table.file_name for table in result.tables}
            case Citation(_, Passage() as passage):
                files.add(passage.file_name)
            case Done():
                return Reply(text, files, result, event.status, event.route)
    raise RuntimeError("the answer never finished")


async def main() -> None:
    arguments = argparse.ArgumentParser()
    arguments.add_argument(
        "--answers",
        choices=["documents", "tables", "mixed", "all"],
        help="also ask Groq (uses quota)",
    )
    arguments.add_argument("--routes", action="store_true", help="also check the router")
    arguments.add_argument("--only", default="", help="ask only questions whose ID matches this")
    arguments.add_argument("--pause", type=float, default=25, help="seconds between questions")
    options = arguments.parse_args()
    logging.basicConfig(level=logging.WARNING)

    golden = [item for item in load_golden() if re.search(options.only, item.id)]
    tables = [
        item for item in load_tables("golden_tables.jsonl") if re.search(options.only, item.id)
    ]
    mixed = [item for item in load_tables("golden_mixed.jsonl") if re.search(options.only, item.id)]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data_dir:
        # A separate folder and collection, so evals never touch real data.
        settings = Settings(data_dir=Path(data_dir), qdrant_collection=f"evals_{uuid.uuid4().hex}")
        print(f"embedding {settings.embedding_model}\nreranker  {settings.reranker_model}")
        try:
            ingest(settings)
            services = create_services(settings)
            if any(item.file for item in golden):
                score_search(services, golden, settings.answer_passages)
            if any(item.files for item in tables):
                score_table_search(services, tables, settings.sql_tables)
            if options.routes:
                expected = [
                    *((item.id, item.question, "vector") for item in golden if item.file),
                    *((item.id, item.question, "sql") for item in tables if item.files),
                    *((item.id, item.question, "both") for item in mixed),
                ]
                await score_routes(services, settings, expected, options.pause)
            if options.answers in ("mixed", "all"):
                await score_mixed_answers(services, mixed, options.pause)
            if options.answers in ("documents", "all"):
                print(f"\nanswer model {settings.llm_model}")
                await score_answers(services, golden, options.pause)
            if options.answers in ("tables", "all"):
                print(f"\nSQL model {settings.llm_sql_model}, answer model {settings.llm_model}")
                await score_table_answers(services, tables, options.pause)
            await services.llm.close()
        finally:
            QdrantClient(url=settings.qdrant_url).delete_collection(settings.qdrant_collection)


if __name__ == "__main__":
    asyncio.run(main())
