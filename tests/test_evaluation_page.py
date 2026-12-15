"""Headless tests for the Streamlit evaluation page."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

PAGE = str(Path(__file__).resolve().parent.parent / "pages" / "1_Evaluation.py")


@pytest.fixture
def results_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("IRC_EVALUATION_RESULTS_DIR", str(tmp_path))
    return tmp_path


def test_page_without_results_shows_instructions(results_dir):
    page = AppTest.from_file(PAGE, default_timeout=120)
    page.run()

    assert not page.exception
    assert any("No evaluation results yet" in i.value for i in page.info)


def test_page_runs_offline_evaluation_and_exports(results_dir):
    page = AppTest.from_file(PAGE, default_timeout=300)
    page.run()

    page.checkbox[0].uncheck()  # skip retrieval: no index needed
    page.button[0].click().run()

    assert not page.exception
    assert any("Evaluation finished" in s.value for s in page.success)
    assert (results_dir / "results.json").exists()
    assert (results_dir / "confusion_matrix.csv").exists()
    # Disclaimers are always visible next to the numbers.
    assert any("synthetic" in w.value for w in page.warning)
    assert any("hand-written fixtures" in e.value for e in page.error)
    # Both notices are outside the tabs, so they show next to every metric.
    in_tabs = [a.value for tab in page.tabs for a in [*tab.warning, *tab.error]]
    assert not any("synthetic" in v or "hand-written" in v for v in in_tabs)
    assert any("Retrieval skipped" in i.value for i in page.info)
    labels = [m.label for m in page.metric]
    assert "Precision" in labels and "Citation validity" in labels


def test_page_renders_retrieval_and_noise_tables(results_dir):
    from incident_copilot import evaluation_runner as runner

    def retriever(query, top_k, category=None, service=None):
        return {"runbooks": [{"source": "payment_service.md", "type": "runbook",
                              "relevance_score": 0.9}],
                "historical_incidents": []}

    results = runner.run_evaluation(include_retrieval=True, llm_mode=runner.LLM_SKIPPED,
                                    retriever=retriever, query_builder=lambda *a: "q")
    runner.export_results(results, results_dir)

    page = AppTest.from_file(PAGE, default_timeout=120)
    page.run()

    assert not page.exception
    text = " ".join(m.value for m in page.markdown)
    assert "Noise" in text


def test_page_loads_previous_results(results_dir):
    first = AppTest.from_file(PAGE, default_timeout=300)
    first.run()
    first.checkbox[0].uncheck()
    first.radio[0].set_value("Skip")
    first.button[0].click().run()

    second = AppTest.from_file(PAGE, default_timeout=120)
    second.run()

    assert not second.exception
    assert any("LLM evaluation skipped" in i.value for i in second.info)
