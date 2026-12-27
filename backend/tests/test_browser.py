"""What a browser, and other websites open in it, may do."""

import pytest
from fastapi.testclient import TestClient

from app.worker import Worker
from tests.conftest import upload

WEB = "http://localhost:3000"
FILES = "/workspaces/ws1/files"


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://localhost:3000.evil.example"},
        {"Host": "evil.example"},
        {"Host": "evil.example:8000", "Origin": "http://evil.example:8000"},
        {"Host": "[bad"},
    ],
)
def test_other_websites_are_refused(client: TestClient, headers: dict[str, str]) -> None:
    response = client.post(FILES, files={"file": ("a.txt", b"hi")}, headers=headers)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")
    assert client.get(FILES).json() == {"files": []}


def test_the_web_interface_and_plain_clients_are_allowed(client: TestClient) -> None:
    response = client.get(FILES, headers={"Origin": WEB, "Host": "localhost:8000"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == WEB
    preflight = {"Origin": WEB, "Access-Control-Request-Method": "DELETE"}
    assert client.options(f"{FILES}/x", headers=preflight).status_code == 200
    assert client.get(FILES, headers={"Origin": "http://127.0.0.1"}).status_code == 200


def test_original_file_can_be_opened(client: TestClient, worker: Worker) -> None:
    html = b"<!doctype html><script>alert(1)</script>"
    page = upload(client, "page.html", html)["file_id"]
    worker.run_once()
    response = client.get(f"{FILES}/{page}/content")
    assert response.content == html
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/workspaces/ws2/files/{page}/content").status_code == 404

    pdf = upload(client, "manual.pdf", b"%PDF-1.7\n\x00\x01")["file_id"]
    worker.run_once()
    response = client.get(f"{FILES}/{pdf}/content", headers={"Range": "bytes=0-3"})
    assert (response.status_code, response.content) == (206, b"%PDF")
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline")
