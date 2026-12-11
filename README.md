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
- **Evaluates itself reproducibly:** A labelled, synthetic scenario set drives an evaluation framework that covers:
  - detection precision, recall and F1;
  - classification accuracy, per-category precision, recall and F1, and a confusion matrix;
  - retrieval Precision@K, Recall@K and MRR;
  - evidence grounding and citation validity;
  - root-cause hypothesis quality.

  Rule-based and LLM metrics are kept separate. LLM evaluation runs offline on hand-written mock responses by default. Results export to JSON and CSV and appear on an Evaluation page in the dashboard.
- **Analyses incident history:** An Analytics page calculates its figures from the stored incidents, timeline events and remediation records, showing:
  - status counts;
  - detection and closure trends;
  - category and severity distributions;
  - the most affected services;
  - recurrence and correlation patterns;
  - MTTD, MTTA and MTTR;
  - remediation approval, execution and verification rates.

  It can be filtered by date, category, severity, service and status. Metrics without the data they need show N/A.
- **Displays results:** Streamlit provides the incident dashboard, incident history, manual incident intake, AI investigation report view, and the evaluation and analytics pages.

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
   - root-cause confirmation is withheld unless a High-confidence hypothesis cites current-log evidence, no historical incident was retrieved, the rule-based category is known, unambiguous and at least medium confidence, and the hypothesis names a mechanism of that category;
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
├── run_evaluation.py              # Runs the evaluation and exports JSON/CSV
├── pages/1_Evaluation.py          # Streamlit evaluation dashboard page
├── pages/2_Analytics.py           # Streamlit incident analytics page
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
│   ├── analytics.py               # Incident analytics computed with SQLite aggregate queries
│   ├── evaluation_dataset.py      # Loads/validates the labelled evaluation scenarios
│   ├── evaluation_metrics.py      # Precision/recall/F1, confusion matrix, P@K/R@K, MRR
│   ├── evaluation_runner.py       # Runs rule-based and LLM evaluations, exports results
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
│   ├── evaluation/                # Labelled scenarios, mock LLM responses, results/ (generated)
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

The latest recorded full-suite run completed with **355 tests passing**. The suite covers document processing, evidence retrieval, provenance and technical classification, multi-signal detection, schema migrations, incident deduplication and lifecycle, the simulated payment API, monitoring, LangGraph nodes, graph integration, Groq/report failure handling, evidence grounding and root-cause verification, metadata-aware retrieval, LLM retries/timeouts and the deterministic fallback, the remediation workflow (recommendations, approval rules, guarded execution, recovery verification, audit trail, and static checks that the remediation code cannot run commands or open network connections), regression tests for the four evaluation findings, the evaluation framework (metric functions with hand-computed expectations, dataset validation, runner sections, export and the evaluation page), incident analytics (every metric checked against hand-computed values, all filters, empty and incomplete data, time-zone handling, and the analytics page), and headless Streamlit smoke tests including report rendering and the approve/execute/verify flow. Groq is always mocked; no API key is needed.

## Evaluation

```powershell
python run_evaluation.py                     # rule-based + retrieval + offline (mock) LLM evaluation
python run_evaluation.py --skip-retrieval    # without the embedding model / ChromaDB index
python run_evaluation.py --llm skip          # rule-based metrics only
python run_evaluation.py --llm live          # opt-in: real Groq calls (needs GROQ_API_KEY)
python run_evaluation.py --dataset data/evaluation/holdout_scenarios.json --llm skip   # held-out set
python run_evaluation.py --baseline old/results.json   # print and save (comparison.csv) metric deltas
```

The same evaluation can be run from the **Evaluation** page in the Streamlit sidebar. That page offers offline and skip modes only; live mode is CLI-only, so it can't be started by accident.

Results go to `data/evaluation/results/`, which is git-ignored and can be changed with `--output-dir` or `IRC_EVALUATION_RESULTS_DIR`:
- `results.json`: everything, plus metadata (dataset SHA-256, mock-file SHA-256, detection settings, K values, mode, time);
- `summary.csv`, `classification_per_category.csv`, `confusion_matrix.csv`, `scenarios.csv`.

**Dataset.** `data/evaluation/scenarios.json` holds 30 synthetic scenarios:
- 23 incidents, covering all eight failure categories and three `unknown` cases;
- 7 with no incident;
- 5 marked as ambiguous, each with its acceptable categories.

Each scenario stores compact `[offset, level, message]` events, which are expanded into log lines in the payment API's format. Labels are the incident flag, primary and acceptable categories, the ambiguity flag, relevant knowledge-base documents, and root-cause keyword groups. A root cause is `null` when it can't be determined from the logs.

