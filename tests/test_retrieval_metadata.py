import pytest

from incident_copilot import document_processor as dp
from incident_copilot import evidence_retriever as er

# ------------------------------------------------------ document metadata


def test_front_matter_is_parsed_and_removed():
    text = "---\ncategories: a, b\nServices: payment-api\n---\n# Title\nBody"

    metadata, body = dp.parse_front_matter(text)

    assert metadata == {"categories": "a, b", "services": "payment-api"}
    assert body == "# Title\nBody"


@pytest.mark.parametrize(
    "text",
    ["# No front matter", "---\nno closing delimiter\n# Title", ""],
)
def test_text_without_valid_front_matter_is_unchanged(text):
    assert dp.parse_front_matter(text) == ({}, text)


def test_tags_round_trip():
    assert dp.split_tags(" a, ,b ") == ["a", "b"]
    assert dp.split_tags(["a", " b "]) == ["a", "b"]
    assert dp.split_tags(None) == []
    assert dp.encode_tags(["a", "b"]) == "a,b"


def test_section_for_chunk():
    body = "# Title\nIntro\n\n## Symptoms\n- slow\n\n## Checks\n1. look"

    assert dp.section_for_chunk(body, "- slow") == "Symptoms"
    assert dp.section_for_chunk(body, "## Checks\n1. look") == "Checks"
    assert dp.section_for_chunk(body, "Intro") == "Title"
    assert dp.section_for_chunk(body, "missing") is None


def test_repository_chunks_carry_retrieval_metadata():
    chunks = dp.build_chunks()
    runbooks = [c for c in chunks if c["metadata"]["type"] == "runbook"]
    historical = [c for c in chunks if c["metadata"]["type"] == "historical_incident"]

    assert runbooks and historical
    for chunk in runbooks:
        assert chunk["metadata"]["categories"]
        assert chunk["metadata"]["services"] == "payment-api"
        assert chunk["metadata"]["section"]
        assert not chunk["content"].startswith("---")
    assert {c["metadata"]["incident_id"] for c in historical} >= {
        "INC-SAMPLE-001", "INC-SAMPLE-002",
    }
    # ChromaDB only accepts scalar, non-None metadata values.
    for chunk in chunks:
        for value in chunk["metadata"].values():
            assert isinstance(value, (str, int, float, bool))


# -------------------------------------------------------- query building


def test_query_strips_noise_and_deduplicates():
    logs = [
        "2026-10-27T10:00:01Z ERROR payment-api request failed status=500 "
        "route=/payments request_id=5e214360-c922-464b-83ef-76d1cc546381 "
        "reason=simulated_failure amount=500.00 latency_ms=3",
        "2026-10-27T10:00:02Z ERROR payment-api request failed status=500 "
        "route=/payments request_id=1e5bf6bd-7d54-47db-8a68-152a82158442 "
        "reason=simulated_failure amount=500.00 latency_ms=4",
    ]

    query = er.build_retrieval_query(
        {"title": "Payment failure", "service": "payment-api"}, logs
    )

    assert "request_id" not in query
    assert "5e214360" not in query
    assert "amount" not in query
    assert "simulated_failure" not in query
    assert "2026-10-27" not in query
    assert query.count("request failed HTTP 500 route /payments") == 1


def test_query_includes_category_description_and_symptoms():
    technical = {
        "category": "dependency_timeout",
        "categories": [{"category": "dependency_timeout",
                        "description": "Upstream dependencies timing out"}],
        "symptoms": [{"symptom": "high_latency"}],
    }

    query = er.build_retrieval_query({"title": "t"}, [], technical)

    assert "dependency timeout" in query
    assert "Upstream dependencies timing out" in query
    assert "high latency" in query


def test_query_skips_detector_boilerplate_description():
    query = er.build_retrieval_query(
        {"title": "t", "description": "Detected 3 error log entries within 60 seconds."},
        [],
    )

    assert "Detected" not in query


def test_query_limits_distinct_messages():
    logs = [f"ERROR svc-a problem number {i}" for i in range(10)]

    query = er.build_retrieval_query({}, logs, max_messages=2)

    assert "number 0" in query and "number 1" in query
    assert "number 2" not in query


# ------------------------------------------------ metadata-aware retrieval


def _result(source, type_, distance, categories="", services="", **extra):
    metadata = {"source": source, "type": type_, "chunk_index": 0, **extra}
    if categories:
        metadata["categories"] = categories
    if services:
        metadata["services"] = services
    return {"content": f"{source} content", "source": source, "type": type_,
            "metadata": metadata, "distance": distance}


