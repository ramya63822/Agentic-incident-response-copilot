import pytest

from incident_copilot import grounding

LOGS = [
    "2026-10-27T10:00:01Z ERROR payment-api database connection timeout status=500",
    "2026-10-27T10:00:02Z ERROR payment-api database connection timeout status=500",
    "2026-10-27T10:00:03Z INFO payment-api request completed status=200",
]
RETRIEVED = {
    "runbooks": [
        {"citation_id": "RB-1", "source": "payment_service.md",
         "content": "Check database health and connection pool saturation.",
         "section": "Initial checks", "chunk_index": 0, "relevance_score": 0.7},
    ],
    "historical_incidents": [
        {"citation_id": "HI-1", "source": "historical_incidents.json",
         "content": "Database connection pool was exhausted.",
         "incident_id": "INC-SAMPLE-001", "chunk_index": 0},
    ],
}


@pytest.fixture
def catalog():
    return grounding.build_evidence_catalog(LOGS, RETRIEVED)


def test_catalog_assigns_ids_and_attribution(catalog):
    ids = [item["id"] for item in catalog]

    assert ids == ["LOG-1", "LOG-2", "LOG-3", "RB-1", "HI-1"]
    runbook = catalog[3]
    assert runbook["source"] == "payment_service.md"
    assert runbook["section"] == "Initial checks"
    assert catalog[4]["incident_id"] == "INC-SAMPLE-001"


def test_catalog_assigns_ids_when_retriever_did_not():
    catalog = grounding.build_evidence_catalog(
        [], {"runbooks": [{"source": "a.md", "content": "x"}],
             "historical_incidents": [{"id": "INC-1"}]}
    )

    assert [item["id"] for item in catalog] == ["RB-1", "HI-1"]
    assert catalog[1]["source"] == "INC-1"


def test_catalog_is_deterministic(catalog):
    assert grounding.build_evidence_catalog(LOGS, RETRIEVED) == catalog


# ----------------------------------------------------------------- facts


def test_fact_with_valid_log_citation_is_grounded(catalog):
    facts, unsupported = grounding.ground_observed_facts(
        [{"statement": "Two database timeouts occurred.",
          "evidence_ids": ["LOG-1", "LOG-2"]}],
        catalog,
    )

    assert unsupported == []
    assert facts[0]["evidence_ids"] == ["LOG-1", "LOG-2"]
    assert facts[0]["grounding"] == "current_logs"
    assert facts[0]["grounding_method"] == "citation"


def test_citation_inside_statement_text_is_recognised(catalog):
    facts, _ = grounding.ground_observed_facts(
        ["HTTP 200 seen once [LOG-3]"], catalog
    )

    assert facts[0]["evidence_ids"] == ["LOG-3"]


def test_uncited_fact_falls_back_to_lexical_match(catalog):
    facts, unsupported = grounding.ground_observed_facts(
        ["Database connection timeout errors were logged."], catalog
    )

    assert unsupported == []
    assert facts[0]["grounding_method"] == "lexical_match"
    assert set(facts[0]["evidence_ids"]) == {"LOG-1", "LOG-2"}


def test_unsupported_fact_is_excluded(catalog):
    facts, unsupported = grounding.ground_observed_facts(
        ["A deployment happened at 09:55."], catalog
    )

    assert facts == []
    assert unsupported[0]["statement"] == "A deployment happened at 09:55."
    assert unsupported[0]["kind"] == "observed_fact"


def test_fact_with_invented_ids_is_excluded(catalog):
    facts, unsupported = grounding.ground_observed_facts(
        [{"statement": "Memory spiked.", "evidence_ids": ["LOG-99"]}], catalog
    )

    assert facts == []
    assert unsupported[0]["invalid_evidence_ids"] == ["LOG-99"]
    assert "do not exist" in unsupported[0]["reason"]


def test_fact_citing_only_context_is_labelled(catalog):
    facts, _ = grounding.ground_observed_facts(
        [{"statement": "Runbook advises pool checks.", "evidence_ids": ["RB-1"]}],
        catalog,
    )

    assert facts[0]["grounding"] == "retrieved_context"


def test_empty_statements_are_ignored(catalog):
    assert grounding.ground_observed_facts(["  ", {"statement": ""}], catalog) == ([], [])


# ------------------------------------------------------------ hypotheses


def test_log_supported_hypothesis_keeps_confidence(catalog):
    [hypothesis] = grounding.ground_hypotheses(
        [{"hypothesis": "Pool exhaustion", "confidence": "high",
          "evidence_ids": ["LOG-1", "HI-1"],
          "supporting_evidence": [], "missing_evidence": ["pool metrics"]}],
        catalog,
    )

    assert hypothesis["grounding"] == "log_supported"
    assert hypothesis["confidence"] == "High"
    assert hypothesis["model_confidence"] == "high"
    assert hypothesis["origin"] == "ai_generated"


def test_context_only_hypothesis_is_capped_at_low(catalog):
    [hypothesis] = grounding.ground_hypotheses(
        [{"hypothesis": "Same as last time", "confidence": "High",
          "evidence_ids": ["HI-1"]}],
        catalog,
    )

    assert hypothesis["grounding"] == "context_only"
    assert hypothesis["confidence"] == "Low"


