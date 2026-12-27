import hashlib
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.config import MIB, Settings
from app.main import create_app
from app.storage import metadata
from app.worker import Worker
from tests.conftest import Build, get_job, incoming_files, raw_files, upload


def error_code(client: TestClient, name: str, content: bytes, status: int) -> str:
    code: str = upload(client, name, content, status=status)["error"]["code"]
    return code


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok", "qdrant": "ok"}


def test_upload_queues_a_job_and_stores_the_file(client: TestClient, settings: Settings) -> None:
    body = upload(client, "notes.txt", b"hello")
    assert body["state"] == "queued"
    assert body["duplicate"] is False
    assert get_job(client, body["job_id"])["state"] == "queued"

    file = client.get(f"/workspaces/ws1/files/{body['file_id']}").json()
    assert file["file_name"] == "notes.txt"
    assert file["sha256"] == hashlib.sha256(b"hello").hexdigest()
    assert file["size_bytes"] == 5
    assert (settings.data_dir / "raw" / body["file_id"]).read_bytes() == b"hello"
    assert incoming_files(settings) == []


def test_unsupported_and_empty_files(client: TestClient, settings: Settings) -> None:
    assert error_code(client, "run.exe", b"MZ", 415) == "unsupported_type"
    assert error_code(client, "noextension", b"x", 415) == "unsupported_type"
    assert error_code(client, "empty.txt", b"", 400) == "empty_file"
    assert raw_files(settings) == incoming_files(settings) == []


def test_size_limit_is_exact(client: TestClient, settings: Settings) -> None:
    upload(client, "fits.txt", b"a" * MIB)
    assert error_code(client, "over.txt", b"a" * (MIB + 1), 413) == "file_too_large"
    assert len(raw_files(settings)) == 1
    assert incoming_files(settings) == []


@pytest.mark.parametrize("chunked", [True, False])
def test_oversized_body(client: TestClient, settings: Settings, chunked: bool) -> None:
    head = (
        b'--b\r\nContent-Disposition: form-data; name="file"; filename="big.txt"\r\n'
        b"Content-Type: text/plain\r\n\r\n"
    )

    def body() -> Iterator[bytes]:
        yield head
        for _ in range(5):
            yield b"a" * MIB
        yield b"\r\n--b--\r\n"

    response = client.post(
        "/workspaces/ws1/files",
        content=body() if chunked else b"".join(body()),
        headers={"Content-Type": "multipart/form-data; boundary=b"},
    )
    assert ("content-length" in response.request.headers) is not chunked
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "file_too_large"
    assert raw_files(settings) == []


@pytest.mark.parametrize(
    "name", ["../../evil.txt", "..\\..\\evil.txt", "C:\\Windows\\evil.txt", "/etc/evil.txt"]
)
def test_path_like_names_stay_in_storage(client: TestClient, settings: Settings, name: str) -> None:
    body = upload(client, name, b"x")
    file = client.get(f"/workspaces/ws1/files/{body['file_id']}").json()
    assert file["file_name"] == "evil.txt"
    assert raw_files(settings) == [body["file_id"]]
    assert not list(settings.data_dir.parent.rglob("evil.txt"))


def test_invalid_requests(client: TestClient) -> None:
    missing = client.post("/workspaces/ws1/files")
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "invalid_request"
    bad_workspace = client.get("/workspaces/bad%20id/files")
    assert bad_workspace.status_code == 422


def test_same_file_twice(client: TestClient, settings: Settings) -> None:
    first = upload(client, "a.txt", b"same")
    second = upload(client, "renamed.txt", b"same", status=200)
    assert second == {**first, "duplicate": True}
    assert len(client.get("/workspaces/ws1/files").json()["files"]) == 1
    assert len(raw_files(settings)) == 1
    assert incoming_files(settings) == []


def test_same_file_in_two_workspaces(client: TestClient, settings: Settings) -> None:
    first = upload(client, "a.txt", b"same", workspace="ws1")
    second = upload(client, "a.txt", b"same", workspace="ws2")
    assert first["file_id"] != second["file_id"]
    assert len(raw_files(settings)) == 2


def test_concurrent_uploads_of_the_same_file(client: TestClient, settings: Settings) -> None:
    def send(_: int) -> tuple[int, str]:
        response = client.post("/workspaces/ws1/files", files={"file": ("a.txt", b"same")})
        return response.status_code, response.json()["job_id"]

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(send, range(8)))
    assert sorted(status for status, _ in results) == [200] * 7 + [202]
    assert len({job_id for _, job_id in results}) == 1
    assert len(raw_files(settings)) == 1


def test_failed_file_can_be_renamed_and_retried(client: TestClient, worker: Worker) -> None:
    first = upload(client, "notes.pdf", b"plain text")
    worker.run_once()
    assert get_job(client, first["job_id"])["state"] == "failed"

    second = upload(client, "notes.txt", b"plain text")
    assert second["file_id"] == first["file_id"]
    assert second["job_id"] != first["job_id"]
    worker.run_once()
    files = client.get("/workspaces/ws1/files").json()["files"]
    assert len(files) == 1
    assert files[0]["file_name"] == "notes.txt"
    assert files[0]["detected_type"] == "txt"
    assert files[0]["job"]["state"] == "ready"


def test_database_failure_leaves_no_file_behind(
    settings: Settings, build: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> str:
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(metadata, "insert_job", broken)
    with TestClient(
        create_app(settings, build), raise_server_exceptions=False, base_url="http://127.0.0.1"
    ) as client:
        assert error_code(client, "a.txt", b"x", 500) == "internal_error"
        assert client.get("/workspaces/ws1/files").json() == {"files": []}
    assert raw_files(settings) == incoming_files(settings) == []


def test_other_workspaces_cannot_see_or_delete(client: TestClient, settings: Settings) -> None:
    body = upload(client, "a.txt", b"private", workspace="ws1")
    file_url = f"/workspaces/ws2/files/{body['file_id']}"
    assert client.get(file_url).status_code == 404
    assert client.delete(file_url).status_code == 404
    assert client.get(f"/workspaces/ws2/jobs/{body['job_id']}").status_code == 404
    assert client.get("/workspaces/ws2/files").json() == {"files": []}
    assert raw_files(settings) == [body["file_id"]]
    assert get_job(client, body["job_id"])["state"] == "queued"


def test_delete_removes_file_and_records(client: TestClient, settings: Settings) -> None:
    body = upload(client, "a.txt", b"bye")
    file_url = f"/workspaces/ws1/files/{body['file_id']}"
    assert client.delete(file_url).status_code == 204
    assert client.get(file_url).status_code == 404
    assert client.get(f"/workspaces/ws1/jobs/{body['job_id']}").status_code == 404
    assert client.delete(file_url).status_code == 404
    assert raw_files(settings) == []
    assert upload(client, "a.txt", b"bye")["duplicate"] is False
