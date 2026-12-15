# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Prototype incident-response copilot for a **simulated** payment service: a FastAPI service writes logs, a rule-based monitor turns repeated errors into incidents stored in SQLite, and a LangGraph workflow (classify → retrieve → investigate → verify) produces an LLM investigation report shown in Streamlit. Remediation exists but is **simulated and human-gated**: allowlisted actions run only after explicit engineer approval and only against simulated components. Never add automatic (unapproved) remediation, never execute LLM-generated commands, never connect remediation to real infrastructure, and never treat LLM hypotheses as confirmed root causes.

## Commands (Windows PowerShell, project root, `.venv` active)

```powershell
python -m pip install -r requirements.txt
python rebuild_knowledge_base.py               # re-embed data/runbooks + data/incidents into ChromaDB
python run_evaluation.py [--skip-retrieval] [--llm offline|skip|live]  # evaluation -> data/evaluation/results/
python -m uvicorn payment_api:app --reload     # terminal 1: simulated payment API
python traffic_simulator.py                    # terminal 2: normal + failing traffic
python -m streamlit run app.py                 # terminal 3: dashboard (also runs monitoring)

python -m pytest -v                                                    # full suite
python -m pytest tests/test_investigation_graph.py -v                  # one file
python -m pytest tests/test_investigation_graph.py::test_classify_mixed_incident -v  # one test
```

- Use `python -m pytest` / `python -m streamlit`, not the bare commands: there is no conftest/pytest config, so `python -m` is what puts the project root on `sys.path` for `import incident_copilot`.
- `requirements.txt` lists direct dependencies only, pinned to tested versions (tests included). When you add or upgrade an import, update it there; don't replace it with a `pip freeze`.
- `tests/evaluate_retrieval.py`, `tests/inspect_knowledge_base.py`, `tests/run_investigation_engine.py` are manual scripts (not collected by pytest); `run_investigation_engine.py` makes a real Groq call.
- No linter/formatter is configured.

## Configuration

`.env` in the root (loaded via `python-dotenv` in `investigation_graph.py`): `GROQ_API_KEY` (required for live investigations), `GROQ_MODEL` (default `openai/gpt-oss-20b`). `incident_copilot/config.py` (`get_openai_api_key`) is unused leftover code.

## Architecture

Data flows through files under `data/`, with paths derived from each module's `BASE_DIR = Path(__file__).resolve().parent.parent`:

1. **`payment_api.py`** logs to `data/logs/payment_api.log` in the format `<ISO-UTC-timestamp> <LEVEL> payment-api <message>`. `POST /payments` with `simulate_failure=true` logs `reason=simulated_failure`; `POST /demo/failure` logs `reason=demo_failure`. The `reason=simulated_failure` marker is significant downstream.
2. **Monitoring runs inside `app.py`**, not as a separate process: each Streamlit rerun reads the log and calls `monitor.check_for_incident_signals` → `signal_detector.detect_multi_signal_incident` (error burst via the original `incident_detector.detect_incident`, latency breach, error rate; thresholds from `config.get_detection_settings()` / `IRC_*` env vars). The original `check_for_incident` is kept for compatibility. `incident_store.record_incident` merges into the open incident with the same fingerprint (`service|technical_category`) and assigns a `correlation_id`. Because each rerun re-detects the lookback window, a detection whose `last_seen` is not newer than the latest closed incident of that fingerprint returns that closed incident unchanged (no write); `app.py` then shows an info message instead of "Incident detected!". `recover_stale_incidents` only auto-recovers unacknowledged (`Active`) incidents.
   - Two independent classifications: `incident_classifier` = **provenance** (simulated / operational_candidate / mixed, via `reason=simulated_failure`); `technical_classifier` = **failure category** (payment, database, dependency_timeout, auth, rate_limiting, app server, network, resource_exhaustion, unknown) with weighted regex rules, severity, heuristic confidence, and supporting evidence. Latency and HTTP 5xx are `symptoms`, not categories. Keep these two concerns separate.
     - **Rule kinds.** Each `Rule` has a kind: `SPECIFIC` (describes a mechanism), `STATUS` or `GENERIC`. Generic matches are *explained away* on lines with specific or status evidence. Raw scores stay in `categories` (`raw_score`, `explained_away`).
     - **Ambiguity.** Four documented signals (see the module docstring) set `ambiguous`, `ambiguous_with` and `ambiguity_reasons`. Use the `AMBIGUITY_*`, `COMPETING_*` and `OVERLAP_*` constants; don't add per-scenario keywords.
   - Schema changes go through numbered, idempotent migrations in `db.py` (`schema_migrations` table); never edit an applied migration. `db.DB_PATH` (or `IRC_DB_PATH`) selects the database; tests use the `isolated_db` fixture in `tests/conftest.py`.
   - Human actions (`change_status`, `assign_incident`, `add_incident_note`) require an actor and follow `ALLOWED_TRANSITIONS`; every change is written to `incident_events`.
