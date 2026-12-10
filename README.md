# Agentic Incident Response Copilot

An AI-assisted incident investigation prototype for a simulated payment service. The project detects recurring application errors, stores incident evidence, retrieves operational knowledge, and uses an LLM to prepare structured investigation reports for engineer review.

> **Project scope:** This is a development/portfolio prototype running against a simulated payment service and sample operational knowledge. It does not make production changes, restart services, roll back deployments, or automatically remediate incidents.

## What it does

- **Simulates a payment service:** A FastAPI application exposes payment endpoints and controlled failure scenarios for testing.
- **Generates service traffic:** A traffic simulator sends normal and failing requests so monitoring and investigation can be exercised without a production system.
- **Detects incidents from multiple signals:** A rule-based monitor parses application logs and evaluates three signals: an error burst (by default 3+ errors within 60 seconds, the original rule), a latency breach (repeated requests above a latency threshold), and a failed-request error rate. All thresholds are configurable.
- **Classifies incidents technically:** A deterministic, rule-based classifier assigns a failure category (payment, database, dependency timeout, authentication, rate limiting, application server, network, resource exhaustion, or unknown) with affected service, severity, a heuristic confidence, and the supporting log lines. This is separate from the existing evidence-provenance label (simulated / operational candidate / mixed).
- **Persists, deduplicates and correlates incidents:** Incident records and evidence are stored in SQLite with versioned, backward-compatible migrations. Repeat detections with the same fingerprint (service + technical category) are merged into the open incident; incidents on the same service close together in time share a correlation ID.
- **Supports human-in-the-loop response:** Engineers acknowledge, assign, annotate, mitigate, and resolve incidents from the dashboard. Status changes follow validated transitions and are recorded with the engineer's name in an incident timeline. Automatic recovery only closes incidents nobody has acknowledged.
- **Retrieves operational context:** Sentence Transformers creates embeddings for runbook and historical-incident content; ChromaDB stores and searches the resulting vectors.
- **Runs an orchestrated investigation:** LangGraph coordinates four sequential stages: classification, evidence retrieval, LLM investigation, and report verification.
- **Generates investigation reports:** A Groq-hosted LLM receives the current incident evidence, deterministic classification, and retrieved context to produce a structured report for engineer review.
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
```

### LangGraph investigation stages

1. **Classify** — applies the deterministic provenance classifier (checks for the `reason=simulated_failure` marker) and the rule-based technical classifier. The technical category is added to the retrieval query and LLM input, and is attached to the report by code rather than by the model.
2. **Retrieve** — builds a query from the incident details and current logs, then retrieves relevant runbook and historical-incident chunks from ChromaDB.
3. **Investigate** — sends the incident, classification, current logs, and retrieved context to the configured Groq model and parses its JSON response.
4. **Verify** — checks required report fields and data types, normalizes `possible_causes` for the dashboard, records investigation limitations, and attaches classification and evidence-source information.

Historical incidents and runbooks are context for an investigation; they are not proof of the current incident's root cause. Findings are presented for human review. The prototype does not perform automatic production remediation.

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
│   ├── evidence_retriever.py      # Retrieval interface
│   ├── vector_store.py            # ChromaDB and embedding operations
│   ├── document_processor.py      # Knowledge-document chunking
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

### Build or refresh the knowledge base

Run this when adding or changing runbooks or historical-incident documents:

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

The latest recorded full-suite run completed with **117 tests passing**. The suite covers document processing, evidence retrieval, provenance and technical classification, multi-signal detection, schema migrations, incident deduplication and lifecycle, the simulated payment API, monitoring, LangGraph nodes, graph integration, Groq/report failure handling, and a headless Streamlit smoke test. Groq is always mocked; no API key is needed. Re-run the suite after code changes to confirm the current checkout's status.

## Investigation report contents

The generated report is structured around:

- Incident summary
- Observed facts from current logs
- Possible root-cause hypotheses
- Supporting and missing evidence for hypotheses
- Recommended diagnostic checks
- Root-cause confirmation status
- Investigation limitations
- Deterministic provenance classification, rule-based technical classification, and evidence-source details
- Model and token-usage metadata when returned by the API

A model-generated hypothesis is not automatically a confirmed root cause. Engineers should compare each hypothesis with current incident evidence and perform any operational action through their normal review and approval process.

## Current limitations and scope

- The payment API and traffic are simulated; this is not connected to a production monitoring environment.
- The knowledge base contains project runbooks and historical examples. Retrieved historical incidents provide context, not proof.
- LLM output can be incomplete or incorrect; the verification node validates structure and records limitations, but it does not establish that every diagnosis is factually correct.
- Current monitoring is log/rule based. Production metrics, distributed tracing, and external observability integrations are not part of the demonstrated prototype.
- Technical classification uses keyword/field rules. Its confidence value is a transparent heuristic (evidence coverage, margin over the runner-up category, rule strength), not a calibrated probability, and it has not been validated against labelled production incidents.
- The system generates diagnostic recommendations but does not automatically execute remediation, deployment rollback, service restart, or configuration changes.
- Human approval/rejection records and persistent engineer review notes are not yet part of the implemented workflow.
- Latency, throughput, cost, and production reliability have not been benchmarked; no p95 latency or production SLA is claimed.

## Security notes

- Store API credentials in `.env` or your deployment platform's secret manager.
- Do not commit `.env`, local databases, vector-store data, or private logs.
- Use synthetic or sanitized logs when sharing project examples.
- Keep any remediation actions under explicit engineer control.

## License

Add a license file before describing this repository as open source. Until then, all rights are reserved by the repository owner.
