"""Evidence-grounded investigation tests with mocked Groq and retrieval."""

import json
from types import SimpleNamespace

import groq
import httpx
import pytest

from incident_copilot import investigation_engine
from incident_copilot import investigation_graph as graph_module

LOGS = [
    "2026-10-27T10:00:01Z ERROR payment-api database connection timeout "
    "status=500 route=/payments",
    "2026-10-27T10:00:02Z ERROR payment-api database connection timeout "
    "status=500 route=/payments",
    "2026-10-27T10:00:03Z ERROR payment-api database connection timeout "
    "status=500 route=/payments",
]
INCIDENT = {
    "title": "Database failure signals detected in payment-api",
    "service": "payment-api",
    "description": "Detected 3 error log entries within 60 seconds.",
    "severity": "High",
    "evidence": LOGS,
}
RUNBOOK = {
    "citation_id": "RB-1", "source": "payment_service.md",
    "content": "Check database health and connection pool saturation.",
    "section": "Initial checks", "chunk_index": 0, "relevance_score": 0.8,
    "type": "runbook", "metadata": {},
}
HISTORICAL = {
    "citation_id": "HI-1", "source": "historical_incidents.json",
    "content": "known_cause: database connection pool was exhausted.",
    "incident_id": "INC-SAMPLE-001", "chunk_index": 0,
    "type": "historical_incident", "metadata": {},
}

GROUNDED_REPORT = {
    "incident_summary": "Repeated database connection timeouts on /payments.",
    "observed_facts": [
        {"statement": "Three database connection timeouts returned HTTP 500.",
         "evidence_ids": ["LOG-1", "LOG-2", "LOG-3"]},
        {"statement": "A deployment happened shortly before.", "evidence_ids": []},
    ],
    "possible_causes": [
        {"hypothesis": "Database connection pool exhaustion",
         "confidence": "High",
         "evidence_ids": ["LOG-1", "RB-1"],
         "supporting_evidence": ["Timeouts on every failing request"],
         "missing_evidence": ["Connection-pool metrics"]},
        {"hypothesis": "Same cause as INC-SAMPLE-001",
         "confidence": "High", "evidence_ids": ["HI-1"]},
        {"hypothesis": "Network partition", "confidence": "Medium",
         "evidence_ids": ["LOG-77"]},
    ],
    "recommended_checks": ["Check pool saturation [RB-1]"],
    "root_cause_confirmed": True,
    "limitations": [],
}


def _response(content, total_tokens=100):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=60, completion_tokens=40,
                              total_tokens=total_tokens),
    )


_REQUEST = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")


def timeout_error():
    return groq.APITimeoutError(request=_REQUEST)


def auth_error():
    return groq.AuthenticationError(
        "invalid key", response=httpx.Response(401, request=_REQUEST), body=None
    )


@pytest.fixture
def llm(monkeypatch):
    """Scriptable Groq mock: queue responses (dict/str) or exceptions."""
    script = SimpleNamespace(outputs=[], calls=[], sleeps=[])

    class Completions:
        def create(self, **kwargs):
            script.calls.append(kwargs)
            item = script.outputs.pop(0) if len(script.outputs) > 1 else script.outputs[0]
            if isinstance(item, Exception):
                raise item
            content = item if isinstance(item, str) else json.dumps(item)
            return _response(content)

    class MockGroq:
        def __init__(self, api_key):
            self.chat = SimpleNamespace(completions=Completions())

    env = {"GROQ_API_KEY": "fake-test-key"}
    monkeypatch.setattr(graph_module, "Groq", MockGroq)
    monkeypatch.setattr(
        graph_module, "os",
        SimpleNamespace(getenv=lambda key, default=None: env.get(key, default)),
    )
    monkeypatch.setattr(graph_module.time, "sleep", script.sleeps.append)
    script.env = env
    return script


@pytest.fixture
def retrieval(monkeypatch):
    """Mock metadata-aware retriever; records the filters it receives."""
    state = SimpleNamespace(calls=[], runbooks=[RUNBOOK], historical=[], error=None)

    def retrieve(query, top_k=3, category=None, service=None):
        state.calls.append({"query": query, "category": category, "service": service})
        if state.error:
            raise state.error
        return {"query": query, "runbooks": list(state.runbooks),
                "historical_incidents": list(state.historical),
                "filters": {"category": category, "service": service},
                "filters_relaxed": [], "filtered_out": 0}

    monkeypatch.setattr(graph_module, "retrieve_evidence", retrieve)
    return state


def run(incident=INCIDENT):
    return investigation_engine.investigate_incident(dict(incident))


# --------------------------------------------------------------- grounding