3. **Knowledge base**: `document_processor.build_chunks` chunks `data/runbooks/*.md` and `data/incidents/historical_incidents.json` (800 chars / 120 overlap). Runbooks may start with a `---` front-matter block (`categories:`, `services:`), stripped before chunking; historical incidents use `categories`/`service` fields. Tags are stored as comma-separated strings because ChromaDB metadata must be scalar and non-None. `vector_store` embeds with `all-MiniLM-L6-v2` into the persistent ChromaDB collection `incident_knowledge` at `data/chroma_db/` (cosine). Model and client load at **import time** of `vector_store`; if the store cannot be opened, `collection` is `None` and `collection_error` is kept, so importers (the dashboard) still start and `search_knowledge`/`index_documents` raise a "Knowledge base unavailable" error that `retrieve_node` turns into a limitation. Re-run `rebuild_knowledge_base.py` after editing knowledge files; `test_vector_store.py` and `test_retrieval_evaluation.py` query the real local index (expected chunk IDs are hard-coded there, so changing chunking or documents can break them).
   - `evidence_retriever.retrieve_evidence(query, top_k, category, service)` searches each source type separately (`search_knowledge(..., source_type=)` -> Chroma `where`), drops chunks tagged for another category/service, boosts matches, relaxes filters only for runbooks, and assigns citation ids `RB-n`/`HI-n`. With an explicit `category="unknown"`, it skips historical incidents and marks runbooks `general_guidance` (output `category_unknown`); `category=None` keeps plain search. `build_retrieval_query` strips log noise.
4. **Investigation** (`investigation_engine.investigate_incident` → compiled `investigation_graph` in `investigation_graph.py`):
   - `classify_node`: provenance (`classify_incident`), technical category (`classify_technical`), and failure-injection detection. The category is added to the retrieval query.
   - `retrieve_node`: builds the query and calls `retrieve_evidence` via `_call_retriever`, which only passes filter kwargs the function accepts (keeps `(query, top_k)` test mocks working). Retrieval exceptions become `retrieval_error`, not a crash.
   - `investigate_node`: Groq chat completion in JSON mode; log lines and context are sent with citation ids (`LOG-n`, `RB-n`, `HI-n`). Retries transport errors (with back-off) and malformed JSON (immediately), including Groq's server-side 400 `json_validate_failed`; other non-retryable API errors give an `LLMUnavailableError` with the HTTP status (413 = request too large). `investigation_engine` passes only the most recent `IRC_LLM_MAX_LOG_LINES` (default 20) evidence lines via `limit_log_lines` and sets `omitted_log_lines`, which `_system_limitations` reports; raises `MissingAPIKeyError` / `LLMUnavailableError` / `LLMResponseError` (all `InvestigationError(RuntimeError)`; existing tests match on their messages). Settings are read via `os.getenv` because tests patch `graph_module.os`.
   - `verify_node` (grounding logic lives in `grounding.py`): fills safe defaults, enforces types, normalizes `possible_causes` into `{hypothesis, confidence, supporting_evidence, missing_evidence}` dicts (the Streamlit report view relies on this shape), **forces `root_cause_confirmed=False` whenever historical incidents were retrieved**, or when `grounding.verify_root_cause(..., technical=...)` finds the category unknown, ambiguous or low-confidence, or no log-supported High hypothesis that matches the category's mechanism rules (`technical=None` keeps the legacy checks for direct callers), attaches `incident_classification`, `technical_classification`, `failure_injection_detected`, `evidence_sources`, and adds a limitation when the technical category is unknown/ambiguous/low-confidence.
   Failures raise `RuntimeError` with specific messages that tests assert on.

   - Model-stated limitations go in `limitations`; system-detected ones go in `system_limitations` (existing tests assert exact `limitations` contents). Root-cause downgrade reasons are appended to `limitations`.
   - `investigation_engine.investigate_incident(incident, allow_fallback=True)` (used by the dashboard) returns `build_fallback_report` output when an `InvestigationError` occurs; default `False` keeps raising.

