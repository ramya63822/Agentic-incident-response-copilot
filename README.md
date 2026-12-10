# Agentic Incident Response Copilot

An AI-assisted incident investigation prototype for a simulated payment service. The project detects recurring application errors, stores incident evidence, retrieves operational knowledge, and uses an LLM to prepare structured investigation reports for engineer review.

> **Project scope:** This is a development/portfolio prototype running against a simulated payment service and sample operational knowledge. It does not make production changes, restart real services, roll back deployments, or remediate anything automatically. Its remediation workflow runs only predefined **simulated** actions, and only after an engineer explicitly approves each one.

## What it does

- **Simulates a payment service:** A FastAPI application exposes payment endpoints and controlled failure scenarios for testing.
- **Generates service traffic:** A traffic simulator sends normal and failing requests so monitoring and investigation can be exercised without a production system.
- **Detects incidents from multiple signals:** A rule-based monitor parses application logs and evaluates three signals: an error burst (by default 3+ errors within 60 seconds, the original rule), a latency breach (repeated requests above a latency threshold), and a failed-request error rate. All thresholds are configurable.
- **Classifies incidents technically:** A deterministic, rule-based classifier assigns a failure category (payment, database, dependency timeout, authentication, rate limiting, application server, network, resource exhaustion, or unknown) with affected service, severity, a heuristic confidence, and the supporting log lines. This is separate from the existing evidence-provenance label (simulated / operational candidate / mixed).
- **Persists, deduplicates and correlates incidents:** Incident records and evidence are stored in SQLite with versioned, backward-compatible migrations. Repeat detections with the same fingerprint (service + technical category) are merged into the open incident; incidents on the same service close together in time share a correlation ID.
- **Supports human-in-the-loop response:** Engineers acknowledge, assign, annotate, mitigate, and resolve incidents from the dashboard. Status changes follow validated transitions and are recorded with the engineer's name in an incident timeline. Automatic recovery only closes incidents nobody has acknowledged.
- **Offers safe, simulated remediation:** For each incident, a deterministic engine recommends actions from a fixed allowlist (restart the payment service, recover database connectivity, recover an upstream dependency), labelled with risk, reason, expected outcome, risks and supporting log lines. An engineer must explicitly approve an action before it runs. It then runs only against simulated components, and recovery is verified against the service logs written afterwards. Approvals, rejections, executions and verifications are stored in SQLite and in the incident timeline.
- **Retrieves operational context with metadata:** Sentence Transformers creates embeddings for runbook and historical-incident content; ChromaDB stores and searches the resulting vectors. Knowledge chunks are tagged with failure categories, services, titles and sections. Retrieval searches runbooks and historical incidents separately, filters out chunks tagged for a different category or service, and boosts matching ones. Every retrieved item carries a citation id and source attribution.
- **Runs an orchestrated investigation:** LangGraph coordinates four sequential stages: classification, evidence retrieval, LLM investigation, and report verification.
- **Generates evidence-grounded investigation reports:** A Groq-hosted LLM receives the current incident evidence, deterministic classification, and retrieved context, each item labelled with a citation id (`LOG-n`, `RB-n`, `HI-n`). Deterministic verification then checks every observed fact and hypothesis against the cited evidence, separates observed facts, rule-based candidate causes and AI-generated hypotheses, and only allows a confirmed root cause when a high-confidence hypothesis cites current-log evidence and no historical incident was involved.
- **Degrades safely when the LLM is unavailable:** Missing API keys, timeouts, rate limits and malformed responses produce clear errors; transient failures and malformed JSON are retried. The dashboard then shows a clearly-labelled deterministic report (log facts, rule-based causes, runbook references) instead of failing.
- **Displays results:** Streamlit provides the incident dashboard, incident history, manual incident intake, and AI investigation report view.

## Architecture

