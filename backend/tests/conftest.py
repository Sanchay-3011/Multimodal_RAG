from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.generation.answer import Answerer
from app.main import create_app
from app.retrieval.search import Searcher
from app.services import Services
from app.worker import Worker
from tests.fakes import FakeEmbedder, FakeLlm, FakeParser, FakeReranker, FakeVectors


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        max_upload_mb=1,
        worker_lease_seconds=30,
        embedding_model="fake",
        reranker_model="fake",
        llm_model="answer-model",
        llm_rewrite_model="rewrite-model",
        groq_api_key=None,
    )


@pytest.fixture
def vectors() -> FakeVectors:
    return FakeVectors()


@pytest.fixture
def llm() -> FakeLlm:
    return FakeLlm()


Build = Callable[[Settings], Services]


@pytest.fixture
def build(vectors: FakeVectors, llm: FakeLlm) -> Build:
    def services(settings: Settings) -> Services:
        searcher = Searcher(settings.db_path, FakeEmbedder(), FakeReranker(), vectors, 30)
        answerer = Answerer(searcher, llm, settings.llm_model, settings.llm_rewrite_model, 6)
        return Services(vectors, searcher, answerer, llm)

    return services


@pytest.fixture
def client(settings: Settings, build: Build) -> Iterator[TestClient]:
    with TestClient(create_app(settings, build)) as test_client:
        yield test_client


@pytest.fixture
def worker(settings: Settings, vectors: FakeVectors) -> Worker:
    worker = make_worker(settings, vectors)
    worker.prepare()
    return worker


def make_worker(settings: Settings, vectors: FakeVectors) -> Worker:
    return Worker(settings, FakeParser(), FakeEmbedder(), vectors)


def upload(
    client: TestClient, name: str, content: bytes, workspace: str = "ws1", status: int = 202
) -> dict[str, Any]:
    response = client.post(f"/workspaces/{workspace}/files", files={"file": (name, content)})
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    return body


def get_job(client: TestClient, job_id: str, workspace: str = "ws1") -> dict[str, Any]:
    response = client.get(f"/workspaces/{workspace}/jobs/{job_id}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def raw_files(settings: Settings) -> list[str]:
    return sorted(path.name for path in (settings.data_dir / "raw").iterdir())


def incoming_files(settings: Settings) -> list[str]:
    return sorted(path.name for path in (settings.data_dir / "incoming").iterdir())
