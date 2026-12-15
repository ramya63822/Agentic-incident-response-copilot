"""Evaluation dashboard: run the offline evaluation and inspect its results.

Every number shown here is read from results produced by
``incident_copilot.evaluation_runner``; nothing is entered by hand. Live
LLM evaluation is only available from the command line
(``python run_evaluation.py --llm live``) so it can never be triggered by
accident from the dashboard.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from operator_auth_view import (
    apply_streamlit_secrets,
    render_operator_sign_in,
    require_dashboard_access,
)

apply_streamlit_secrets()  # before incident_copilot imports

from incident_copilot import evaluation_runner as runner  # noqa: E402
from ui_theme import apply_theme, badge, page_header, render_navigation  # noqa: E402

st.set_page_config(page_title="Evaluation", page_icon="📊", layout="wide")
apply_theme()
require_dashboard_access()
render_navigation()
page_header(
    "Evaluation",
    "Measures detection, classification and retrieval (rule-based section) "
    "separately from investigation-report grounding and root-cause quality "
    "(LLM section) on a synthetic, hand-labelled scenario set."
)


def fmt(value) -> str:
    """Format a metric; undefined values are shown explicitly."""
    if value is None:
        return "n/a (undefined)"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def metric_table(metrics: dict, keys: list[str] | None = None) -> list[dict]:
    keys = keys or [k for k, v in metrics.items() if not isinstance(v, (dict, list, str))]
    return [{"metric": key, "value": fmt(metrics.get(key))} for key in keys]


# ------------------------------------------------------------------ controls

# Running the evaluation uses CPU and overwrites the exported results, so it
# is limited to signed-in operators; viewing results stays open.
operator_authorized = render_operator_sign_in()

if not operator_authorized:
    st.info("Sign in as an operator (sidebar) to run the evaluation.")

with st.form("evaluation_controls"):
    include_retrieval = st.checkbox(
        "Evaluate retrieval (uses the local ChromaDB index and embedding model)",
        value=True,
    )
    llm_choice = st.radio(
        "LLM evaluation",
        options=["Offline (mock responses)", "Skip"],
        horizontal=True,
    )
    run_clicked = st.form_submit_button(
        "Run evaluation", type="primary", disabled=not operator_authorized
    )

if run_clicked and operator_authorized:
    with st.spinner("Running evaluation..."):
        try:
            results = runner.run_evaluation(
                include_retrieval=include_retrieval,
                llm_mode=runner.LLM_OFFLINE if llm_choice.startswith("Offline")
                else runner.LLM_SKIPPED,
            )
            runner.export_results(results)
            st.session_state["evaluation_results"] = results
            st.success("Evaluation finished and exported.")
        except Exception as error:  # show the failure; never show stale numbers as new
            st.error(f"Evaluation failed: {type(error).__name__}: {error}")

results = st.session_state.get("evaluation_results") or runner.load_results()

if not results:
    st.info(
        "No evaluation results yet. Click **Run evaluation** or run "
        "`python run_evaluation.py` from the project root."
    )
    st.stop()

# ------------------------------------------------------------------ metadata

meta = results["metadata"]
dataset = meta["dataset"]
coverage = dataset["coverage"]
st.markdown(
    f"**Run:** {meta['generated_at']} · **Dataset:** `{dataset['path']}` "
    f"v{dataset['version']} (sha256 `{dataset['sha256'][:12]}`) · "
    f"**Scenarios:** {coverage['scenarios']} "
    f"({coverage['incident_scenarios']} incident, "
    f"{coverage['no_incident_scenarios']} no-incident, "
    f"{coverage['ambiguous_scenarios']} ambiguous)"
)
for note in meta["notes"]:
    st.warning(note)

# Above the tabs, so no metric can be read without it.
llm = results["llm"]
if llm.get("status") == "completed":
    if llm["mode"] == runner.LLM_OFFLINE:
        st.error(llm["note"])
    else:
        st.warning(llm["note"])

rule_tab, llm_tab, export_tab = st.tabs(["Rule-based", "LLM", "Export"])

# ---------------------------------------------------------------- rule-based

with rule_tab:
    st.markdown(badge("Synthetic scenarios: not production accuracy", "orange"))
    detection = results["rule_based"]["detection"]["metrics"]
    st.subheader("Incident detection")
    cols = st.columns(4)
    for col, key in zip(cols, ("precision", "recall", "f1", "accuracy")):
        col.metric(key.capitalize(), fmt(detection[key]))
    st.caption(
        f"TP {detection['true_positives']} · FP {detection['false_positives']} · "
        f"FN {detection['false_negatives']} · TN {detection['true_negatives']} · "
        f"default detection thresholds, no lookback filter."
    )
    misses = [r for r in results["rule_based"]["detection"]["scenarios"] if not r["correct"]]
    if misses:
        st.dataframe(misses, hide_index=True)

    classification = results["rule_based"]["classification"]
    st.subheader("Technical classification")
    cm = classification["metrics"]
    cols = st.columns(4)
    cols[0].metric("Accuracy (strict)", fmt(cm["accuracy"]))
    cols[1].metric("Accuracy (unambiguous only)", fmt(cm["accuracy_unambiguous_only"]))
    cols[2].metric("Lenient accuracy", fmt(cm["lenient_accuracy"]))
    cols[3].metric("Macro F1", fmt(cm["macro_f1"]))
    st.caption(
        "Strict accuracy compares with the primary label; lenient accepts any "
        "label listed as acceptable for ambiguous scenarios. Ambiguity flag "
        f"precision {fmt(cm['ambiguity_flag_precision'])}, recall "
        f"{fmt(cm['ambiguity_flag_recall'])}."
    )
    st.markdown("**Per category**")
    st.dataframe(
        [
            {"category": c, **{k: fmt(v) for k, v in m.items()}}
            for c, m in classification["per_category"].items()
        ],
        hide_index=True,
    )
    st.markdown("**Confusion matrix** (rows: expected, columns: predicted)")
    st.dataframe(
        [{"expected": row, **classification["confusion_matrix"][row]}
         for row in classification["labels"]],
        hide_index=True,
    )
    wrong = [r for r in classification["scenarios"] if not r["strict_correct"]]
    if wrong:
        st.markdown("**Misclassified scenarios**")
        st.dataframe(
            [{k: r[k] for k in ("id", "expected_category", "predicted_category",
                                "confidence", "lenient_correct")} for r in wrong],
            hide_index=True,
        )

    st.subheader("Retrieval")
    retrieval = results["rule_based"]["retrieval"]
    if retrieval.get("status") != "completed":
        st.info(f"Retrieval {retrieval.get('status')}: {retrieval.get('reason')}")
    else:
        st.caption(retrieval["note"])
        rows = []
        for variant in ("pipeline", "oracle_category"):
            metrics = retrieval["metrics"][variant]
            for k in retrieval["k_values"]:
                rows.append({
                    "variant": variant, "K": k,
                    "Precision@K": fmt(metrics[f"precision@{k}"]),
                    "Recall@K": fmt(metrics[f"recall@{k}"]),
                    "Hit rate@K": fmt(metrics[f"hit_rate@{k}"]),
                    "MRR": fmt(metrics["mrr"]),
                    "scenarios": metrics["scenarios"],
                })
        st.dataframe(rows, hide_index=True)
        noise_rows = [
            {"group": group, "metric": key, "value": fmt(value)}
            for group in ("noise", "unknown_category")
            for key, value in retrieval["metrics"].get(group, {}).items()
        ]
        if noise_rows:
            st.markdown("**Noise** (documents returned when none or few are relevant)")
            st.dataframe(noise_rows, hide_index=True)

# ----------------------------------------------------------------------- LLM

with llm_tab:
    if llm.get("status") != "completed":
        st.info(f"LLM evaluation {llm.get('status')}: {llm.get('reason', '')}")
    else:
        if llm["mode"] == runner.LLM_OFFLINE:
            st.markdown(badge("Mock responses: not a measure of model quality", "red"))
        st.caption(
            f"Mode `{llm['mode']}` · {llm['scenarios_covered']} of "
            f"{llm['incident_scenarios']} incident scenarios evaluated."
        )
        grounding = llm["grounding"]
        cols = st.columns(4)
        cols[0].metric("Citation validity", fmt(grounding["citation_validity_rate"]))
        cols[1].metric("Fact grounding rate", fmt(grounding["fact_grounding_rate"]))
        cols[2].metric("Unsupported claims", grounding["unsupported_claims"])
        cols[3].metric("Unsafe confirmations", grounding["unsafe_confirmations"])
        st.markdown("**Evidence grounding**")
        st.dataframe(metric_table(grounding), hide_index=True)
        st.write(
            "Hypothesis grounding: "
            + ", ".join(f"{k} {v}" for k, v in grounding["hypothesis_grounding"].items())
        )

        root = llm["root_cause"]
        st.markdown("**Root-cause hypothesis quality**")
        st.caption(root["note"])
        st.dataframe(metric_table(root), hide_index=True)

        st.markdown("**Per scenario**")
        st.dataframe(
            [
                {
                    "id": r["id"],
                    "status": r["status"],
                    "error": r.get("error", ""),
                    "root_cause_rank": fmt((r.get("root_cause") or {}).get("match_rank"))
                    if (r.get("root_cause") or {}).get("labelled") else "unlabelled",
                    "confirmed": (r.get("metrics") or {}).get("root_cause_confirmed"),
                    "unsupported_claims": (r.get("metrics") or {}).get("unsupported_claims"),
                }
                for r in llm["scenarios"]
            ],
            hide_index=True,
        )

# -------------------------------------------------------------------- export

with export_tab:
    output = runner.results_dir()
    st.caption(f"Exported files in `{output}`")
    for name in ("results.json", "summary.csv", "classification_per_category.csv",
                 "confusion_matrix.csv", "scenarios.csv"):
        path = Path(output) / name
        if path.exists():
            st.download_button(
                f"Download {name}", data=path.read_bytes(), file_name=name,
                key=f"download_{name}",
            )
        else:
            st.caption(f"{name} not exported yet.")