```text
                  Simulated payment traffic
                            |
                            v
                 FastAPI Payment Service
                  /payments  /demo/failure
                            |
                            v
                     Application logs
                            |
                            v
              Rule-based log monitor / detector
                (3 or more errors / 60 seconds)
                            |
                            v
                   SQLite incident store
                            |
                            v
                 LangGraph investigation
                            |
              +-------------+-------------+
              |             |             |
              v             v             v
          Classify       Retrieve     Investigate
       current logs    ChromaDB RAG    Groq LLM
              |         /       \         |
              |    Runbooks   Historical  |
              |               incidents   |
              +-------------+-------------+
                            |
                            v
                    Verify report schema
                            |
                            v
                 Streamlit incident dashboard
                            |
                            v
         Remediation engine (allowlisted, simulated)
   recommend -> engineer approval -> execute -> verify recovery
```

### LangGraph investigation stages

1. **Classify** — applies the deterministic provenance classifier (checks for the `reason=simulated_failure` marker) and the rule-based technical classifier. The technical category is added to the retrieval query and LLM input, and is attached to the report by code rather than by the model.
2. **Retrieve** — builds a focused query (incident title and service, technical category and its description, symptoms, and de-duplicated log messages with timestamps, request ids, UUIDs and amounts removed), then retrieves runbook and historical-incident chunks filtered and ranked by category and service. Retrieval failures are recorded as limitations instead of aborting the investigation.
3. **Investigate** — sends the incident, classifications, citation-labelled log lines and retrieved context to the configured Groq model, with a per-request timeout and retries, and parses its JSON response.
4. **Verify** — checks required report fields and data types, then grounds the report:
   - observed facts must cite valid evidence ids (a transparent word-overlap match against log lines is the fallback); facts without support move to `unsupported_claims`;
   - each AI hypothesis is labelled `log_supported`, `context_only` or `unsupported`; hypotheses not supported by current logs have their confidence capped at Low, and invented citation ids are reported;
   - root-cause confirmation is withheld unless a High-confidence hypothesis cites current-log evidence and no historical incident was retrieved;
   - missing evidence (per technical category, plus what the AI lists) and system-detected limitations are listed explicitly;
   - deterministic classifications, rule-based candidate causes and attributed evidence sources are attached by code, not by the model.

Historical incidents and runbooks are context for an investigation; they are not proof of the current incident's root cause. Findings are presented for human review. Investigation output never triggers remediation: the remediation engine below selects actions from its own allowlist and runs nothing without engineer approval.

## Technology stack

| Area | Technologies |
|---|---|
| Language | Python 3.11 |
| API and service simulation | FastAPI, Uvicorn |
| Dashboard | Streamlit |
| Workflow orchestration | LangGraph |
| LLM inference | Groq API |
| Retrieval and embeddings | ChromaDB, Sentence Transformers (`all-MiniLM-L6-v2`) |
| Persistence | SQLite |
| Testing | Pytest |
| Configuration | `python-dotenv`, environment variables |

## Repository layout

```text
incident-response-copilot-starter/
├── app.py                         # Streamlit dashboard
├── report_view.py                 # Dashboard rendering of classifications and reports
├── remediation_view.py            # Dashboard remediation panel (approve/execute/verify)
├── payment_api.py                 # Simulated payment-service API
├── traffic_simulator.py           # Generates normal and failure traffic
├── rebuild_knowledge_base.py      # Rebuilds the local ChromaDB knowledge base
├── requirements.txt
├── .env.example                   # Environment-variable template, if present
├── incident_copilot/
│   ├── incident_detector.py       # Repeated-error detection rules
│   ├── incident_classifier.py     # Evidence-provenance classification (simulated vs. other)
│   ├── technical_classifier.py    # Rule-based technical failure categories
│   ├── signal_detector.py         # Multi-signal detection (errors, latency, error rate)
│   ├── log_events.py              # Structured log-line parsing
│   ├── db.py                      # SQLite connection and schema migrations
│   ├── incident_store.py          # Incident persistence, deduplication, lifecycle
│   ├── investigation_engine.py    # Dashboard-facing investigation entry point
│   ├── investigation_graph.py     # LangGraph workflow and report verification
│   ├── evidence_retriever.py      # Query construction, metadata filtering, citations
│   ├── grounding.py               # Evidence grounding and root-cause verification
│   ├── remediation_catalog.py     # Allowlist of simulated remediation actions
│   ├── remediation_engine.py      # Recommendations, approval, execution, verification
│   ├── simulated_environment.py   # Simulated components the actions operate on
│   ├── vector_store.py            # ChromaDB and embedding operations
│   ├── document_processor.py      # Knowledge chunking, front matter and section metadata
│   ├── log_parser.py              # Log parsing and analysis
│   ├── monitor.py                 # Reads logs and invokes detection
│   ├── schemas.py                 # Shared data structures
│   └── config.py                  # Project configuration
├── data/
│   ├── logs/                      # Simulated service logs
│   ├── runbooks/                  # Operational guidance documents
│   ├── incidents/                 # Historical incident examples
│   ├── chroma_db/                 # Generated vector database (local)
│   └── incidents.db               # Generated SQLite database (local)
└── tests/                         # Unit, integration, and failure-path tests
```

