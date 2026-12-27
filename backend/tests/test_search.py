from dataclasses import replace
from pathlib import Path

from app.ingestion.document import Chunk
from app.retrieval.search import Searcher
from tests.fakes import FakeEmbedder, FakeReranker, FakeVectors


def test_only_recordings_bring_their_neighbours(tmp_path: Path) -> None:
    vectors = FakeVectors()
    for file_id, modality in (("video", "video"), ("text", "text")):
        chunks = [Chunk(n, f"part {n}", [], None, None) for n in range(5)]
        chunks = [replace(chunk, modality=modality) for chunk in chunks]
        vectors.replace_file("ws1", file_id, file_id, chunks, [[0.0]] * 5)
    searcher = Searcher(tmp_path / "db", FakeEmbedder(), FakeReranker(), vectors, 30)
    video, text = vectors.files["ws1", "video"], vectors.files["ws1", "text"]
    assert searcher.neighbours("ws1", [video[1], video[2], text[1]]) == [video[0], video[3]]
    assert searcher.neighbours("ws1", [video[0]]) == [video[1]]
    assert searcher.neighbours("ws2", [video[1]]) == []
