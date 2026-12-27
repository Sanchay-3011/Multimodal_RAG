"""Run the golden questions: python -m evals.run [--answers]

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
from app.generation.answer import Citation, Done
from app.generation.citations import Text
from app.ingestion.parse import DocumentParser, ParserConfig
from app.ingestion.upload import accept_upload
from app.llm.embeddings import Embedder
from app.llm.groq import LlmError
from app.services import Services, create_services, create_vector_store
from app.storage import metadata
from app.storage.db import connect
from app.storage.file_store import FileStore
from app.storage.vectors import SearchMode
from app.worker import Worker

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


def load_golden() -> list[Golden]:
    lines = (HERE / "golden.jsonl").read_text(encoding="utf-8").splitlines()
    return [Golden(**json.loads(line)) for line in lines]


def ingest(settings: Settings) -> None:
    """Send the corpus through the real upload and worker code."""
    embedder = Embedder(settings.embedding_model)
    parser = DocumentParser(
        ParserConfig(settings.embedding_model, settings.chunk_max_tokens, settings.max_pages),
        settings.parse_timeout_seconds,
    )
    worker = Worker(settings, parser, embedder, create_vector_store(settings, embedder))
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


async def score_answers(services: Services, golden: list[Golden], pause: float) -> None:
    print("\nAnswers")
    correct = cited = refused = 0
    answerable = sum(1 for item in golden if item.file)
    for position, item in enumerate(golden):
        if position:
            await asyncio.sleep(pause)
        while True:
            try:
                text, files, done = await _ask(services, item.question)
                break
            except LlmError as exc:
                if exc.code != "rate_limited" or (exc.retry_after or 0) > 120:
                    raise SystemExit(f"stopped at {item.id}: {exc.message}") from exc
                await asyncio.sleep((exc.retry_after or 30) + 1)
        if item.file is None:
            good = done.status == "no_evidence"
            refused += good
        else:
            right = (
                done.status == "answered"
                and all(re.search(pattern, text, re.IGNORECASE) for pattern in item.answer)
                and not any(re.search(pattern, text, re.IGNORECASE) for pattern in item.wrong)
            )
            correct += right
            cited += item.file in files
            good = right and item.file in files
        print(f"{'ok  ' if good else 'FAIL'} {item.id} [{done.status}] {_squash(text)[:160]}")
    print(f"\ncorrect answers   {correct}/{answerable}")
    print(f"right file cited  {cited}/{answerable}")
    print(f"correct refusals  {refused}/{len(golden) - answerable}")


async def _ask(services: Services, question: str) -> tuple[str, set[str], Done]:
    text = ""
    files: set[str] = set()
    async for event in services.answerer.answer(WORKSPACE, question, []):
        match event:
            case Text(piece):
                text += piece
            case Citation(_, passage):
                files.add(passage.file_name)
            case Done():
                return text, files, event
    raise RuntimeError("the answer never finished")


async def main() -> None:
    arguments = argparse.ArgumentParser()
    arguments.add_argument("--answers", action="store_true", help="also ask Groq (uses quota)")
    arguments.add_argument("--pause", type=float, default=25, help="seconds between questions")
    options = arguments.parse_args()
    logging.basicConfig(level=logging.WARNING)

    golden = load_golden()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data_dir:
        # A separate folder and collection, so evals never touch real data.
        settings = Settings(data_dir=Path(data_dir), qdrant_collection=f"evals_{uuid.uuid4().hex}")
        print(f"embedding {settings.embedding_model}\nreranker  {settings.reranker_model}")
        try:
            ingest(settings)
            services = create_services(settings)
            score_search(services, golden, settings.answer_passages)
            if options.answers:
                print(f"\nanswer model {settings.llm_model}")
                await score_answers(services, golden, options.pause)
            await services.llm.close()
        finally:
            QdrantClient(url=settings.qdrant_url).delete_collection(settings.qdrant_collection)


if __name__ == "__main__":
    asyncio.run(main())
