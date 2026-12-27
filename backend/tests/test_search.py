from pathlib import Path

from app.ingestion.document import Chunk, Modality
from app.retrieval.search import Searcher
from tests.fakes import FakeEmbedder, FakeReranker, FakeVectors


def test_only_recordings_bring_their_neighbours(tmp_path: Path) -> None:
    vectors = FakeVectors()
    kinds: list[tuple[str, Modality]] = [("video", "video"), ("text", "text")]
    for file_id, modality in kinds:
        chunks = [Chunk(n, f"part {n}", [], None, None, modality) for n in range(5)]
        vectors.replace_file("ws1", file_id, file_id, chunks, [[0.0]] * 5)
    searcher = Searcher(tmp_path / "db", FakeEmbedder(), FakeReranker(), vectors, 30)
    video, text = vectors.files["ws1", "video"], vectors.files["ws1", "text"]
    assert searcher.neighbours("ws1", [video[1], video[2], text[1]]) == [video[0], video[3]]
    assert searcher.neighbours("ws1", [video[0]]) == [video[1]]
    assert searcher.neighbours("ws2", [video[1]]) == []