Generated files and some optional helper scripts may differ by checkout. The source modules and test files in the repository are the definitive reference for the current implementation.

## Requirements

- Windows, macOS, or Linux
- Python 3.11 recommended
- A Groq API key for live LLM investigations
- Internet access for the first download of the embedding model and for Groq API requests

Install the dependencies from `requirements.txt`. The project uses LangGraph, Groq, ChromaDB, Sentence Transformers, FastAPI, Streamlit, Uvicorn, `python-dotenv`, and Pytest.

## Setup on Windows PowerShell

Open PowerShell in the project root:

```powershell
cd C:\Projects\incident-response-copilot-starter

python -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

If PowerShell blocks virtual-environment activation, call the environment's Python directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Configure the Groq API

Create a `.env` file in the project root and add:

```dotenv
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-20b
```

`GROQ_MODEL` is optional; the investigation module defaults to `openai/gpt-oss-20b` when it is not set. Keep `.env` private and do not commit API keys to Git.

### Detection settings (optional)

Thresholds are read from environment variables (or `.env`). Defaults reproduce the original behaviour.

| Variable | Default | Meaning |
|---|---|---|
| `IRC_ERROR_THRESHOLD` | 3 | Errors needed for the error-burst signal |
| `IRC_ERROR_WINDOW_SECONDS` | 60 | Sliding window for all signals |
| `IRC_LOOKBACK_SECONDS` | 60 | How far back the dashboard reads live logs |
| `IRC_LATENCY_THRESHOLD_MS` | 1000 | Latency treated as slow |
| `IRC_LATENCY_BREACH_COUNT` | 3 | Slow requests needed for the latency signal |
| `IRC_ERROR_RATE_THRESHOLD` | 0.5 | Failed-request ratio for the error-rate signal |
| `IRC_ERROR_RATE_MIN_REQUESTS` | 6 | Minimum requests before error rate is evaluated |
| `IRC_RECOVERY_AFTER_SECONDS` | 30 | Quiet period before unacknowledged incidents auto-recover |
| `IRC_CORRELATION_WINDOW_SECONDS` | 300 | Time window for correlating incidents on one service |
| `IRC_MAX_EVIDENCE_LINES` | 50 | Evidence lines stored per incident |
| `IRC_DB_PATH` | `data/incidents.db` | SQLite database location |
| `IRC_LLM_TIMEOUT_SECONDS` | 30 | Timeout for each Groq request |
| `IRC_LLM_MAX_ATTEMPTS` | 2 | Attempts for timeouts, rate limits, server errors and malformed JSON |
| `IRC_LLM_RETRY_BACKOFF_SECONDS` | 1 | Linear back-off between transport retries |
| `IRC_REMEDIATION_APPROVAL_TTL_SECONDS` | 900 | An approval must be executed within this time |
| `IRC_REMEDIATION_COOLDOWN_SECONDS` | 120 | Minimum gap between runs of the same action on the same target |
| `IRC_REMEDIATION_MAX_EXECUTIONS` | 3 | Remediation executions allowed per incident |
| `IRC_VERIFICATION_WINDOW_SECONDS` | 60 | Log observation window before recovery can be confirmed |
| `IRC_VERIFICATION_MIN_SUCCESSES` | 3 | Successful requests required in that window |
| `IRC_VERIFICATION_MAX_ERRORS` | 0 | Errors or slow requests tolerated in that window |
| `IRC_SIMULATE_REMEDIATION_FAILURE` | (empty) | Comma-separated action ids whose simulated run should fail (demo of the failure path) |

### Build or refresh the knowledge base

Run this when adding or changing runbooks or historical-incident documents, and once after updating to this version (chunks now carry category, service and section metadata):

```powershell
python rebuild_knowledge_base.py
```

The script rebuilds the local ChromaDB collection from the project knowledge files. The first embedding-model load may take longer because the model must be downloaded.

## Run the application

Use **three separate PowerShell terminals**, all opened in the project root and using the same `.venv` environment.

**Terminal 1 — Start the simulated payment API**

```powershell
.\.venv\Scripts\Activate.ps1
python -m uvicorn payment_api:app --reload
```

**Terminal 2 — Generate payment traffic**

```powershell
.\.venv\Scripts\Activate.ps1
python traffic_simulator.py
```

The default pattern is five successful requests followed by three intentional failures. Choose a different simulated failure mode with `--scenario`:

```powershell
python traffic_simulator.py --scenario db_timeout          # database timeouts (HTTP 500)
python traffic_simulator.py --scenario dependency_failure  # upstream dependency timeouts (HTTP 504)
python traffic_simulator.py --scenario latency_spike       # slow but successful requests
python traffic_simulator.py --scenario mixed --count 40    # rotate scenarios each cycle
```

Every injected failure is logged with `reason=simulated_failure` and a `scenario=` field. The latency spike really delays the request (`IRC_SIMULATED_LATENCY_SECONDS`, default 1.5), so logged `latency_ms` values are measured, not invented.

**Terminal 3 — Start the Streamlit dashboard**

```powershell
.\.venv\Scripts\Activate.ps1
python -m streamlit run app.py
```

Open the local URL printed by Streamlit in your browser. The traffic simulator produces requests for the payment API; the monitor reads the generated logs, records detected incidents, and the dashboard displays the incident history. Select an incident in the dashboard to run its AI investigation.

> Run `python -m streamlit` rather than a standalone `streamlit` command if multiple Python installations or virtual environments are present. This helps ensure Streamlit uses the same environment where project dependencies are installed.

## Run the tests

From the project root, with the virtual environment active:

```powershell
python -m pytest -v
```

The latest recorded full-suite run completed with **260 tests passing**. The suite covers document processing, evidence retrieval, provenance and technical classification, multi-signal detection, schema migrations, incident deduplication and lifecycle, the simulated payment API, monitoring, LangGraph nodes, graph integration, Groq/report failure handling, evidence grounding and root-cause verification, metadata-aware retrieval, LLM retries/timeouts and the deterministic fallback, the remediation workflow (recommendations, approval rules, guarded execution, recovery verification, audit trail, and static checks that the remediation code cannot run commands or open network connections), and headless Streamlit smoke tests including report rendering and the approve/execute/verify flow. Groq is always mocked; no API key is needed.

## Investigation report contents

The generated report is structured around:

- Incident summary
- Observed facts, each with the `LOG`/`RB`/`HI` evidence it cites, plus claims excluded for lack of evidence
- Rule-based candidate causes from the deterministic technical classifier
- AI-generated hypotheses with grounding status, adjusted and original model confidence, cited evidence, and missing evidence
- Recommended diagnostic checks
- Root-cause verification: whether the model claimed a root cause, whether it was accepted, and why
- Missing evidence (system- and AI-identified)
- Model-stated limitations and system-detected limitations
- Deterministic provenance classification, rule-based technical classification, and attributed evidence sources (file, section or incident id, chunk, relevance, retrieval filters)
- Model, token-usage and LLM status metadata (attempts, or the reason the deterministic fallback was used)

A model-generated hypothesis is not automatically a confirmed root cause. Engineers should compare each hypothesis with current incident evidence and perform any operational action through their normal review and approval process.

## Simulated remediation

Each incident in the dashboard has a **Remediation (simulated, approval required)** panel.

1. **Recommend.** The engine picks actions from a fixed allowlist by the incident's rule-based technical category:

   | Category | Action | Simulated target | Base risk |
   |---|---|---|---|
   | payment, application server, resource exhaustion | Restart payment service | `payment-api` | Medium |
   | database | Recover database connectivity | `payment-db` | Medium |
   | dependency timeout, network | Recover upstream dependency connection | a dependency named in the logs and on the allowlist (`fraud-check`) | Low |
   | authentication, rate limiting, unknown | none: manual investigation | – | – |

   Each recommendation shows the action, reason, expected outcome, risks, preconditions, rollback note and supporting log lines. Risk is raised one level when the classification is ambiguous or low-confidence, when the action comes from the runner-up category, and when the same action has already failed for this incident. High-risk actions need a written justification. An AI report is shown as context (related hypotheses, root-cause status) but never selects an action, a target or a command.
2. **Approve or reject.** The engineer named in the sidebar must tick an explicit confirmation. The engine recomputes the recommendation server-side, so only an action recommended for that incident can be approved. Approving acknowledges an `Active` incident.
3. **Execute.** Only an approved, unexpired action on an open incident can run, once. Runs are limited by the cooldown and the per-incident limit. The run calls a fixed Python handler that updates a row in the `simulated_components` table. No shell command, process, network call or real infrastructure is involved. Failures are recorded as `execution_failed`.
4. **Verify.** Verification combines the simulated component health with the real payment-API log lines from the latest observation window after execution. Errors or slow requests mean *not recovered*. Enough successful requests over a full window mean *recovered*, which moves the incident to `Mitigated`. Otherwise the result is *pending* or *inconclusive* and can be re-checked. Resolving the incident stays a human decision.

Every step is stored in `remediation_actions` / `remediation_verifications` (schema migration 3, additive only) and in the incident timeline.

**Demo.**

1. Run `python traffic_simulator.py --scenario db_timeout` until an incident appears.
2. Enter your name in the sidebar, then approve and execute *Recover database connectivity*.
3. The simulated action does not change the payment-API process or stop the simulator's injected failures. While they continue, **Verify recovery** correctly reports *not recovered*.
4. Stop the simulator (Ctrl+C) and send only successful requests for a little over a minute:

   ```powershell
   1..15 | ForEach-Object {
       Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/payments `
           -ContentType 'application/json' -Body '{"amount": 10}' | Out-Null
       Start-Sleep -Seconds 5
   }
   ```

5. Click **Verify recovery** again. Once a full window contains no errors, the result is *recovered*.

## Current limitations and scope

- The payment API and traffic are simulated; this is not connected to a production monitoring environment.
- The knowledge base contains project runbooks and historical examples. Retrieved historical incidents provide context, not proof.
- LLM output can be incomplete or incorrect. Grounding checks that cited evidence exists and that facts relate to log lines; it does not prove that a statement correctly interprets that evidence. The word-overlap fallback can accept loosely related statements or reject correct paraphrases.
- Retrieval relevance has only been checked manually on the small fictional knowledge base (three runbooks, two historical incidents). Category/service filtering depends on hand-written tags; untagged documents are treated as general guidance.
- Current monitoring is log/rule based. Production metrics, distributed tracing, and external observability integrations are not part of the demonstrated prototype.
- Technical classification uses keyword/field rules. Its confidence value is a transparent heuristic (evidence coverage, margin over the runner-up category, rule strength), not a calibrated probability, and it has not been validated against labelled production incidents.
- Remediation is simulated end to end. Actions update simulated component state in SQLite; they do not restart the FastAPI process, change configuration or contact any infrastructure, and nothing runs without an engineer's approval. The action catalog, risk levels and category mapping are hand-written for this prototype and have not been validated against real incidents.
- Recovery verification relies on the payment-API log file and a simulated health flag. A "recovered" result means the logs in the observation window met the configured thresholds. It does not prove the action caused the recovery: stopping the failure injection has the same effect.
- Engineer identity is the free-text name typed in the sidebar; there is no authentication or role-based authorisation for approvals.
- Investigation reports are kept only in the Streamlit session and are not persisted.
- Latency, throughput, cost, and production reliability have not been benchmarked; no p95 latency or production SLA is claimed.

## Security notes

- Store API credentials in `.env` or your deployment platform's secret manager.
- Do not commit `.env`, local databases, vector-store data, or private logs.
- Use synthetic or sanitized logs when sharing project examples.
- Keep any remediation actions under explicit engineer control. Remediation here is limited to an allowlist of simulated handlers; never wire LLM output to command execution or real infrastructure.

## License

Add a license file before describing this repository as open source. Until then, all rights are reserved by the repository owner.
