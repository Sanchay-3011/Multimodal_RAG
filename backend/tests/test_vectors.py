"""These run against the real Qdrant from docker compose, in a temporary collection."""

import uuid
from collections.abc import Iterator

import pytest
from qdrant_client import QdrantClient

from app.ingestion.document import Chunk
from app.storage.vectors import EmbeddingModelMismatch, IndexUnavailable, VectorStore
from tests.fakes import DIMENSION, FakeEmbedder

URL = "http://127.0.0.1:6333"
embedder = FakeEmbedder()


@pytest.fixture
def collection() -> Iterator[str]:
    client = QdrantClient(url=URL, timeout=5, check_compatibility=False)
    try:
        client.get_collections()
    except Exception:
        pytest.skip("Qdrant is not running")
    name = f"test_{uuid.uuid4().hex}"
    yield name
    client.delete_collection(name)
    client.close()


@pytest.fixture
def store(collection: str) -> VectorStore:
    return VectorStore(URL, collection, "model-a", DIMENSION)


def add(store: VectorStore, workspace: str, texts: list[str], file_id: str | None = None) -> str:
    file_id = file_id or str(uuid.uuid4())
    chunks = [Chunk(i, text, ["Specs"], 2, 3) for i, text in enumerate(texts)]
    vectors = embedder.embed_documents(texts)
    store.replace_file(workspace, file_id, "pump.pdf", chunks, vectors)
    return file_id


def search(store: VectorStore, workspace: str, question: str) -> list[str]:
    found = store.search(workspace, question, embedder.embed_query(question), 10)
    return [passage.text for passage in found]


def test_store_and_search(store: VectorStore) -> None:
    file_id = add(store, "ws1", ["error E42 means low oil", "the hose is blue"])
    [first, _] = store.search("ws1", "E42", embedder.embed_query("E42"), 10)
    assert first.text == "error E42 means low oil"
    assert (first.file_id, first.file_name) == (file_id, "pump.pdf")
    assert (first.page, first.page_end, first.heading_path) == (2, 3, ["Specs"])
    assert first.indexed_text == "pump > Specs\n\nerror E42 means low oil"


def test_keyword_search_finds_what_dense_search_ranks_last(store: VectorStore) -> None:
    add(store, "ws1", [f"filler text {n}" for n in range(20)] + ["valves were replaced"])
    unrelated = embedder.embed_query("filler text 1")
    assert "valves were replaced" in {
        p.text for p in store.search("ws1", "replacing a valve", unrelated, 5)
    }
    assert "valves were replaced" not in {
        p.text for p in store.search("ws1", "replacing a valve", unrelated, 5, "dense")
    }


def test_workspaces_are_isolated(store: VectorStore) -> None:
    shared = add(store, "ws1", ["secret alpha"])
    add(store, "ws2", ["secret beta"])
    assert search(store, "ws1", "secret") == ["secret alpha"]
    assert search(store, "ws2", "secret") == ["secret beta"]
    assert search(store, "ws3", "secret") == []
    store.delete_file("ws2", shared)  # wrong workspace, so nothing may happen
    assert search(store, "ws1", "secret") == ["secret alpha"]


def test_reindexing_replaces_old_chunks(store: VectorStore) -> None:
    file_id = add(store, "ws1", ["one", "two", "three"])
    add(store, "ws1", ["new"], file_id)
    assert search(store, "ws1", "one two three new") == ["new"]
    store.delete_file("ws1", file_id)
    assert search(store, "ws1", "new") == []


def test_another_embedding_model_is_refused(store: VectorStore, collection: str) -> None:
    store.prepare()
    VectorStore(URL, collection, "model-a", DIMENSION).prepare()
    with pytest.raises(EmbeddingModelMismatch, match="model-a"):
        VectorStore(URL, collection, "model-b", DIMENSION).prepare()


def test_unreachable_qdrant() -> None:
    store = VectorStore("http://127.0.0.1:9", "x", "model-a", DIMENSION)
    assert store.is_reachable() is False
    with pytest.raises(IndexUnavailable):
        store.prepare()


def test_tables_and_text_are_searched_apart(store: VectorStore) -> None:
    add(store, "ws1", ["orders are great"])
    card = Chunk(0, "Table orders", [], None, None, "table", 0)
    vectors = embedder.embed_documents([card.text])
    store.replace_file("ws1", str(uuid.uuid4()), "orders.csv", [card], vectors)
    query = embedder.embed_query("orders")
    assert search(store, "ws1", "orders") == ["orders are great"]
    [found] = store.search("ws1", "orders", query, 10, modalities=("table",))
    assert (found.text, found.table_index) == ("Table orders", 0)
    assert store.search("ws2", "orders", query, 10, modalities=("table",)) == []


def test_chunks_are_read_by_position_in_their_own_workspace(store: VectorStore) -> None:
    file_id = add(store, "ws1", ["one", "two", "three"])
    assert [p.text for p in store.get_chunks("ws1", file_id, [2, 0, 9])] == ["one", "three"]
    assert store.get_chunks("ws2", file_id, [0]) == []


def test_search_can_be_limited_to_some_files(store: VectorStore) -> None:
    first = add(store, "ws1", ["valve one"])
    second = add(store, "ws1", ["valve two"])
    other = add(store, "ws2", ["valve three"])
    query = FakeEmbedder().embed_query("valve")

    def found(*files: str) -> set[str]:
        return {p.text for p in store.search("ws1", "valve", query, 10, files=files)}

    assert found(first) == {"valve one"}
    assert found(first, second) == {"valve one", "valve two"}
    assert found(other) == set()  # a file of another workspace stays out of reach