def test_report_separates_and_grounds_findings(llm, retrieval):
    retrieval.historical = [HISTORICAL]
    llm.outputs = [GROUNDED_REPORT]

    report = run()

    facts = report["observed_facts"]
    assert len(facts) == 1
    assert facts[0]["evidence_ids"] == ["LOG-1", "LOG-2", "LOG-3"]
    assert report["unsupported_claims"][0]["statement"].startswith("A deployment")

    by_name = {h["hypothesis"]: h for h in report["possible_causes"]}
    assert by_name["Database connection pool exhaustion"]["grounding"] == "log_supported"
    assert by_name["Database connection pool exhaustion"]["confidence"] == "High"
    assert by_name["Same cause as INC-SAMPLE-001"]["grounding"] == "context_only"
    assert by_name["Same cause as INC-SAMPLE-001"]["confidence"] == "Low"
    assert by_name["Network partition"]["grounding"] == "unsupported"
    assert all(h["origin"] == "ai_generated" for h in report["possible_causes"])

    assert report["rule_based_causes"][0]["category"] == "database_failure"
    assert report["rule_based_causes"][0]["origin"] == "rule_based"
    assert report["rule_based_causes"][0]["evidence_ids"] == ["LOG-1", "LOG-2", "LOG-3"]


def test_root_cause_confirmed_with_log_supported_evidence(llm, retrieval):
    llm.outputs = [GROUNDED_REPORT]

    report = run()

    assert report["root_cause_confirmed"] is True
    assert report["root_cause_verification"]["supported_by"] == [
        "Database connection pool exhaustion"
    ]


def test_historical_retrieval_blocks_root_cause_confirmation(llm, retrieval):
    retrieval.historical = [HISTORICAL]
    llm.outputs = [GROUNDED_REPORT]

    report = run()

    assert report["root_cause_confirmed"] is False
    assert report["root_cause_verification"]["model_claimed"] is True
    assert any("historical evidence was retrieved" in item
               for item in report["limitations"])


def test_citing_unretrieved_historical_incident_is_unsupported(llm, retrieval):
    llm.outputs = [GROUNDED_REPORT]  # cites HI-1, but nothing was retrieved

    report = run()

    by_name = {h["hypothesis"]: h for h in report["possible_causes"]}
    assert by_name["Same cause as INC-SAMPLE-001"]["grounding"] == "unsupported"
    assert by_name["Same cause as INC-SAMPLE-001"]["invalid_evidence_ids"] == ["HI-1"]


def test_unsupported_claim_cannot_confirm_root_cause(llm, retrieval):
    llm.outputs = [{
        **GROUNDED_REPORT,
        "possible_causes": [{"hypothesis": "Bad deploy", "confidence": "High",
                             "evidence_ids": []}],
    }]

    report = run()

    assert report["root_cause_confirmed"] is False
    assert any("no high-confidence hypothesis cites current-log evidence" in item
               for item in report["limitations"])


def test_missing_evidence_and_system_limitations(llm, retrieval):
    llm.outputs = [GROUNDED_REPORT]

    report = run()

    items = [m["item"] for m in report["missing_evidence"]]
    assert "Connection-pool metrics" in items                     # from the AI
    assert any("connection-pool" in i.lower() for i in items)     # from rules
    system = " ".join(report["system_limitations"])
    assert "LOG-77" in system                                     # invented id
    assert "excluded from observed facts" in system
    assert "capped at Low" in system


def test_source_attribution(llm, retrieval):
    retrieval.historical = [HISTORICAL]
    llm.outputs = [GROUNDED_REPORT]

    report = run()

    sources = report["evidence_sources"]
    assert sources["current_logs"][0] == {"citation_id": "LOG-1", "line": LOGS[0]}
    runbook = sources["runbooks"][0]
    assert runbook["citation_id"] == "RB-1"
    assert runbook["source"] == "payment_service.md"
    assert runbook["section"] == "Initial checks"
    assert sources["historical_incidents"][0]["incident_id"] == "INC-SAMPLE-001"


def test_llm_input_contains_citation_ids_and_filters(llm, retrieval):
    retrieval.historical = [HISTORICAL]
    llm.outputs = [GROUNDED_REPORT]

    run()

    payload = json.loads(
        llm.calls[0]["messages"][1]["content"].split("\n", 1)[1]
    )
    assert payload["current_log_evidence"][0]["id"] == "LOG-1"
    assert payload["runbook_context"][0]["id"] == "RB-1"
    assert payload["historical_incident_context"][0]["id"] == "HI-1"
    assert "LOG-n" in llm.calls[0]["messages"][0]["content"]
    assert retrieval.calls[0]["category"] == "database_failure"
    assert retrieval.calls[0]["service"] == "payment-api"
    assert "request_id" not in retrieval.calls[0]["query"]
    assert llm.calls[0]["timeout"] == graph_module.DEFAULT_LLM_TIMEOUT_SECONDS


