import io
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from app.config import Settings
from app.ingestion.detect import ValidationFailed
from app.ingestion.document import Chunk, ParsedDocument, ParsedImage
from app.ingestion.images import MAX_SIDE, open_image, save_image
from app.llm.groq import LlmError
from app.worker import Worker
from tests.conftest import get_job, make_worker, upload
from tests.fakes import FakeCaptioner, FakeLlm, FakeParser, FakeVectors
from tests.samples import PNG
from tests.test_chat import ask, text_of


def picture(text: str = "", size: tuple[int, int] = (600, 200), **save: Any) -> bytes:
    image = Image.new("RGB", size, "white")
    font = ImageFont.load_default(60)
    ImageDraw.Draw(image).text((30, 60), text, fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, "PNG", **save)
    return buffer.getvalue()


def image_files(settings: Settings) -> list[Path]:
    return sorted((settings.data_dir / "images").iterdir())


def test_image_is_captioned_read_and_shown_to_the_model(
    client: TestClient, worker: Worker, vectors: FakeVectors, llm: FakeLlm, settings: Settings
) -> None:
    file_id = upload(client, "label.png", picture("SERIAL 8842"))["file_id"]
    worker.run_once()
    [passage] = vectors.files["ws1", file_id]
    assert passage.text.startswith("a red pump")
    assert "8842" in passage.text
    llm.replies = [["Red [1]."]]
    [citation] = [data for name, data in ask(client, "pump colour?") if name == "citation"]
    message = llm.calls[0][1][1]
    assert message.images == (image_files(settings)[0].read_bytes(),)
    assert '"attached_images": [1]' in message.content
    url = f"/workspaces/ws1/files/{file_id}/images/{citation['images'][0]}"
    response = client.get(url)
    assert (response.status_code, response.headers["content-type"]) == (200, "image/jpeg")
    assert client.get(url.replace("ws1", "ws2")).status_code == 404
    for name in ("x.jpg", "..%2Fapp.sqlite3", f"{citation['images'][0]}.jpg", "0.jpg"):
        assert client.get(f"/workspaces/ws1/files/{file_id}/images/{name}").status_code == 404
    assert client.delete(f"/workspaces/ws1/files/{file_id}").status_code == 204
    assert image_files(settings) == []


def test_too_large_request_falls_back_to_the_description(
    client: TestClient, worker: Worker, llm: FakeLlm
) -> None:
    upload(client, "a.png", picture())
    worker.run_once()
    llm.replies = [LlmError("too_large", "Too long."), ["Red [1]."]]
    assert text_of(ask(client, "colour?")) == "Red [1]."
    assert [len(messages[1].images) for _, messages in llm.calls] == [1, 0]


def test_image_without_a_caption_fails_and_can_be_retried(
    client: TestClient, worker: Worker, captioner: FakeCaptioner, settings: Settings
) -> None:
    captioner.captions = []
    body = upload(client, "a.png", picture())
    worker.run_once()
    error = get_job(client, body["job_id"])["error"]
    assert error["code"] == "rate_limited"
    assert "Then upload it again" in error["message"]
    assert image_files(settings) == []
    captioner.captions = ["a red pump"]
    retried = upload(client, "a.png", picture())
    worker.run_once()
    assert get_job(client, retried["job_id"])["state"] == "ready"


def test_document_keeps_going_without_captions_and_a_retry_reuses_them(
    client: TestClient,
    settings: Settings,
    vectors: FakeVectors,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def parse(_: object, path: Path, *args: Any) -> ParsedDocument:
        images_path: Path = args[-1]
        images = []
        for number in range(3):
            target = images_path.with_name(f"{images_path.name}.{number}.jpg")
            save_image(Image.new("RGB", (200 + number, 200), "red"), target)
            images.append(ParsedImage(target.name, "", heading_path=["Pumps"], page=number + 1))
        images[2] = replace(images[2], caption="Figure 3: flow curve")
        return ParsedDocument([Chunk(0, "text", [], 1, 1)], 3, images=images)

    monkeypatch.setattr(FakeParser, "parse", parse)
    captioner = FakeCaptioner()
    captioner.captions = ["one"]
    worker = make_worker(settings, vectors, captioner)
    worker.prepare()
    file_id = upload(client, "a.txt", b"hello")["file_id"]
    worker.run_once()
    file = client.get(f"/workspaces/ws1/files/{file_id}").json()
    assert file["job"]["state"] == "ready"
    assert "2 of 3 figures have no description" in file["notes"][0]
    stored = vectors.files["ws1", file_id]
    assert [p.text for p in stored] == ["text", "one", "Figure 3: flow curve"]
    assert (stored[1].page, stored[1].heading_path) == (1, ["Pumps"])

    from app.storage.db import connect

    with connect(settings.db_path) as conn:
        conn.execute("UPDATE jobs SET state = 'queued', attempts = 0")
    captioner.captions, captioner.asked = ["two", "three"], 0
    worker.run_once()
    assert captioner.asked == 2  # the first caption was kept
    assert [p.text for p in vectors.files["ws1", file_id]][1:] == [
        "one",
        "two",
        "Figure 3: flow curve\n\nthree",
    ]


def test_damaged_image_fails(client: TestClient, worker: Worker) -> None:
    body = upload(client, "a.png", PNG)
    worker.run_once()
    assert get_job(client, body["job_id"])["error"]["code"] == "corrupt_file"


def test_images_are_normalised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, target = tmp_path / "in", tmp_path / "out" / "x.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # the camera was held sideways
    path.write_bytes(picture(size=(3000, 1000), exif=exif))
    save_image(open_image(path), target)
    with Image.open(target) as saved:
        assert saved.size == (MAX_SIDE // 3, MAX_SIDE)
    Image.new("RGBA", (200, 200), (0, 0, 0, 0)).save(path, "PNG")
    assert open_image(path).getpixel((5, 5)) == (255, 255, 255)
    frames = [Image.new("RGB", (200, 200), colour) for colour in ("red", "blue")]
    frames[0].save(path, "GIF", save_all=True, append_images=frames[1:])
    assert open_image(path).getpixel((5, 5)) == (255, 0, 0)
    monkeypatch.setattr("app.ingestion.images.MAX_PIXELS", 100)
    with pytest.raises(ValidationFailed) as caught:
        open_image(path)
    assert caught.value.code == "image_too_large"
