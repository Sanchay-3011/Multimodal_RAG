"""Video and audio. These run the real ffmpeg on small generated files."""

import shutil
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from app.config import Settings
from app.ingestion.detect import ValidationFailed
from app.ingestion.keyframes import candidate_times, spread
from app.ingestion.media import Line, MediaTools, parse_srt
from app.ingestion.segments import clock, cut_segments, lines_in
from app.llm.transcribe import is_invented
from tests.conftest import get_job, make_worker, upload
from tests.fakes import FakeCaptioner, FakeLlm, FakeRecordings, FakeVectors
from tests.test_chat import ask

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is missing")
SLIDES = ["Oil level", "Call extension 4471", "Shaft seal"]


def ffmpeg(*arguments: str | Path) -> None:
    command = ["ffmpeg", "-v", "error", "-y", *map(str, arguments)]
    subprocess.run(command, check=True, timeout=60)  # noqa: S603


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A 90 second video of slides with a tone. The first slide comes back at the end."""
    path = tmp_path_factory.mktemp("media")
    font = ImageFont.load_default(60)
    for number, text in enumerate(SLIDES):
        image = Image.new("RGB", (640, 360), "white")
        ImageDraw.Draw(image).text((40, 60), text, fill="black", font=font)
        image.save(path / f"{number}.png")
    inputs: list[str | Path] = []
    for number, seconds in ((0, 25), (1, 20), (2, 25), (0, 20)):
        inputs += ["-loop", "1", "-t", str(seconds), "-i", path / f"{number}.png"]
    tone = ["-f", "lavfi", "-t", "90", "-i", "sine=frequency=300"]
    join = "[0:v][1:v][2:v][3:v]concat=n=4:v=1,fps=10,format=yuv420p[v]"
    video = ["-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast"]
    ffmpeg(*inputs, *tone, "-filter_complex", join, *video, "-map", "4:a", path / "talk.mp4")
    ffmpeg("-i", path / "talk.mp4", "-an", "-c", "copy", path / "silent.mp4")
    ffmpeg("-i", path / "talk.mp4", "-vn", "-t", "20", "-ar", "16000", path / "tone.wav")
    (path / "words.srt").write_text(
        "1\n00:00:02,000 --> 00:00:05,000\n<i>Guten Tag</i>\n\n"
        "2\n00:00:06,500 --> 00:00:09,000\nDer Druck\nist hoch.\n",
        encoding="utf-8",
    )
    ffmpeg("-i", path / "talk.mp4", "-i", path / "words.srt", "-c", "copy", path / "subs.mkv")
    return path


@needs_ffmpeg
def test_video_is_cut_into_segments_with_speech_and_pictures(
    client: TestClient, settings: Settings, vectors: FakeVectors, folder: Path, llm: FakeLlm
) -> None:
    captioner, recordings = FakeCaptioner(), FakeRecordings()
    worker = make_worker(settings, vectors, captioner, recordings)
    worker.prepare()
    content = (folder / "talk.mp4").read_bytes()
    body = upload(client, "talk.mp4", content)
    file_id = body["file_id"]
    worker.run_once()
    job = get_job(client, body["job_id"])
    assert (job["state"], job["stage"]) == ("ready", None)
    first, second = vectors.files["ws1", file_id]
    assert (first.start_ms, second.end_ms) == (0, 90_000)
    assert first.end_ms == second.start_ms == 58_000  # the end of a sentence
    assert captioner.asked == 3  # the slide that came back is not described twice
    assert "Line 0. Line 10." in first.text
    assert "4471" in first.text and "On screen at 0:35: a red pump" in first.text
    assert "4471" not in second.text
    assert len(first.keyframes) == 3 and first.modality == "video"
    assert second.keyframes[-1] == first.keyframes[0]
    assert not (settings.data_dir / "work" / file_id).exists()

    llm.replies = [["It is 4471 [1]."]]
    events = ask(client, "extension 4471")
    [citation] = [data for name, data in events if name == "citation"]
    assert (citation["start_ms"], citation["end_ms"]) == (0, 58_000)
    message = llm.calls[0][1][1]
    assert len(message.images) == 2 and '"attached_images": [1, 2]' in message.content
    assert '"time": "0:00 to 0:58"' in message.content

    url = f"/workspaces/ws1/files/{file_id}"
    part = client.get(f"{url}/content", headers={"Range": "bytes=100-199"})
    assert (part.status_code, part.content) == (206, content[100:200])
    assert part.headers["content-type"] == "video/mp4"
    assert client.get(f"{url}/images/{citation['images'][0]}").status_code == 200


@needs_ffmpeg
def test_retry_goes_on_from_the_finished_steps(
    client: TestClient, settings: Settings, vectors: FakeVectors, folder: Path
) -> None:
    captioner, recordings = FakeCaptioner(), FakeRecordings()
    worker = make_worker(settings, vectors, captioner, recordings)
    worker.prepare()
    content = (folder / "talk.mp4").read_bytes()
    vectors.available = False
    body = upload(client, "talk.mp4", content)
    worker.run_once()
    assert get_job(client, body["job_id"])["error"]["code"] == "index_unavailable"
    vectors.available = True
    upload(client, "talk.mp4", content)
    worker.run_once()
    assert (recordings.heard.calls, captioner.asked) == (1, 3)
    assert len(vectors.files["ws1", body["file_id"]]) == 2


@needs_ffmpeg
def test_silent_video_without_captions_is_found_by_its_text(
    client: TestClient, settings: Settings, vectors: FakeVectors, folder: Path
) -> None:
    captioner = FakeCaptioner()
    captioner.captions = []
    worker = make_worker(settings, vectors, captioner, FakeRecordings(max_keyframes=2))
    worker.prepare()
    file_id = upload(client, "silent.mp4", (folder / "silent.mp4").read_bytes())["file_id"]
    worker.run_once()
    file = client.get(f"/workspaces/ws1/files/{file_id}").json()
    assert file["job"]["state"] == "ready"
    notes = " ".join(file["notes"])
    assert "2 of 2 pictures from the video have no description" in notes
    assert "1 scenes were not described" in notes and "No speech was found" in notes
    assert "Text on screen" in vectors.files["ws1", file_id][0].text


@needs_ffmpeg
def test_audio_and_subtitles(
    client: TestClient, settings: Settings, vectors: FakeVectors, folder: Path
) -> None:
    recordings = FakeRecordings()
    worker = make_worker(settings, vectors, recordings=recordings)
    worker.prepare()
    audio = upload(client, "tone.wav", (folder / "tone.wav").read_bytes())["file_id"]
    worker.run_once()
    [heard] = vectors.files["ws1", audio]
    assert (heard.modality, heard.text) == ("audio", "Spoken: Line 0. Line 10.")
    video = upload(client, "subs.mkv", (folder / "subs.mkv").read_bytes())["file_id"]
    worker.run_once()
    assert "Spoken: Guten Tag Der Druck ist hoch." in vectors.files["ws1", video][0].text
    assert recordings.heard.calls == 1  # the subtitles were used instead


@needs_ffmpeg
def test_bad_recordings_fail_with_a_reason(
    client: TestClient, settings: Settings, vectors: FakeVectors, folder: Path
) -> None:
    worker = make_worker(settings, vectors, recordings=FakeRecordings(max_minutes=1))
    worker.prepare()
    content = (folder / "talk.mp4").read_bytes()
    for name, data, code in (
        ("long.mp4", content, "media_too_long"),
        ("cut.mp4", content[:5000], "corrupt_file"),
    ):
        body = upload(client, name, data)
        worker.run_once()
        assert get_job(client, body["job_id"])["error"]["code"] == code
    assert list((settings.data_dir / "images").iterdir()) == []


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["mp4", "mkv", "mp3", "wav", "flac", "ogg"])
def test_a_playlist_cannot_read_other_files(folder: Path, tmp_path: Path, kind: str) -> None:
    """Without a forced format, ffmpeg would follow these to files on this computer."""
    secret = folder / "talk.mp4"
    tools = MediaTools("ffmpeg", "ffprobe", 30, 5)
    playlists = [
        f"#EXTM3U\n#EXT-X-TARGETDURATION:90\n#EXTINF:90,\n{secret.as_uri()}\n#EXT-X-ENDLIST\n",
        f"ffconcat version 1.0\nfile '{secret.as_posix()}'\n",
    ]
    for text in playlists:
        path = tmp_path / "upload"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ValidationFailed):
            tools.extract_audio(path, kind, tmp_path / "out.wav")
        assert not (tmp_path / "out.wav").exists() or not (tmp_path / "out.wav").stat().st_size


def test_impossible_lines_are_dropped() -> None:
    assert is_invented(15, 1.0, -0.79)  # as measured on "Thank you very much for watching..."
    assert not is_invented(15, 1.0, -0.1)
    assert not is_invented(8, 2.5, -0.9)


def test_missing_ffmpeg_is_explained(tmp_path: Path) -> None:
    with pytest.raises(ValidationFailed) as caught:
        MediaTools("no-such-ffmpeg", "no-such-ffprobe", 5, 5).probe(tmp_path / "x", "mp4")
    assert caught.value.code == "ffmpeg_missing"


def line(start: int, end: int, text: str = "Words.") -> Line:
    return Line(start_ms=start * 1000, end_ms=end * 1000, text=text)


def test_segments_prefer_scenes_then_sentences_then_pauses() -> None:
    lines = [line(0, 35), line(36, 45, "and so"), line(47, 58, "on")]
    seconds = [(a // 1000, b // 1000) for a, b in cut_segments(lines, [46_000, 50_000], 100_000)]
    assert seconds == [(0, 46), (46, 100)]  # 50 s is a new scene too, but mid-speech
    assert cut_segments(lines, [], 100_000)[0] == (0, 35_000)
    assert cut_segments(lines[1:], [], 100_000)[0] == (0, 58_000)
    assert cut_segments([line(0, 99)], [], 100_000)[0] == (0, 60_000)
    assert cut_segments([], [], 65_000) == [(0, 65_000)]
    assert cut_segments([], [], 0) == []


def test_every_line_lands_in_exactly_one_segment() -> None:
    lines = [line(n * 7, n * 7 + 6, "word") for n in range(60)] + [line(400, 430, "long")]
    segments = cut_segments(lines, [], 430_000)
    assert [item for start, end in segments for item in lines_in(lines, start, end)] == lines
    assert all(one[1] == two[0] for one, two in pairwise(segments))


def test_keyframe_times() -> None:
    assert candidate_times([10_000], 80_000) == [5_000, 21_666, 45_000, 68_333]
    assert spread(3, 5) == [0, 1, 2]
    assert spread(10, 3) == [1, 5, 8]
    assert (clock(65_000), clock(3_725_000)) == ("1:05", "1:02:05")


def test_subtitles_are_cleaned() -> None:
    text = "1\r\n01:00:02,500 --> 01:00:04,000\r\n{\\an8}<b>Hi</b>\r\nthere\r\n\r\nbroken\r\n"
    assert parse_srt(text) == [Line(start_ms=3_602_500, end_ms=3_604_000, text="Hi there")]