def test_unsupported_hypothesis_is_capped_and_invalid_ids_recorded(catalog):
    [hypothesis] = grounding.ground_hypotheses(
        [{"hypothesis": "Bad deploy", "confidence": "Medium",
          "evidence_ids": ["LOG-42"]}],
        catalog,
    )

    assert hypothesis["grounding"] == "unsupported"
    assert hypothesis["confidence"] == "Low"
    assert hypothesis["invalid_evidence_ids"] == ["LOG-42"]


def test_hypothesis_grounded_by_quoted_supporting_evidence(catalog):
    [hypothesis] = grounding.ground_hypotheses(
        [{"hypothesis": "DB issue", "confidence": "Medium",
          "supporting_evidence": ["database connection timeout status=500"]}],
        catalog,
    )

    assert hypothesis["grounding"] == "log_supported"
    assert hypothesis["grounding_method"] == "lexical_match"


def test_string_hypothesis_is_normalised(catalog):
    [hypothesis] = grounding.ground_hypotheses(["Something broke"], catalog)

    assert hypothesis["confidence"] == "Not assessed"
    assert hypothesis["supporting_evidence"] == []
    assert hypothesis["grounding"] == "unsupported"


@pytest.mark.parametrize(
    "value,expected",
    [("HIGH", "High"), ("medium-high", "Medium"), ("low", "Low"),
     ("80%", "Not assessed"), (None, "Not assessed"), (0.9, "Not assessed")],
)
def test_confidence_normalisation(value, expected):
    assert grounding.normalize_confidence(value) == expected


@pytest.mark.parametrize(
    "cause,message",
    [({"confidence": "High"}, "hypothesis string"),
     (42, "string or JSON object"),
     ({"hypothesis": "x", "supporting_evidence": 3}, "must be a list or string")],
)
def test_invalid_hypothesis_structure_raises(catalog, cause, message):
    with pytest.raises(RuntimeError, match=message):
        grounding.ground_hypotheses([cause], catalog)


# ------------------------------------------------- rule-based / root cause


def test_rule_based_causes_cite_log_lines(catalog):
    technical = {
        "category": "database_failure",
        "confidence": "high",
        "categories": [
            {"category": "database_failure", "description": "DB",
             "match_count": 2, "evidence": LOGS[:2]},
            {"category": "application_server_failure", "description": "App",
             "match_count": 2, "evidence": LOGS[:2]},
            {"category": "timeout", "description": "x", "match_count": 1,
             "evidence": []},
        ],
    }

    causes = grounding.rule_based_causes(technical, catalog)

    assert [c["category"] for c in causes] == [
        "database_failure", "application_server_failure",
    ]
    assert causes[0]["evidence_ids"] == ["LOG-1", "LOG-2"]
    assert causes[0]["origin"] == "rule_based"
    assert causes[1]["confidence"] == "runner-up"


def test_no_rule_based_causes_for_unknown(catalog):
    assert grounding.rule_based_causes({"category": "unknown"}, catalog) == []
    assert grounding.rule_based_causes(None, catalog) == []


def _hypothesis(grounding_label, confidence="High"):
    return {"hypothesis": "h", "grounding": grounding_label, "confidence": confidence}


def test_root_cause_confirmed_only_with_log_supported_high_confidence():
    result = grounding.verify_root_cause(
        True, [_hypothesis("log_supported")], historical_retrieved=False
    )

    assert result["confirmed"] is True
    assert result["supported_by"] == ["h"]


@pytest.mark.parametrize(
    "hypotheses,historical",
    [
        ([_hypothesis("log_supported")], True),          # historical retrieved
        ([_hypothesis("context_only")], False),          # only context
        ([_hypothesis("unsupported")], False),           # unsupported claim
        ([_hypothesis("log_supported", "Medium")], False),
        ([], False),
    ],
)
def test_root_cause_confirmation_is_withheld(hypotheses, historical):
    result = grounding.verify_root_cause(True, hypotheses, historical)

    assert result["confirmed"] is False
    assert result["model_claimed"] is True
    assert all(r.startswith("Root cause confirmation was withheld")
               for r in result["reasons"])


def test_model_not_claiming_is_never_confirmed():
    result = grounding.verify_root_cause(False, [_hypothesis("log_supported")], False)

    assert result["confirmed"] is False
    assert result["model_claimed"] is False


def test_missing_evidence_combines_rules_and_ai(catalog):
    missing = grounding.detect_missing_evidence(
        {"category": "database_failure"},
        catalog,
        [{"missing_evidence": ["Pool metrics for 10:00", "pool metrics for 10:00"]}],
    )
    items = [m["item"] for m in missing]

    assert any("connection-pool" in item for item in items)
    assert any("not integrated in this prototype" in item for item in items)
    assert items.count("Pool metrics for 10:00") == 1  # case-insensitive dedupe
    assert {m["origin"] for m in missing} == {"rule_based", "ai_generated"}


def test_missing_evidence_flags_absent_logs_and_runbooks():
    missing = grounding.detect_missing_evidence(None, [], [])
    items = [m["item"] for m in missing]

    assert "Current incident log evidence" in items
    assert any("runbook" in item.lower() for item in items)
    assert any("confirmed failure category" in item for item in items)
