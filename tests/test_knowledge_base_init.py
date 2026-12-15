"""Automatic knowledge-base initialisation when the vector store is empty."""

import threading

import chromadb
import pytest

from incident_copilot import vector_store
from incident_copilot.document_processor import build_chunks


class FakeEmbeddings:
    """Stands in for SentenceTransformer: fixed-size vectors, counted calls."""

    def __init__(self):
        self.calls = 0

    def encode(self, texts, normalize_embeddings=True):
        import numpy as np

        self.calls += 1
        if isinstance(texts, str):
            return np.ones(4) / 2
        return np.ones((len(texts), 4)) / 2


class FakeCollection:
    def __init__(self, ids=()):
        self.records = {item: None for item in ids}
        self.upserts = 0

    def count(self):
        return len(self.records)

    def get(self):
        return {"ids": list(self.records)}

    def delete(self, ids):
        for item in ids:
            self.records.pop(item, None)

    def upsert(self, ids, documents, metadatas, embeddings):
        self.upserts += 1
        for item in ids:
            self.records[item] = True

    def add(self, **kwargs):  # pragma: no cover - must not be used
        raise AssertionError("index_documents must upsert, not add")

    def query(self, **kwargs):
        return {"documents": [[]], "metadatas": [[]], "distances": [[]]}


@pytest.fixture
def fake_store(monkeypatch):
    collection = FakeCollection()
    embeddings = FakeEmbeddings()
    monkeypatch.setattr(vector_store, "collection", collection)
    monkeypatch.setattr(vector_store, "collection_error", None)
    monkeypatch.setattr(vector_store, "embedding_model", embeddings)
    return collection, embeddings


def test_empty_store_is_indexed_once(fake_store):
    collection, _ = fake_store
    expected = len(build_chunks())

    assert vector_store.ensure_knowledge_base() == expected
    assert collection.count() == expected
    assert vector_store.ensure_knowledge_base() == 0  # already populated
    assert collection.upserts == 1


def test_populated_store_is_not_reindexed(fake_store):
    collection, embeddings = fake_store
    collection.records = {"existing": True}

    assert vector_store.ensure_knowledge_base() == 0
    assert collection.upserts == 0
    assert embeddings.calls == 0
    assert list(collection.records) == ["existing"]


def test_concurrent_initialisation_indexes_once(fake_store):
    collection, _ = fake_store
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(vector_store.ensure_knowledge_base()))
        for _ in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert collection.upserts == 1
    assert sorted(results)[-1] == len(build_chunks())
    assert results.count(0) == 4


def test_search_on_empty_store_initialises_it(fake_store):
    collection, _ = fake_store

    assert vector_store.search_knowledge("database timeout") == []

    assert collection.count() == len(build_chunks())


@pytest.mark.parametrize("value", ["false", "0", "no", "OFF"])
def test_auto_init_can_be_disabled(fake_store, monkeypatch, value):
    collection, _ = fake_store
    monkeypatch.setenv("IRC_AUTO_INIT_KNOWLEDGE_BASE", value)

    assert vector_store.auto_init_enabled() is False
    assert vector_store.search_knowledge("database timeout") == []
    assert collection.count() == 0


def test_auto_init_enabled_by_default():
    assert vector_store.auto_init_enabled() is True


def test_unavailable_store_still_reports_rebuild_hint(monkeypatch):
    monkeypatch.setattr(vector_store, "collection", None)
    monkeypatch.setattr(vector_store, "collection_error", "InternalError: corrupt")

    with pytest.raises(RuntimeError, match="Knowledge base unavailable"):
        vector_store.ensure_knowledge_base()


def test_real_chroma_store_has_no_duplicates_after_repeated_indexing(tmp_path, monkeypatch):
    """Integration: a fresh persistent store, real embeddings."""
    client = chromadb.PersistentClient(path=str(tmp_path / "chroma"))
    collection = client.get_or_create_collection(
        name="kb_init_test", metadata={"hnsw:space": "cosine"}
    )
    monkeypatch.setattr(vector_store, "collection", collection)
    monkeypatch.setattr(vector_store, "collection_error", None)
    expected = len(build_chunks())

    assert vector_store.ensure_knowledge_base() == expected
    assert vector_store.ensure_knowledge_base() == 0
    # A second process racing the first runs a full index_documents too.
    assert vector_store.index_documents() == expected
    assert collection.count() == expected

    results = vector_store.search_knowledge(
        "payment database connection timeout", top_k=3
    )
    assert results, "the auto-initialised store should be searchable"