When changing the report schema, keep `SYSTEM_INSTRUCTIONS`, `verify_node`/`grounding.py`, and `report_view.py` in sync. `render_investigation_report` starts with the root-cause assessment; `render_evidence_explorer` lists each evidence source once with the claims that cite it. Both must keep "Root cause is not confirmed" visible.

5. **Simulated remediation**:
   - **Allowlist and handlers.** `remediation_catalog.CATALOG` is the allowlist. Each action has a `simulated_environment.ACTION_HANDLERS` entry, which only updates the `simulated_components` table. `test_remediation_safety.py` asserts the handler keys equal the catalog keys and AST-scans the remediation files for subprocess, network or eval use.
   - **Recommendations.** `remediation_engine.recommend_remediations` selects actions only by the rule-based technical category, adding the runner-up category when the classification is ambiguous. Report text is context only.
   - **Lifecycle:**
     - `approve_remediation` / `reject_remediation`: approval requires `confirm=True`, and High risk needs a justification. Recommendations are recomputed server-side.
     - `execute_remediation`: requires an unexpired approval, an open incident and an allowlisted target. It applies a cooldown and a per-incident limit, claims the record with an atomic `approved -> executing` update, and records handler errors as `execution_failed`.
     - `verify_remediation`: combines simulated health with service log lines in the latest window after execution. A `recovered` result moves the incident to `Mitigated`; resolving stays human.
   - **Storage and settings.** Data lives in migration 3 tables (`remediation_actions`, `remediation_verifications`, `simulated_components`) plus `incident_events`. Limits come from `config.get_remediation_settings()` (`IRC_REMEDIATION_*`, `IRC_VERIFICATION_*`).
   - **Dashboard.** `remediation_view.render_remediation_panel` renders in the incident detail's Response tab.

6. **Evaluation**:
   - **Inputs.** `data/evaluation/scenarios.json` holds labelled synthetic scenarios as `[offset, level, message]` events, expanded by `evaluation_dataset.scenario_log_lines`. `mock_llm_responses.json` holds hand-written mock reports, cited by `LOG-n` position in the expanded lines.
   - **Runner.** `evaluation_runner.run_evaluation` returns a `rule_based` section (detection, classification, retrieval with `pipeline` and `oracle_category` variants) and an `llm` section (`offline_mock`, `live` or `skipped`). Offline mode runs mocks through `investigation_graph.build_investigation_input`, `_request_report` (with `MockLLMClient`) and `verify_node`; live mode runs the graph nodes.
   - **Results.** Results export to `data/evaluation/results/` (git-ignored; `IRC_EVALUATION_RESULTS_DIR` overrides). `pages/1_Evaluation.py` is the Streamlit page; live mode is CLI-only.
   - **Rules:**
     - Never hard-code or hand-edit metrics.
     - Undefined metrics are `None`.
     - Don't change labels to match outputs, or tune classifier rules to the evaluation set.
     - `holdout_scenarios.json` must not be used to design fixes. Evaluate it with `--dataset ... --llm skip`, and compare runs with `--baseline old/results.json`.
     - Regression tests for the Phase 6 findings are in `tests/test_reliability_regressions.py`.
     - Keep the disclaimers (`DATASET_NOTE`, `OFFLINE_NOTE`) visible.
     - If the mock files change, update the hand-computed expectations in `tests/test_evaluation_runner.py`, which use their own small datasets.

7. **Analytics**:
   - **Module.** `incident_copilot/analytics.py` computes every dashboard figure from SQLite. The metric definitions in its docstring are the source of truth: the page and README mirror them.
   - **Queries.** Each section is an aggregate query over the `_filtered()` CTE. `AnalyticsFilters.where()` builds parameterised SQL; never interpolate filter values. Durations use `julianday` (offset-aware) and exclude and count unparseable or negative values.
   - **Missing data.** Undefined metrics return `None` (shown as N/A), never 0.
   - **Page.** `pages/2_Analytics.py` is read-only and draws Altair charts. Severity uses one-hue sequential blues; other charts are single-colour.

