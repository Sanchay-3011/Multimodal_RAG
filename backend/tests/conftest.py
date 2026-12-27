from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.worker import Worker


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", max_upload_mb=1, worker_lease_seconds=30)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def worker(settings: Settings) -> Worker:
    worker = Worker(settings)
    worker.prepare()
    return worker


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
