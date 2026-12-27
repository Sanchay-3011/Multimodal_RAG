import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.worker
from app.config import Settings
from app.ingestion.images import IMAGE_TYPES
from app.ingestion.media import MEDIA_TYPES
from app.ingestion.parse import SEARCHABLE_TYPES
from app.ingestion.tables import TABLE_TYPES
from app.storage import metadata
from app.storage.db import connect, transaction
from app.storage.metadata import ClaimedJob
from app.worker import Worker
from tests.conftest import get_job, make_worker, raw_files, upload
from tests.fakes import FakeVectors
from tests.samples import PNG, VALID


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
        assert metadata.mark_ready(conn, stale, "pdf", 1, 1) is False
        assert metadata.mark_ready(conn, current, "txt", 1, 1) is True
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
    client: TestClient,
    settings: Settings,
    vectors: FakeVectors,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = make_worker(settings.model_copy(update={"worker_lease_seconds": 0.6}), vectors)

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


def test_startup_removes_only_old_orphans(
    client: TestClient, settings: Settings, vectors: FakeVectors
) -> None:
    known = upload(client, "a.txt", b"hello")["file_id"]
    raw, incoming = settings.data_dir / "raw", settings.data_dir / "incoming"
    for path in (raw / "old", raw / "new", incoming / "old.part", incoming / "new.part"):
        path.write_bytes(b"x")
    two_hours_ago = time.time() - 7200
    for path in (raw / "old", incoming / "old.part", raw / known):
        os.utime(path, (two_hours_ago, two_hours_ago))
    make_worker(settings, vectors).prepare()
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


def test_indexing_stores_chunks_and_counts(
    client: TestClient, worker: Worker, vectors: FakeVectors
) -> None:
    body = upload(client, "a.txt", b"one\ntwo")
    worker.run_once()
    file = client.get(f"/workspaces/ws1/files/{body['file_id']}").json()
    assert (file["page_count"], file["chunk_count"]) == (1, 2)
    assert [p.text for p in vectors.files["ws1", body["file_id"]]] == ["one", "two"]


def test_every_accepted_type_can_be_read() -> None:
    readable = SEARCHABLE_TYPES | TABLE_TYPES | IMAGE_TYPES | MEDIA_TYPES
    assert {kind for _, _, kind in VALID} == readable


def test_failure_removes_partial_chunks(
    client: TestClient, worker: Worker, vectors: FakeVectors, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = vectors.replace_file

    def store_then_break(*args: Any) -> None:
        store(*args)
        raise ValueError("boom")

    monkeypatch.setattr(vectors, "replace_file", store_then_break)
    body = upload(client, "a.txt", b"hello")
    worker.run_once()
    assert get_job(client, body["job_id"])["state"] == "failed"
    assert vectors.files == {}


def test_index_outage_fails_the_job_with_a_reason(
    client: TestClient, worker: Worker, vectors: FakeVectors
) -> None:
    body = upload(client, "a.txt", b"hello")
    vectors.available = False
    worker.run_once()
    assert get_job(client, body["job_id"])["error"]["code"] == "index_unavailable"
    assert client.get("/health").json() == {"status": "degraded", "qdrant": "unreachable"}


def test_delete_removes_chunks_or_nothing(
    client: TestClient, worker: Worker, vectors: FakeVectors, settings: Settings
) -> None:
    url = f"/workspaces/ws1/files/{upload(client, 'a.txt', b'hello')['file_id']}"
    worker.run_once()
    vectors.available = False
    response = client.delete(url)
    assert (response.status_code, response.json()["error"]["code"]) == (503, "index_unavailable")
    assert len(raw_files(settings)) == 1
    vectors.available = True
    assert client.delete(url.replace("ws1", "ws2")).status_code == 404
    assert len(vectors.files) == 1
    assert client.delete(url).status_code == 204
    assert vectors.files == {}


def test_delete_during_indexing_leaves_no_chunks(
    client: TestClient, worker: Worker, vectors: FakeVectors, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = upload(client, "a.txt", b"hello")
    store = vectors.replace_file

    def delete_then_store(*args: Any) -> None:
        assert client.delete(f"/workspaces/ws1/files/{body['file_id']}").status_code == 204
        store(*args)

    monkeypatch.setattr(vectors, "replace_file", delete_then_store)
    worker.run_once()
    assert vectors.files == {}


def test_delete_catches_chunks_written_at_the_last_moment(
    client: TestClient, worker: Worker, vectors: FakeVectors, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = upload(client, "a.txt", b"hello")
    remove = vectors.delete_file

    def remove_then_index(workspace_id: str, file_id: str) -> None:
        remove(workspace_id, file_id)
        monkeypatch.setattr(vectors, "delete_file", remove)
        assert worker.run_once() is True  # finishes before the database row is gone
        assert len(vectors.files) == 1

    monkeypatch.setattr(vectors, "delete_file", remove_then_index)
    assert client.delete(f"/workspaces/ws1/files/{body['file_id']}").status_code == 204
    assert vectors.files == {}


def test_version_1_database_is_upgraded_and_reindexed(
    client: TestClient, worker: Worker, settings: Settings
) -> None:
    body = upload(client, "a.txt", b"hello")
    worker.run_once()
    with connect(settings.db_path) as conn:  # back to how Phase 1 left it
        conn.execute("ALTER TABLE jobs DROP COLUMN stage")
        conn.execute("DROP TABLE turns")
        conn.execute("DROP TABLE chats")
        conn.execute("DROP TABLE captions")
        conn.execute("ALTER TABLE files DROP COLUMN images_prefix")
        conn.execute("ALTER TABLE files DROP COLUMN notes")
        conn.execute("ALTER TABLE files DROP COLUMN tables_file")
        conn.execute("ALTER TABLE files DROP COLUMN tables")
        conn.execute("ALTER TABLE files DROP COLUMN page_count")
        conn.execute("ALTER TABLE files DROP COLUMN chunk_count")
        conn.execute("PRAGMA user_version = 1")
    worker.prepare()
    assert get_job(client, body["job_id"])["state"] == "queued"
    assert worker.run_once() is True
    assert get_job(client, body["job_id"])["state"] == "ready"