8. **Deployment and access control** (README "Deployment"):
   - `incident_copilot/security.py` holds the shared helpers. `payment_api` protects `GET /logs` (bounded tail: `lines` ≤ `IRC_LOGS_MAX_LINES`, ≤ `IRC_LOGS_MAX_BYTES`) and `POST /demo/failure` with `IRC_API_TOKEN` (header only; 503 when unset = fail closed); `POST /payments` only with `IRC_PAYMENTS_REQUIRE_TOKEN=true`.
   - `monitor.load_payment_api_logs` reads `IRC_PAYMENT_LOG_URL` over HTTP when set (bearer token, no redirects, HTTPS or loopback unless `IRC_ALLOW_INSECURE_LOG_URL`), else the local file. Remote failures raise `LogSourceError`; `app.py` then pauses detection **and** stale-incident recovery. Never return "" for a remote failure.
   - `vector_store.ensure_knowledge_base` indexes only an empty collection; `index_documents` upserts stable ids.
   - `operator_auth_view.render_operator_sign_in` gates every state-changing dashboard control (incident actions, AI investigation, remediation, evaluation runs) via `IRC_OPERATOR_PASSWORD` / `IRC_REQUIRE_OPERATOR_AUTH`. New controls must be gated the same way. Never put secrets in messages, logs or the DB.
   - `IRC_DASHBOARD_ACCESS=private` makes every page call `require_dashboard_access()` (after `st.set_page_config`) and stop until a viewer (`IRC_VIEWER_PASSWORD`, read-only) or operator signs in. New pages must call it. Every page calls `apply_streamlit_secrets()` **before** importing `incident_copilot` modules (db, vector_store and monitor read paths at import time).
   - Runtime paths: `IRC_DB_PATH`, `IRC_CHROMA_DIR`, `IRC_LOG_DIR`, `IRC_EVALUATION_RESULTS_DIR` (the image puts all under `/data`; never mount over `/app/data`, which holds runbooks and datasets).
   - `incident_copilot/log_files.py`: `SafeRotatingFileHandler` (bounded retention, never drops a record when a Windows rename fails) and `tail_lines`, which reads into `payment_api.log.1`, `.2`… Every log reader must use it so detection sees lines rotated out of the current file.
   - `requirements.txt` pins torch three times (CPU wheel URLs for Linux x86_64 py3.11/3.12, PyPI elsewhere); keep the versions in step. It is also Streamlit Community Cloud's dependency file.
   - `tests/conftest.py` clears these variables for every test (autouse); set them with `monkeypatch.setenv` in tests.

9. **Interface** (presentation only):
   - **Theme.** `.streamlit/config.toml` holds the theme; `ui_theme.py` holds the shared helpers and a small constant stylesheet. Keep chart colours in `pages/2_Analytics.py` in step with the config.
   - **Page order.** Every page calls `apply_streamlit_secrets()` before `incident_copilot` imports, then `set_page_config`, `apply_theme()`, `require_dashboard_access()`, `render_navigation()`. The built-in sidebar navigation is off, so add new pages to `ui_theme.PAGES`.
   - **Untrusted text.** Log lines, LLM output and user input go through `escape()`, `prose()`, `mono()` or `log_block()`. Never use `unsafe_allow_html`, and never format values into `_CSS`.
   - **Static files.** `static/` is served without sign-in: fonts and their licences only (a test checks this).
   - **Selection.** The selected incident lives in `st.session_state["selected_incident_id"]` and the `?incident=` address. It must not change when incidents arrive, change status or leave the filter. Only the selected incident's widgets are rendered, keyed by incident id.
   - **Evaluation notices.** `DATASET_NOTE` and `OFFLINE_NOTE` are shown above the tabs, so they are visible next to every metric.

## Testing conventions

`tests/test_payment_api.py` swaps the API logger's handlers so tests never write to `data/logs`. `tests/test_app_smoke.py` runs `app.py` with Streamlit's `AppTest` against an isolated DB and log file.

Graph tests never hit the network: they `monkeypatch` `investigation_graph.Groq` with a fake client returning `SimpleNamespace` responses, patch `investigation_graph.os.getenv` for the API key, and patch `investigation_graph.retrieve_evidence` for RAG (see `tests/test_investigation_graph_failures.py` and `tests/test_investigation_graph_integration.py`). Follow the same pattern for new graph tests. Note that importing `investigation_graph` still imports `vector_store`, which loads the embedding model.
