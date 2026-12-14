import chromadb
import pytest

from incident_copilot import investigation_graph as graph_module
from incident_copilot import vector_store
from incident_copilot.vector_store import search_knowledge


def test_semantic_search_returns_results():
    results = search_knowledge(
        "Payment API database connection failures",
        top_k=2,
    )

    assert isinstance(results, list)

    for result in results:
        assert "content" in result
        assert "source" in result
        assert "distance" in result


def test_damaged_store_does_not_raise_on_open(monkeypatch):
    # A corrupted chroma.sqlite3 raised at import and stopped the whole
    # dashboard from loading.
    def corrupted(path):
        raise RuntimeError("file is not a database")

    monkeypatch.setattr(chromadb, "PersistentClient", corrupted)

    collection, error = vector_store._open_collection()

    assert collection is None
    assert error == "RuntimeError: file is not a database"


def test_unavailable_store_explains_how_to_rebuild(monkeypatch):
    monkeypatch.setattr(vector_store, "collection", None)
    monkeypatch.setattr(vector_store, "collection_error", "InternalError: corrupt")

    with pytest.raises(RuntimeError, match="rebuild_knowledge_base.py"):
        search_knowledge("database timeout")
    with pytest.raises(RuntimeError, match="Knowledge base unavailable"):
        vector_store.index_documents()


def test_investigation_continues_when_store_is_unavailable(monkeypatch):
    monkeypatch.setattr(vector_store, "collection", None)
    monkeypatch.setattr(vector_store, "collection_error", "InternalError: corrupt")
    state = {
        "incident": {"title": "DB timeouts", "service": "payment-api"},
        "current_logs": [
            "2026-12-14T02:00:01Z ERROR payment-api database connection timeout",
        ],
    }
    state.update(graph_module.classify_node(state))

    result = graph_module.retrieve_node(state)

    assert "Knowledge base unavailable" in result["retrieval_error"]
    assert result["retrieved_evidence"]["runbooks"] == []
