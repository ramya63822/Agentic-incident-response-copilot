# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Prototype incident-response copilot for a **simulated** payment service: a FastAPI service writes logs, a rule-based monitor turns repeated errors into incidents stored in SQLite, and a LangGraph workflow (classify → retrieve → investigate → verify) produces an LLM investigation report shown in Streamlit. It is diagnostic only: it must never perform or recommend automatic remediation, and LLM hypotheses are never treated as confirmed root causes.

## Commands (Windows PowerShell, project root, `.venv` active)

```powershell
python -m pip install -r requirements.txt
python rebuild_knowledge_base.py               # re-embed data/runbooks + data/incidents into ChromaDB
python -m uvicorn payment_api:app --reload     # terminal 1: simulated payment API
python traffic_simulator.py                    # terminal 2: normal + failing traffic
python -m streamlit run app.py                 # terminal 3: dashboard (also runs monitoring)

python -m pytest -v                                                    # full suite
python -m pytest tests/test_investigation_graph.py -v                  # one file
python -m pytest tests/test_investigation_graph.py::test_classify_mixed_incident -v  # one test
```

- Use `python -m pytest` / `python -m streamlit`, not the bare commands: there is no conftest/pytest config, so `python -m` is what puts the project root on `sys.path` for `import incident_copilot`.
- `requirements.txt` looks like a broad environment freeze and does **not** list several core deps (`langgraph`, `groq`, `chromadb`, `sentence-transformers`, `fastapi`, `pytest`). Install those explicitly if missing.
- `tests/evaluate_retrieval.py`, `tests/inspect_knowledge_base.py`, `tests/run_investigation_engine.py` are manual scripts (not collected by pytest); `run_investigation_engine.py` makes a real Groq call.
- No linter/formatter is configured.

## Configuration

`.env` in the root (loaded via `python-dotenv` in `investigation_graph.py`): `GROQ_API_KEY` (required for live investigations), `GROQ_MODEL` (default `openai/gpt-oss-20b`). `incident_copilot/config.py` (`get_openai_api_key`) is unused leftover code.

## Architecture

Data flows through files under `data/`, with paths derived from each module's `BASE_DIR = Path(__file__).resolve().parent.parent`:

1. **`payment_api.py`** logs to `data/logs/payment_api.log` in the format `<ISO-UTC-timestamp> <LEVEL> payment-api <message>`. `POST /payments` with `simulate_failure=true` logs `reason=simulated_failure`; `POST /demo/failure` logs `reason=demo_failure`. The `reason=simulated_failure` marker is significant downstream.
2. **Monitoring runs inside `app.py`**, not as a separate process: each Streamlit rerun reads the log and calls `monitor.check_for_incident_signals` → `signal_detector.detect_multi_signal_incident` (error burst via the original `incident_detector.detect_incident`, latency breach, error rate; thresholds from `config.get_detection_settings()` / `IRC_*` env vars). The original `check_for_incident` is kept for compatibility. `incident_store.record_incident` merges into the open incident with the same fingerprint (`service|technical_category`) and assigns a `correlation_id`. `recover_stale_incidents` only auto-recovers unacknowledged (`Active`) incidents.
   - Two independent classifications: `incident_classifier` = **provenance** (simulated / operational_candidate / mixed, via `reason=simulated_failure`); `technical_classifier` = **failure category** (payment, database, dependency_timeout, auth, rate_limiting, app server, network, resource_exhaustion, unknown) with weighted regex rules, severity, heuristic confidence, and supporting evidence. Latency and HTTP 5xx are `symptoms`, not categories. Keep these two concerns separate.
   - Schema changes go through numbered, idempotent migrations in `db.py` (`schema_migrations` table); never edit an applied migration. `db.DB_PATH` (or `IRC_DB_PATH`) selects the database; tests use the `isolated_db` fixture in `tests/conftest.py`.
   - Human actions (`change_status`, `assign_incident`, `add_incident_note`) require an actor and follow `ALLOWED_TRANSITIONS`; every change is written to `incident_events`.
3. **Knowledge base**: `document_processor.build_chunks` chunks `data/runbooks/*.md` and `data/incidents/historical_incidents.json` (800 chars / 120 overlap; chunk IDs `<file>::<type>::<n>`). `vector_store` embeds with `all-MiniLM-L6-v2` into the persistent ChromaDB collection `incident_knowledge` at `data/chroma_db/` (cosine). Model and client load at **import time** of `vector_store`. Re-run `rebuild_knowledge_base.py` after editing knowledge files; `test_vector_store.py` and `test_retrieval_evaluation.py` query the real local index (expected chunk IDs are hard-coded there, so changing chunking or documents can break them).
4. **Investigation** (`investigation_engine.investigate_incident` → compiled `investigation_graph` in `investigation_graph.py`):
   - `classify_node`: provenance (`classify_incident`), technical category (`classify_technical`), and failure-injection detection. The category is added to the retrieval query.
   - `retrieve_node`: `evidence_retriever.retrieve_evidence` splits results into `runbooks` and `historical_incidents`.
   - `investigate_node`: Groq chat completion in JSON mode with `SYSTEM_INSTRUCTIONS` defining the report schema; attaches `model` and `usage`.
   - `verify_node`: fills safe defaults, enforces types, normalizes `possible_causes` into `{hypothesis, confidence, supporting_evidence, missing_evidence}` dicts (the Streamlit report view relies on this shape), **forces `root_cause_confirmed=False` whenever historical incidents were retrieved**, attaches `incident_classification`, `technical_classification`, `failure_injection_detected`, `evidence_sources`, and adds a limitation when the technical category is unknown/ambiguous/low-confidence.
   Failures raise `RuntimeError` with specific messages that tests assert on.

When changing the report schema, keep `SYSTEM_INSTRUCTIONS`, `verify_node`, and the report rendering in `app.py` in sync.

## Testing conventions

`tests/test_payment_api.py` swaps the API logger's handlers so tests never write to `data/logs`. `tests/test_app_smoke.py` runs `app.py` with Streamlit's `AppTest` against an isolated DB and log file.

Graph tests never hit the network: they `monkeypatch` `investigation_graph.Groq` with a fake client returning `SimpleNamespace` responses, patch `investigation_graph.os.getenv` for the API key, and patch `investigation_graph.retrieve_evidence` for RAG (see `tests/test_investigation_graph_failures.py` and `tests/test_investigation_graph_integration.py`). Follow the same pattern for new graph tests. Note that importing `investigation_graph` still imports `vector_store`, which loads the embedding model.