@pytest.fixture
def fake_search(monkeypatch):
    """Replace vector search with fixed results per source type."""
    calls = []
    data = {
        "runbook": [
            _result("payment_service.md", "runbook", 0.30,
                    "payment_failure,database_failure", "payment-api",
                    section="Initial checks", title="Payment runbook"),
            _result("dependency_timeouts.md", "runbook", 0.25,
                    "dependency_timeout", "payment-api"),
            _result("general.md", "runbook", 0.50),
        ],
        "historical_incident": [
            _result("historical_incidents.json", "historical_incident", 0.20,
                    "dependency_timeout", "payment-api", incident_id="INC-2"),
        ],
    }

    def search(query, top_k=3, max_distance=0.75, source_type=None, **kwargs):
        calls.append({"query": query, "top_k": top_k, "source_type": source_type})
        return list(data[source_type])

    monkeypatch.setattr(er, "search_knowledge", search)
    return calls, data


def test_each_source_type_is_searched_separately(fake_search):
    calls, _ = fake_search

    er.retrieve_evidence("q", top_k=2)

    assert [c["source_type"] for c in calls] == ["runbook", "historical_incident"]
    assert all(c["top_k"] == 2 * er.CANDIDATE_MULTIPLIER for c in calls)


def test_category_filter_removes_mismatched_chunks_and_keeps_general(fake_search):
    result = er.retrieve_evidence("q", category="database_failure", service="payment-api")

    sources = [item["source"] for item in result["runbooks"]]
    assert sources == ["payment_service.md", "general.md"]
    assert result["filtered_out"] == 2  # dependency runbook + historical
    assert result["filters"] == {"category": "database_failure", "service": "payment-api"}


def test_matching_tags_boost_relevance(fake_search):
    result = er.retrieve_evidence("q", category="database_failure", service="payment-api")
    payment = result["runbooks"][0]

    assert payment["similarity"] == 0.7
    assert payment["relevance_score"] == pytest.approx(
        0.7 + er.CATEGORY_BOOST + er.SERVICE_BOOST
    )
    assert payment["category_match"] is True


def test_unrelated_historical_incidents_are_never_relaxed_in(fake_search):
    result = er.retrieve_evidence("q", category="database_failure")

    assert result["historical_incidents"] == []
    assert result["filters_relaxed"] == []


def test_runbook_filter_relaxed_when_nothing_matches(fake_search, monkeypatch):
    calls, data = fake_search
    data["runbook"] = [data["runbook"][1]]  # only the dependency runbook

    result = er.retrieve_evidence("q", category="database_failure")

    assert [i["source"] for i in result["runbooks"]] == ["dependency_timeouts.md"]
    assert result["filters_relaxed"] == ["runbook"]


def test_unknown_category_and_generic_service_disable_filters(fake_search):
    result = er.retrieve_evidence("q", category="unknown", service="multiple services")

    assert result["filters"] == {"category": None, "service": None}
    assert result["filtered_out"] == 0
    assert len(result["runbooks"]) == 3


def test_service_filter(fake_search):
    result = er.retrieve_evidence("q", service="ledger-api")

    # Tagged payment-api chunks are excluded; the untagged one remains.
    assert [i["source"] for i in result["runbooks"]] == ["general.md"]


def test_citation_ids_and_attribution(fake_search):
    result = er.retrieve_evidence("q", top_k=2)

    assert [i["citation_id"] for i in result["runbooks"]] == ["RB-1", "RB-2"]
    assert result["historical_incidents"][0]["citation_id"] == "HI-1"
    best = result["runbooks"][0]
    assert best["source"] == "dependency_timeouts.md"  # highest similarity
    assert {"title", "section", "chunk_index", "incident_id", "categories"} <= best.keys()


def test_empty_search_results(monkeypatch):
    monkeypatch.setattr(er, "search_knowledge", lambda *a, **k: [])

    result = er.retrieve_evidence("q", category="database_failure")

    assert result["runbooks"] == [] and result["historical_incidents"] == []
    assert result["filters_relaxed"] == []


@pytest.mark.parametrize("query,top_k", [("  ", 3), ("q", 0)])
def test_invalid_arguments(query, top_k):
    with pytest.raises(ValueError):
        er.retrieve_evidence(query, top_k=top_k)