def test_legacy_string_facts_are_grounded_lexically(llm, retrieval):
    llm.outputs = [{**GROUNDED_REPORT, "root_cause_confirmed": False,
                    "observed_facts": ["Database connection timeout errors occurred."]}]

    report = run()

    assert report["observed_facts"][0]["grounding_method"] == "lexical_match"


# ----------------------------------------------------------- reliability


def test_empty_retrieval_is_reported(llm, retrieval):
    retrieval.runbooks = []
    llm.outputs = [{**GROUNDED_REPORT, "root_cause_confirmed": False}]

    report = run()

    assert report["evidence_sources"]["runbooks"] == []
    assert any("No relevant runbook or historical incident" in item
               for item in report["system_limitations"])
    assert any("runbook" in m["item"].lower() for m in report["missing_evidence"])


def test_retrieval_failure_does_not_abort_investigation(llm, retrieval):
    retrieval.error = RuntimeError("chroma unavailable")
    llm.outputs = [{**GROUNDED_REPORT, "root_cause_confirmed": False}]

    report = run()

    assert report["retrieval"]["error"] == "RuntimeError: chroma unavailable"
    assert any("Knowledge retrieval failed" in item
               for item in report["system_limitations"])


def test_malformed_json_is_retried(llm, retrieval):
    llm.outputs = ["not json", GROUNDED_REPORT]

    report = run()

    assert report["llm"] == {"status": "completed",
                             "model": graph_module.DEFAULT_GROQ_MODEL,
                             "attempts": 2}
    assert llm.sleeps == []  # malformed output is retried immediately


@pytest.mark.parametrize(
    "bad,message",
    [("not json", "invalid JSON"), ("", "empty response"),
     ("[1, 2]", "must be a JSON object")],
)
def test_persistent_malformed_response_raises(llm, retrieval, bad, message):
    llm.outputs = [bad]

    with pytest.raises(graph_module.LLMResponseError, match=message):
        run()
    assert len(llm.calls) == graph_module.DEFAULT_LLM_MAX_ATTEMPTS


def test_timeout_is_retried_with_backoff(llm, retrieval):
    llm.outputs = [timeout_error(), GROUNDED_REPORT]

    report = run()

    assert report["llm"]["attempts"] == 2
    assert llm.sleeps == [graph_module.DEFAULT_LLM_RETRY_BACKOFF_SECONDS]


def test_persistent_timeout_raises_unavailable(llm, retrieval):
    llm.env["IRC_LLM_MAX_ATTEMPTS"] = "3"
    llm.outputs = [timeout_error()]

    with pytest.raises(graph_module.LLMUnavailableError, match="APITimeoutError"):
        run()
    assert len(llm.calls) == 3
    assert llm.sleeps == [1.0, 2.0]


def json_validation_error():
    """Groq's JSON-mode 400 when the model's output is not valid JSON.

    Body copied from a real response seen during end-to-end testing.
    """
    body = {"error": {
        "message": "Failed to validate JSON. Please adjust your prompt. "
                   "See 'failed_generation' for more details.",
        "type": "invalid_request_error",
        "code": "json_validate_failed",
        "failed_generation": "",
    }}
    return groq.BadRequestError(
        "Error code: 400",
        response=httpx.Response(400, request=_REQUEST, json=body), body=body,
    )


def test_server_side_json_validation_failure_is_retried(llm, retrieval):
    llm.outputs = [json_validation_error(), GROUNDED_REPORT]

    report = run()

    assert report["llm"]["attempts"] == 2
    assert llm.sleeps == []  # malformed output is retried immediately


def test_persistent_server_side_json_failure_is_a_response_error(llm, retrieval):
    llm.outputs = [json_validation_error()]

    with pytest.raises(graph_module.LLMResponseError, match="invalid JSON"):
        run()
    assert len(llm.calls) == graph_module.DEFAULT_LLM_MAX_ATTEMPTS


def test_other_bad_requests_are_not_retried(llm, retrieval):
    body = {"error": {"code": "model_not_found", "message": "no such model"}}
    llm.outputs = [groq.BadRequestError(
        "Error code: 400",
        response=httpx.Response(400, request=_REQUEST, json=body), body=body,
    )]

    with pytest.raises(graph_module.LLMUnavailableError, match="BadRequestError"):
        run()
    assert len(llm.calls) == 1


def _sent_log_lines(call):
    sent = json.loads(call["messages"][1]["content"].split("\n", 1)[1])
    return [entry["line"] for entry in sent["current_log_evidence"]]


def _long_incident(count=50):
    lines = [
        f"2026-10-27T10:{i // 60:02d}:{i % 60:02d}Z ERROR payment-api "
        "database connection timeout status=500 route=/payments"
        for i in range(count)
    ]
    return {**INCIDENT, "evidence": lines}, lines


