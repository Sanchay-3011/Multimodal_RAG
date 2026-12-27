import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.worker
from app.config import Settings
from app.storage import metadata
from app.storage.db import connect, transaction
from app.storage.metadata import ClaimedJob
from app.worker import Worker
from tests.conftest import get_job, raw_files, upload
from tests.samples import PNG


def claim(settings: Settings, max_attempts: int = 3) -> ClaimedJob | None:
    with transaction(settings.db_path) as conn:
        return metadata.claim_next_job(conn, 30_000, max_attempts)


def expire_leases(settings: Settings) -> None:
    with transaction(settings.db_path) as conn:
        conn.execute("UPDATE jobs SET lease_expires_at = 0 WHERE state = 'processing'")


def test_job_becomes_ready(client: TestClient, worker: Worker) -> None:
    body = upload(client, "a.txt", b"hello")
    assert worker.run_once() is True
    job = get_job(client, body["job_id"])
    assert job["state"] == "ready"
    assert job["error"] is None
    assert job["attempts"] == 1
    assert job["created_at"] <= job["started_at"] <= job["finished_at"]
    file = client.get(f"/workspaces/ws1/files/{body['file_id']}").json()
    assert file["detected_type"] == "txt"
    assert worker.run_once() is False


def test_fake_extension_fails_with_a_readable_reason(client: TestClient, worker: Worker) -> None:
    body = upload(client, "fake.pdf", PNG)
    worker.run_once()
    job = get_job(client, body["job_id"])
    assert job["state"] == "failed"
    assert job["error"] == {
        "code": "type_mismatch",
        "message": "File is named .pdf but its content is PNG.",
    }


def test_missing_raw_file_fails(client: TestClient, worker: Worker, settings: Settings) -> None:
    body = upload(client, "a.txt", b"hello")
    (settings.data_dir / "raw" / body["file_id"]).unlink()
    worker.run_once()
    assert get_job(client, body["job_id"])["error"]["code"] == "file_missing"


def test_unexpected_error_fails_the_job(
    client: TestClient, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> str:
        raise ValueError("secret detail")

    monkeypatch.setattr(app.worker, "validate_file", broken)
    body = upload(client, "a.txt", b"hello")
    worker.run_once()
    error = get_job(client, body["job_id"])["error"]
    assert error["code"] == "internal_error"
    assert "secret detail" not in error["message"]


def test_jobs_run_oldest_first(client: TestClient, settings: Settings) -> None:
    uploaded = [upload(client, "a.txt", text)["job_id"] for text in (b"1", b"2", b"3")]
    claimed = [job.job_id for job in (claim(settings), claim(settings), claim(settings)) if job]
    assert claimed == uploaded
    assert claim(settings) is None


def test_crashed_job_is_picked_up_after_its_lease(
    client: TestClient, worker: Worker, settings: Settings
) -> None:
    body = upload(client, "a.txt", b"hello")
    assert claim(settings) is not None  # this worker then dies
    assert worker.run_once() is False  # lease still valid
    expire_leases(settings)
    assert worker.run_once() is True
    job = get_job(client, body["job_id"])
    assert (job["state"], job["attempts"]) == ("ready", 2)


def test_job_that_keeps_crashing_fails(
    client: TestClient, worker: Worker, settings: Settings
) -> None:
    body = upload(client, "a.txt", b"hello")
    for _ in range(3):
        assert claim(settings) is not None
        expire_leases(settings)
    assert worker.run_once() is False
    job = get_job(client, body["job_id"])
    assert job["state"] == "failed"
    assert "3 times" in job["error"]["message"]


def test_stale_worker_cannot_overwrite_the_new_owner(
    client: TestClient, settings: Settings
) -> None:
    body = upload(client, "a.txt", b"hello")
    stale = claim(settings)
    expire_leases(settings)
    current = claim(settings)
    assert stale and current
    with transaction(settings.db_path) as conn:
        assert metadata.renew_lease(conn, stale, 1000) is False
        assert metadata.mark_failed(conn, stale, "x", "x") is False
        assert metadata.mark_ready(conn, stale, "pdf") is False
        assert metadata.mark_ready(conn, current, "txt") is True
    assert get_job(client, body["job_id"])["state"] == "ready"


def test_two_workers_never_share_a_job(client: TestClient, settings: Settings) -> None:
    expected = {upload(client, "a.txt", str(n).encode())["job_id"] for n in range(20)}
    claimed: list[str] = []
    start = threading.Barrier(2)

    def drain() -> None:
        start.wait()
        while job := claim(settings):
            claimed.append(job.job_id)

    threads = [threading.Thread(target=drain) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(claimed) == 20
    assert set(claimed) == expected


def test_heartbeat_keeps_a_slow_job(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = Worker(settings.model_copy(update={"worker_lease_seconds": 0.6}))

    def slow(*_: object, **__: object) -> str:
        time.sleep(1.5)
        assert claim(settings) is None  # more than two leases later, still ours
        return "txt"

    monkeypatch.setattr(app.worker, "validate_file", slow)
    body = upload(client, "a.txt", b"hello")
    worker.run_once()
    job = get_job(client, body["job_id"])
    assert (job["state"], job["attempts"]) == ("ready", 1)


def test_delete_while_the_worker_has_the_file_open(
    client: TestClient, worker: Worker, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = upload(client, "a.txt", b"hello")

    def delete_during(path: Path, *_: object, **__: object) -> str:
        with path.open("rb"):
            response = client.delete(f"/workspaces/ws1/files/{body['file_id']}")
            assert response.status_code == 204
        return "txt"

    monkeypatch.setattr(app.worker, "validate_file", delete_during)
    worker.run_once()
    assert raw_files(settings) == []
    assert client.get("/workspaces/ws1/files").json() == {"files": []}


def test_startup_removes_only_old_orphans(client: TestClient, settings: Settings) -> None:
    known = upload(client, "a.txt", b"hello")["file_id"]
    raw, incoming = settings.data_dir / "raw", settings.data_dir / "incoming"
    for path in (raw / "old", raw / "new", incoming / "old.part", incoming / "new.part"):
        path.write_bytes(b"x")
    two_hours_ago = time.time() - 7200
    for path in (raw / "old", incoming / "old.part", raw / known):
        os.utime(path, (two_hours_ago, two_hours_ago))
    Worker(settings).prepare()
    assert raw_files(settings) == sorted([known, "new"])
    assert [path.name for path in incoming.iterdir()] == ["new.part"]


def test_run_stops_when_asked(worker: Worker) -> None:
    stop = threading.Event()
    thread = threading.Thread(target=worker.run, args=(stop,))
    thread.start()
    stop.set()
    thread.join(timeout=5)
    assert not thread.is_alive()


def test_newer_schema_is_refused(settings: Settings, worker: Worker) -> None:
    with connect(settings.db_path) as conn:
        conn.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="schema version 99"):
        worker.prepare()