**Held-out set.** `data/evaluation/holdout_scenarios.json` holds 16 more scenarios: 14 incidents (5 ambiguous) and 2 with no incident. They use different wording and failure mixes. They were written and labelled *before* the reliability fixes below and were never used to design them, so they check whether the fixes generalise. No mock LLM responses exist for them, so evaluate them with `--llm skip`.

**Rule-based section** (no LLM):
- **Detection:** precision, recall, F1 and accuracy of multi-signal detection, using the default thresholds and no lookback filter.
- **Classification:** accuracy (strict, unambiguous-only and lenient), per-category precision, recall and F1, macro averages, a confusion matrix over all nine labels, accuracy by confidence level, and precision and recall of the ambiguity flag.
- **Retrieval:** document-level Precision@K, Recall@K, hit rate and MRR, in two variants. `pipeline` filters by the classifier's predicted category, as production does. `oracle_category` filters by the labelled category, to separate retrieval quality from classification errors. Precision@K divides by K, so with one or two relevant documents per scenario it is capped below 1 for larger K. Two noise measures cover incidents where little or nothing is relevant: documents (and historical incidents) returned when no document is relevant, and irrelevant documents returned for incidents classified as `unknown`.

**LLM section:**
- **Offline mode** (`offline_mock`, the default) sends hand-written responses from `mock_llm_responses.json` through the production parser and the grounding and verification code. Some responses contain deliberate defects (invented citations, unsupported facts, wrong or context-only hypotheses, unwarranted root-cause confirmations, malformed JSON), each listed in the file. These metrics test the pipeline and the scoring code. **They say nothing about any model's quality.**
- **Live mode** sends every incident scenario to the configured Groq model. Its results vary from run to run.
- **Metrics:** citation validity (ids the model cited that exist), fact grounding rate, unsupported-claim rate, lexical-fallback and context-only counts, hypothesis grounding mix, confidence caps, root-cause claims vs. confirmations vs. downgrades, and *unsafe confirmations* (confirmed despite historical context, without a log-supported High hypothesis, or with an unknown or ambiguous category; should always be 0).
- **Root-cause quality:** hit@1, hit@3 and MRR on labelled scenarios. On scenarios without a labelled root cause, the abstention rate and the number of unwarranted confirmations. Matching uses labelled keyword groups: a transparent but crude stand-in for semantic agreement.

Every number is computed when the evaluation runs; nothing is hard-coded. Undefined metrics (for example precision with no positive predictions) are reported as empty or "n/a", never as 0 or 1.

### Evaluation-driven reliability fixes

The first evaluation run exposed four problems. Each fix below targets the mechanism behind a problem, not the scenarios that exposed it, and each has regression tests in `tests/test_reliability_regressions.py` that use new log wording.

1. **Mixed evidence was misclassified.** The generic "5xx on the /payments route" rule matched every line of an incident with both database and dependency timeouts, and outscored both real causes.
   - **Fix:** every classifier rule now has a kind: `specific` (describes a mechanism), `status` (a characteristic HTTP status) or `generic` (a symptom shared by many failures). With *explaining away*, generic matches only count on lines that no category explains with specific or status evidence.
   - Generic-only evidence is capped at low confidence. Explained-away categories stay in the `categories` list with `raw_score` and `explained_away` so they remain visible.