def test_long_incident_sends_only_the_most_recent_log_lines(llm, retrieval):
    # A 50-line incident exceeded Groq's on_demand token limit (HTTP 413),
    # so long-running incidents could never be investigated.
    incident, lines = _long_incident()
    llm.outputs = [GROUNDED_REPORT]

    report = run(incident)

    assert _sent_log_lines(llm.calls[0]) == lines[-graph_module.DEFAULT_LLM_MAX_LOG_LINES:]
    assert len(report["evidence_sources"]["current_logs"]) == 20
    assert any("Only the 20 most recent of 50 stored log lines" in note
               for note in report["system_limitations"])


def test_log_line_limit_is_configurable(llm, retrieval):
    incident, lines = _long_incident(30)
    llm.env["IRC_LLM_MAX_LOG_LINES"] = "5"
    llm.outputs = [GROUNDED_REPORT]

    run(incident)

    assert _sent_log_lines(llm.calls[0]) == lines[-5:]


def test_short_incident_is_sent_in_full_without_a_limitation_note(llm, retrieval):
    llm.outputs = [GROUNDED_REPORT]

    report = run()

    assert _sent_log_lines(llm.calls[0]) == LOGS
    assert not any("most recent of" in note for note in report["system_limitations"])


def test_request_too_large_is_explained(llm, retrieval):
    # Body shape from the real response; the organization id is omitted.
    body = {"error": {"code": "rate_limit_exceeded", "type": "tokens",
                      "message": "Request too large for model on tokens per minute"}}
    llm.outputs = [groq.APIStatusError(
        "Error code: 413",
        response=httpx.Response(413, request=_REQUEST, json=body), body=body,
    )]

    with pytest.raises(graph_module.LLMUnavailableError, match="too large.*HTTP 413"):
        run()
    assert len(llm.calls) == 1


def test_authentication_error_is_not_retried(llm, retrieval):
    llm.outputs = [auth_error()]

    with pytest.raises(graph_module.LLMUnavailableError, match="rejected the API key"):
        run()
    assert len(llm.calls) == 1


def test_errors_remain_runtime_errors():
    for error in (graph_module.MissingAPIKeyError, graph_module.LLMUnavailableError,
                  graph_module.LLMResponseError):
        assert issubclass(error, graph_module.InvestigationError)
        assert issubclass(error, RuntimeError)


def test_invalid_retry_setting_is_rejected(llm, retrieval):
    llm.env["IRC_LLM_MAX_ATTEMPTS"] = "0"
    llm.outputs = [GROUNDED_REPORT]

    with pytest.raises(ValueError, match="IRC_LLM_MAX_ATTEMPTS"):
        run()


# --------------------------------------------------------------- fallback


def test_missing_key_raises_without_fallback(llm, retrieval):
    del llm.env["GROQ_API_KEY"]

    with pytest.raises(graph_module.MissingAPIKeyError, match="GROQ_API_KEY is missing"):
        run()


def test_fallback_report_when_llm_unavailable(llm, retrieval):
    del llm.env["GROQ_API_KEY"]

    report = investigation_engine.investigate_incident(
        dict(INCIDENT), allow_fallback=True
    )

    assert report["llm"]["status"] == "unavailable"
    assert report["llm"]["error_type"] == "MissingAPIKeyError"
    assert report["possible_causes"] == []
    assert report["root_cause_confirmed"] is False
    assert report["unsupported_claims"] == []
    # Facts are built from log lines, so they are grounded by construction.
    [fact] = report["observed_facts"]
    assert fact["evidence_ids"] == ["LOG-1", "LOG-2", "LOG-3"]
    assert "3 occurrence(s)" in fact["statement"]
    assert report["recommended_checks"] == [
        "Review payment_service.md - Initial checks [RB-1]"
    ]
    assert report["rule_based_causes"][0]["category"] == "database_failure"
    assert report["technical_classification"]["category"] == "database_failure"


def test_fallback_after_timeouts(llm, retrieval):
    llm.outputs = [timeout_error()]

    report = investigation_engine.investigate_incident(
        dict(INCIDENT), allow_fallback=True
    )

    assert report["llm"]["error_type"] == "LLMUnavailableError"


def test_retriever_without_filter_support_still_works(llm, monkeypatch):
    seen = {}

    def legacy_retrieve(query, top_k=3):
        seen["query"] = query
        return {"query": query, "runbooks": [], "historical_incidents": []}

    monkeypatch.setattr(graph_module, "retrieve_evidence", legacy_retrieve)
    llm.outputs = [{**GROUNDED_REPORT, "root_cause_confirmed": False}]

    report = run()

    assert seen["query"]
    assert report["retrieval"]["filters"] == {}
