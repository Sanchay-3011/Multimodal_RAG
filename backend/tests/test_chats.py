import asyncio
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.chat import _Reply, _saved
from app.config import Settings
from app.llm.groq import LlmError
from app.main import create_app
from app.storage import chats
from app.storage.db import connect, transaction
from app.worker import Worker
from tests.conftest import Build, upload
from tests.fakes import FakeLlm

CHAT = str(uuid.uuid4())


def ask(client: TestClient, question: str, workspace: str = "ws1", **more: Any) -> int:
    body = {"question": question, "source": "documents", "chat_id": CHAT} | more
    return client.post(f"/workspaces/{workspace}/chat", json=body).status_code


def turns(client: TestClient, chat: str = CHAT) -> list[dict[str, Any]]:
    response = client.get(f"/workspaces/ws1/chats/{chat}")
    assert response.status_code == 200, response.text
    found: list[dict[str, Any]] = response.json()["turns"]
    return found


@pytest.fixture
def files(client: TestClient, worker: Worker) -> list[str]:
    ids = [
        upload(client, "pump.txt", b"The pump weighs 12 kg.")["file_id"],
        upload(client, "crane.txt", b"The crane weighs 900 kg.")["file_id"],
    ]
    while worker.run_once():
        pass
    return ids


def test_chats_are_saved_and_listed(client: TestClient, files: list[str], llm: FakeLlm) -> None:
    llm.replies = [["12 kg [1]."], LlmError("rate_limited", "Try later.", 5), ["NO_ANSWER"]]
    ask(client, "What does the  pump weigh?", file_ids=[files[0]])
    ask(client, "And the crane?")
    ask(client, "Who built it?", chat_id=str(uuid.uuid4()))
    listed = client.get("/workspaces/ws1/chats").json()["chats"]
    assert [chat["title"] for chat in listed] == ["Who built it?", "What does the pump weigh?"]
    first, second = turns(client)
    assert (first["status"], first["text"], first["file_ids"]) == (
        "answered",
        "12 kg [1].",
        [files[0]],
    )
    assert first["citations"][0]["quote"] == "The pump weighs 12 kg."
    assert (second["status"], second["error"], second["file_ids"]) == ("failed", "Try later.", None)


def test_only_the_chosen_files_are_used(client: TestClient, files: list[str], llm: FakeLlm) -> None:
    llm.replies = [["900 kg [1]."]]
    ask(client, "What weighs the most?", file_ids=[files[1]])
    prompt = llm.calls[0][1][1].content
    assert "crane" in prompt and "pump" not in prompt
    ask(client, "What weighs the most?", file_ids=[str(uuid.uuid4())])
    assert turns(client)[-1]["status"] == "no_evidence" and len(llm.calls) == 1
    assert ask(client, "What?", file_ids=[]) == 422


def test_chosen_files_limit_tables_too(client: TestClient, worker: Worker, llm: FakeLlm) -> None:
    ids = [
        upload(client, name, f"item,price\n{item},1\nb,2\n".encode())["file_id"]
        for name, item in (("old.csv", "anvil"), ("new.csv", "bellows"))
    ]
    while worker.run_once():
        pass
    llm.replies = [LlmError("stop", "Stop here.")]
    ask(client, "What is the total price?", source="auto", file_ids=[ids[1]])
    prompt = "".join(message.content for message in llm.calls[0][1])
    assert "bellows" in prompt and "anvil" not in prompt


def test_other_workspaces_cannot_reach_a_chat(
    client: TestClient, files: list[str], llm: FakeLlm
) -> None:
    llm.replies = [["12 kg [1]."]]
    ask(client, "What does the pump weigh?")
    url = f"/workspaces/ws2/chats/{CHAT}"
    assert client.get("/workspaces/ws2/chats").json() == {"chats": []}
    assert client.get(url).status_code == client.delete(url).status_code == 404
    assert ask(client, "Hello?", workspace="ws2") == 404
    assert len(turns(client)) == 1


def test_delete(client: TestClient, settings: Settings, files: list[str], llm: FakeLlm) -> None:
    llm.replies = [["12 kg [1]."]]
    ask(client, "What does the pump weigh?")
    url = f"/workspaces/ws1/chats/{CHAT}"
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == client.delete(url).status_code == 404
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM turns").fetchone()[0] == 0


def start(settings: Settings) -> str:
    with transaction(settings.db_path) as conn:
        turn_id = chats.start_turn(conn, "ws1", CHAT, "Why?", None)
    assert turn_id
    return turn_id


def test_a_stopped_answer_keeps_what_was_written(client: TestClient, settings: Settings) -> None:
    turn_id = start(settings)
    reply = _Reply()

    async def words() -> Any:
        reply.text = "Because"
        yield "event"
        await asyncio.sleep(60)

    async def read() -> None:
        async for _ in _saved(words(), settings.db_path, turn_id, reply):
            pass

    async def stop_early() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(read(), 0.05)

    asyncio.run(stop_early())
    [turn] = turns(client)
    assert (turn["status"], turn["text"]) == ("stopped", "Because")


def test_answers_cut_off_by_a_restart_are_marked(
    client: TestClient, settings: Settings, build: Build
) -> None:
    start(settings)
    assert turns(client)[0]["status"] == "working"
    with TestClient(create_app(settings, build), base_url="http://127.0.0.1") as restarted:
        assert turns(restarted)[0]["status"] == "stopped"