2. **Ambiguity detection was weak.** Only the score ratio was checked.
   - **Fix:** evidence is now flagged ambiguous if any of four documented signals hold, and each reason is reported in `ambiguity_reasons` and `ambiguous_with`:
     - comparable scores (the original rule);
     - a second failure mode with its own evidence on separate lines (at least 2 lines and 25% of the top category's lines);
     - most top-category lines also describing another category's mechanism (e.g. "database connection pool exhausted");
     - the top category resting only on status codes or generic symptoms that another category also matches (a bare `status=503`).
3. **Unknown-category retrieval returned irrelevant documents.** On the evaluation sets, the distances of relevant documents (0.25–0.73) and irrelevant ones (0.37–0.89) overlap too much for a similarity threshold to separate them.
   - **Fix:** when the classifier explicitly reports `unknown`, historical incidents are no longer retrieved, because unrelated history biases the investigation. Any runbooks returned are marked `general_guidance`, and the report states this as a limitation.
   - Ranking itself is unchanged: S19's one relevant runbook is still not ranked first.
4. **A root cause was confirmed only because its citations were valid.**
   - **Fix:** confirmation now also requires a known, unambiguous rule-based category with at least medium confidence, and a supporting hypothesis that names a mechanism from that category (checked with the classifier's own mechanism rules).
   - This check works at category level: it can't distinguish two mechanisms within one category, such as pool exhaustion vs. a database outage.

**Results before and after** (UTC 2026-12-10, default settings; development set SHA-256 `e1259c0bc47b…`, held-out set `57679a368513…`). Re-run the evaluation to check the current checkout.

| Metric | Development: before → after | Held-out: before → after |
|---|---|---|
| Detection precision / recall | 1.00 / 1.00 → 1.00 / 1.00 | 1.00 / 1.00 → 1.00 / 1.00 |
| Classification strict accuracy | 0.913 (21/23) → 0.957 (22/23) | 0.929 (13/14) → 0.929 (13/14) |
| Classification lenient accuracy | 0.957 → 1.000 | 1.000 → 1.000 |
| Macro F1 | 0.925 → 0.968 | 0.941 → 0.941 |
| Ambiguity flag precision / recall | 0.667 / 0.400 → 0.833 / 1.000 | 1.000 / 0.500 → 1.000 / 1.000 |
| Retrieval (pipeline) P@1 / R@3 / MRR | 0.905 / 0.893 / 0.938 → 0.905 / 0.952 / 0.944 | 0.769 / 0.923 / 0.885 → unchanged |
| Documents returned when none relevant (mean) | 3.0 → 1.0 | 2.0 → 0.0 |
| Historical incidents returned when none relevant | 4 → 0 | 2 → 0 |
| Unknown category: irrelevant documents returned (mean) | 3.33 → 1.33 | 2.0 → 0.0 |
| Offline mock: root-cause confirmations / unwarranted | 2 / 1 → 1 / 0 | (not evaluated) |
| Offline mock: unsafe confirmations | 0 → 0 | (not evaluated) |
| Offline mock: root-cause hit@1 | 0.846 → 0.846 | (not evaluated) |

How to read these results:
- **The development-set gains are optimistic.** The development set was used to diagnose the problems. The held-out set is the fairer check: there, ambiguity recall rose from 0.5 to 1.0 with precision unchanged, and retrieval noise for its unknown-category incident fell to zero. Classification accuracy on the held-out set did not change; H12 (MySQL "too many connections") is still classified as `resource_exhaustion` rather than the labelled `database_failure`, which is an acceptable alternative.
- **A new false positive:** S06 (calls that "exceeded 3000ms budget" with HTTP 503) is now flagged ambiguous against my label. None of the rules describe that wording, so the classifier only sees a 503. I didn't add a rule for that wording, because it would only fit this dataset.
- **One cause is still confirmed.** S16 (out of memory) stays confirmed: its category is clear and its hypothesis names the mechanism. Confirmation now depends more on the deterministic classifier, so classifier mistakes can also block or allow confirmations.
- **Detection results are not meaningful.** The negative scenarios are easy to separate, so the perfect detection scores tell you little.
- **Behaviour change in the dashboard:** the default simulated failure (generic HTTP 500 on /payments) is now classified as ambiguous `payment_failure` with low confidence. As a result, the simulated remediation engine raises the risk of *Restart payment service* to High, which requires a written justification.

These results come from 46 synthetic scenarios written by the same author as the classification rules. They are not estimates of production accuracy.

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

## Incident analytics

Open the **Analytics** page from the Streamlit sidebar (`pages/2_Analytics.py`). The page reads the SQLite database when it loads: it uses only records that already exist and never writes. Filters sit in one row above the charts: a detection date range (UTC, inclusive), category, severity, service and status. The remediation figures cover only the filtered incidents.

| Section | How it is calculated |
|---|---|
| Summary | Counts by status. **Active** = open and not mitigated (Active, Acknowledged, Investigating). **Mitigated** = status Mitigated. **Resolved** = closed by an engineer. **Closed** = Resolved + Recovered (auto-closed after errors stopped). |
| Trend | Incidents detected per day, by `created_at`, broken down by severity. Incidents closed per day, by the resolution or recovery date of incidents that are currently closed. Days with no incidents show as zero. Weekly buckets (starting Monday) are used automatically when the range exceeds 90 days, or can be chosen. |
| Distribution | Counts by technical category and by severity, plus a category × severity table. |
| Most affected services | Incidents per service, plus detection cycles (`occurrence_count`), closed incidents and distinct categories. |
| Recurrence | **Repeat detections:** detection cycles merged into an already-open incident. **Recurring fingerprints:** a `service\|category` that has 2+ incident records, meaning the problem came back after closing. **Reopened:** incidents with a `reopened` timeline event. |
| Correlation | Correlation groups with 2+ incidents, and how often category pairs occur together in those groups. |
| **MTTD** | Mean of `created_at − first_seen`: the first logged error in the detection evidence to the incident record. It includes the monitor's polling delay, because monitoring runs when the dashboard refreshes. It cannot see failures that began before the first logged error. |
| **MTTA** | Mean of `acknowledged_at − created_at`, over acknowledged incidents. |
| **MTTR** | Mean of `resolved_at − created_at`, over incidents currently **Resolved**. A reopened incident counts from first detection to its latest resolution. |
| Mean time to auto-recovery | Mean of `recovered_at − created_at`, over **Recovered** incidents. This is kept separate from MTTR because no human resolved them. |
| Remediation rates | **Approval rate:** approved ÷ (approved + rejected). **Execution rate:** executed ÷ approved. **Execution success:** non-failed executions ÷ executions. **Verification success:** verified ÷ (verified + not recovered); pending and inconclusive checks are excluded. Also shown: mean time from approval to execution, a per-action table, and counts of verification attempts. |

Handling of missing or bad data:
- Durations are computed by SQLite's `julianday`, which normalises UTC offsets.
- Records with a missing or unparseable timestamp, or a negative duration, are left out of a metric. The number excluded is shown next to it.
- Each time metric shows its median and sample size alongside the mean, because a single long-running incident can dominate a mean.
- A metric with no valid inputs shows **N/A**, never 0.
- An empty database or a filter with no matches shows a message instead of charts.
- A database that hasn't been migrated to the remediation tables reports remediation as unavailable.

Every aggregate is a `GROUP BY` query over a single filtered subquery. The large evidence column is never read, and only per-incident durations come back to Python (for medians). Each chart has hover tooltips and a table view.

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
- Retrieval relevance is measured only on 21 labelled synthetic scenarios over a small fictional knowledge base (three runbooks, two historical incidents). Category/service filtering depends on hand-written tags; untagged documents are treated as general guidance.
- The evaluation dataset is small (30 scenarios), synthetic, and labelled by the same author who wrote the classification rules and the mock LLM responses, so it can share their blind spots. No live-LLM evaluation results are recorded in this repository.
- Current monitoring is log/rule based. Production metrics, distributed tracing, and external observability integrations are not part of the demonstrated prototype.
- Technical classification uses keyword/field rules. Its confidence value is a transparent heuristic (evidence coverage, margin over the runner-up category, rule strength), not a calibrated probability, and it has not been validated against labelled production incidents.
- The rule kinds (specific, status, generic) and the ambiguity thresholds (0.75 score ratio; 2 lines and 25% for a competing failure mode; more than 50% of lines for overlapping descriptions) are design choices. They were not fitted or validated on real incidents. Wording that no rule covers (for example "exceeded budget") is invisible to the classifier.
- Root-cause confirmation relies on the rule-based classifier. If the classifier is wrong, a correct confirmation can be blocked or an incorrect one allowed. The check that a hypothesis matches the category is lexical and works only at category level.
- For unknown-category incidents, retrieval drops historical incidents but its ranking of runbooks is not improved. Embedding similarity alone does not reliably separate relevant from irrelevant documents in this knowledge base.
- Remediation is simulated end to end. Actions update simulated component state in SQLite; they do not restart the FastAPI process, change configuration or contact any infrastructure, and nothing runs without an engineer's approval. The action catalog, risk levels and category mapping are hand-written for this prototype and have not been validated against real incidents.
- Recovery verification relies on the payment-API log file and a simulated health flag. A "recovered" result means the logs in the observation window met the configured thresholds. It does not prove the action caused the recovery: stopping the failure injection has the same effect.
- Engineer identity is the free-text name typed in the sidebar; there is no authentication or role-based authorisation for approvals.
- Investigation reports are kept only in the Streamlit session and are not persisted.
- Analytics are only as complete as the stored records:
  - Mitigation time isn't reported; MTTD/MTTR reflect the simulated environment and the dashboard's polling, not real service-level performance.
  - Incidents are counted once per record; detection cycles merged into an open incident are reported separately as repeat detections.
  - Date filters use detection time (`created_at`), so "closed" counts only include incidents detected within the selected range.
  - The analytics have not been benchmarked on large databases.
- Latency, throughput, cost, and production reliability have not been benchmarked; no p95 latency or production SLA is claimed.

## Security notes

- Store API credentials in `.env` or your deployment platform's secret manager.
- Do not commit `.env`, local databases, vector-store data, or private logs.
- Use synthetic or sanitized logs when sharing project examples.
- Keep any remediation actions under explicit engineer control. Remediation here is limited to an allowlist of simulated handlers; never wire LLM output to command execution or real infrastructure.

## License

Add a license file before describing this repository as open source. Until then, all rights are reserved by the repository owner.
