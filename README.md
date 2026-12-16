# Agentic Incident Response Copilot

**From a burst of log errors to an evidence-checked investigation and an engineer-approved response.**

LangGraph · RAG with ChromaDB and Sentence Transformers · Groq · FastAPI · Streamlit · SQLite · 556 automated tests

> [!IMPORTANT]
> **This is a portfolio prototype, not a production tool.** It watches a *simulated* payment service, and its remediation changes only *simulated* components. Nothing runs without an engineer's explicit approval.

![Dashboard showing a detected database failure, incident counts, the incident list and the selected incident](docs/images/dashboard.png)

[Demo](#demo) · [Overview](#project-overview) · [Capabilities](#key-capabilities) · [Architecture](#architecture) · [Screenshots](#application-screenshots) · [Testing and evaluation](#testing-and-evaluation) · [Setup](#installation-and-setup) · [Deployment](#deployment) · [Limitations and security](#limitations-and-security)

## Demo

<!-- Demo video: replace the sentence below with the public link once the 88.5-second video is hosted. -->
An 88.5-second walkthrough has been recorded, but it is not linked here yet. It follows this path, which you can repeat on your own machine:

1. Open the workspace, which reads logs from the simulated payment API.
2. Inject database timeouts with `python traffic_simulator.py --scenario db_timeout`.
3. Click **Check logs now**. Rules, not the LLM, detect the error burst and open an incident.
4. Acknowledge the incident, then run the AI investigation.
5. Read the report, which opens by saying the root cause is **not confirmed**, and follow its citations back to log lines and runbooks.
6. Try to approve the simulated fix without confirming the review: it is refused. Confirm, and the approval is recorded.

The video stops there and does not execute the action. To go on to execution and recovery checks, see [Simulated remediation](#simulated-remediation).

## Project overview

**The problem.** When a service starts failing, an engineer has to spot the pattern, find the right runbook, recall similar incidents and choose a safe next step, all under time pressure. An LLM can speed up the reading, but it can also state a wrong cause confidently or cite evidence that does not exist.

**What the copilot does.** It detects failures in service logs with fixed rules, stores each one as an incident, retrieves relevant runbooks and past incidents, and asks an LLM for possible causes. Code then checks the LLM's citations before an engineer sees the report. If a predefined action fits the failure category, an engineer can approve, run and verify it against simulated components.

**Why evidence and approval come first.**

- **A plausible answer is not proof.** Every fact and hypothesis must point to a log line, runbook or past incident. Claims without support are set aside, and weakly supported hypotheses have their confidence capped.
- **Uncertainty is shown, not hidden.** The report says whether the root cause is confirmed before it lists any hypothesis. Similar past incidents count as context, never as proof.
- **The LLM has no control over actions.** It cannot choose, approve or run one. Actions come from a fixed allowlist, and a named engineer approves each one.

## Key capabilities

| Capability | How it works |
|---|---|
| **Multi-signal detection** | Rules look for error bursts, latency breaches and high error rates. All thresholds are configurable. |
| **Deterministic classification** | Weighted rules assign one of eight failure categories or `unknown`, with severity, supporting log lines and an ambiguity flag. |
| **LangGraph investigation** | Four steps run in order: classify, retrieve, investigate, verify. |
| **Retrieval (RAG)** | Sentence Transformers embeddings in ChromaDB, filtered by failure category and service. Every result has a citation id. |
| **Structured LLM reports** | A Groq-hosted model returns JSON with facts, hypotheses, missing evidence and suggested checks. If it is unavailable, a labelled rule-based report is shown. |
| **Evidence validation** | Code checks citations, caps the confidence of hypotheses that current logs don't support, and withholds root-cause confirmation unless strict conditions are met. |
| **Human-approved remediation** | Allowlisted, simulated actions with separate approve, execute and verify steps. High-risk actions need a written justification. |
| **Recovery check and audit trail** | Recovery is checked against logs written after the action. Each decision and result goes into the incident timeline. |
| **Evaluation and analytics** | Labelled synthetic scenarios measure the pipeline. A separate page calculates MTTD, MTTA, MTTR and trends from stored incidents. |

<details>
<summary><b>Full description of each capability</b></summary>

- **Simulates a payment service:** A FastAPI application exposes payment endpoints and controlled failure scenarios for testing.
- **Generates service traffic:** A traffic simulator sends normal and failing requests so monitoring and investigation can be exercised without a production system.
- **Detects incidents from multiple signals:** A rule-based monitor parses application logs and evaluates three signals: an error burst (by default 3+ errors within 60 seconds, the original rule), a latency breach (repeated requests above a latency threshold), and a failed-request error rate. All thresholds are configurable.
- **Classifies incidents technically:** A deterministic, rule-based classifier assigns a failure category (payment, database, dependency timeout, authentication, rate limiting, application server, network, resource exhaustion, or unknown) with affected service, severity, a heuristic confidence, and the supporting log lines. This is separate from the existing evidence-provenance label (simulated / operational candidate / mixed).
- **Persists, deduplicates and correlates incidents:** Incident records and evidence are stored in SQLite with versioned, backward-compatible migrations. Repeat detections with the same fingerprint (service + technical category) are merged into the open incident. A detection with no error newer than a just-closed incident of the same fingerprint does not reopen it as a duplicate; only newer errors open a recurrence. Incidents on the same service close together in time share a correlation ID.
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
- **Analyses incident history:** An interactive Analytics dashboard calculates its figures from the stored incidents, timeline events and remediation records, showing:
  - total, active, mitigated, resolved and closed incidents;
  - detection and closure trends by day or week, with detections broken down by severity;
  - category and severity distributions, and the most affected services;
  - recurring and reopened incidents, and correlation patterns;
  - mean and median time to detect (MTTD), acknowledge (MTTA), resolve (MTTR) and auto-recover;
  - remediation approval, execution and verification success rates.

  It can be filtered by date, category, severity, service and status. Metrics without the data they need show N/A. See [Incident analytics](#incident-analytics) for the definitions.
- **Displays results:** Streamlit provides the incident dashboard, incident history, manual incident intake, AI investigation report view, and the evaluation and analytics pages.

</details>

## Architecture

![Architecture in three stages. Monitor: payment API, log collection, incident detection, classification. Investigate: classify, retrieve, investigate with an LLM, validate evidence. Respond: human approval, allowlisted remediation, recovery verification, audit trail](docs/images/architecture.png)

**Data flow**

1. **Monitor.** The payment API writes structured logs. The dashboard reads them from the local file, or over HTTP with a bearer token when the two services run separately. Rules detect and classify failures, and incidents are saved in SQLite.
2. **Investigate.** An engineer starts each investigation. LangGraph classifies the incident, retrieves context, calls the LLM and validates the result. The report is kept in the browser session, not in SQLite.
3. **Respond.** The remediation engine recommends actions from the rule-based category, never from the LLM's text. An investigation is therefore useful context but not a requirement. Approval, execution and verification are separate steps, each saved to the database.

Monitoring runs inside the main dashboard page, each time that page loads or reruns; it is not a separate background process. The evaluation framework runs separately, on its own labelled scenarios rather than on stored incidents.

<details>
<summary><b>Component diagram in text form, including analytics</b></summary>

```text
                  Simulated payment traffic
                            |
                            v
                 FastAPI payment service
      /payments  /health   (token: /demo/failure, /logs)
                            |
                            v
                    Application logs
          (local file, or GET /logs over HTTP)
                            |
                            v
               Rule-based log monitor
       (error burst, latency breach, error rate)
                            |
                            v
                  SQLite incident store
      incidents, timeline events, remediation records
                            |
        +-------------------+--------------------+
        |                   |                    |
        v                   v                    v
 LangGraph            Remediation engine    Analytics
 investigation        (simulated only)      (SQL aggregates)
 1. Classify          1. Recommend          - counts, trends
 2. Retrieve          2. Engineer approves  - distributions
    (ChromaDB RAG)    3. Execute            - recurrence
 3. Investigate       4. Verify recovery    - MTTD, MTTA, MTTR
    (Groq LLM)                              - remediation rates
 4. Verify report     Each step is saved
                      back to SQLite
        |                   |                    |
        +-------------------+--------------------+
                            |
                            v
                   Streamlit dashboard
     Main page (incidents, reports, remediation)
        Analytics page        Evaluation page
```

</details>

### LangGraph investigation stages

1. **Classify** — applies the deterministic provenance classifier (checks for the `reason=simulated_failure` marker) and the rule-based technical classifier. The technical category is added to the retrieval query and LLM input, and is attached to the report by code rather than by the model.
2. **Retrieve** — builds a focused query (incident title and service, technical category and its description, symptoms, and de-duplicated log messages with timestamps, request ids, UUIDs and amounts removed), then retrieves runbook and historical-incident chunks filtered and ranked by category and service. Retrieval failures, including an unreadable ChromaDB store, are recorded as limitations instead of aborting the investigation; the rest of the dashboard keeps working.
3. **Investigate** — sends the incident, classifications, citation-labelled log lines and retrieved context to the configured Groq model, with a per-request timeout and retries, and parses its JSON response. Only the most recent `IRC_LLM_MAX_LOG_LINES` stored log lines (default 20) are investigated, because long-running incidents accumulate up to 50 lines and a 50-line request exceeded Groq's on-demand token limit for `openai/gpt-oss-20b` during testing (HTTP 413). The report states how many lines were left out. Groq's server-side `json_validate_failed` response is retried like any other malformed JSON.
4. **Verify** — checks required report fields and data types, then grounds the report:
   - observed facts must cite valid evidence ids (a transparent word-overlap match against log lines is the fallback); facts without support move to `unsupported_claims`;
   - each AI hypothesis is labelled `log_supported`, `context_only` or `unsupported`; hypotheses not supported by current logs have their confidence capped at Low, and invented citation ids are reported;
   - root-cause confirmation is withheld unless a High-confidence hypothesis cites current-log evidence, no historical incident was retrieved, the rule-based category is known, unambiguous and at least medium confidence, and the hypothesis names a mechanism of that category;
   - missing evidence (per technical category, plus what the AI lists) and system-detected limitations are listed explicitly;
   - deterministic classifications, rule-based candidate causes and attributed evidence sources are attached by code, not by the model.

Historical incidents and runbooks are context for an investigation; they are not proof of the current incident's root cause. Findings are presented for human review. Investigation output never triggers remediation: the remediation engine below selects actions from its own allowlist and runs nothing without engineer approval.

## Application screenshots

All screenshots come from the running application, using a temporary database and failures injected by the traffic simulator. The reports shown are unedited live responses from the LLM.

**Incident list and detail.** The selected incident stays open while new ones arrive.

![Incident list beside the selected incident, with its details and stored log evidence](docs/images/incident-list-and-detail.png)

| Investigation report | Hypotheses and uncertainty |
|---|---|
| ![Investigation report starting with the notice that the root cause is not confirmed](docs/images/investigation-report.png) | ![Two AI hypotheses, one with High and one with Low confidence, each with cited evidence](docs/images/hypotheses-and-uncertainty.png) |
| Opens with the root-cause assessment, then cites evidence for each hypothesis. | From a separate simulated incident. The second hypothesis has Low confidence and lists what evidence is missing. |

**RAG evidence explorer.** Each retrieved source appears with its relevance score and the claims that cite it.

![Evidence explorer showing a runbook excerpt and a past incident marked as context only](docs/images/evidence-explorer.png)

**Human approval workflow**

| 1. Refused without a confirmed review | 2. Approved, waiting for a separate execute click |
|---|---|
| ![Approval form with an error saying explicit confirmation is required](docs/images/approval-refused.png) | ![Approved remediation with Execute simulated action and Cancel approval buttons](docs/images/approval-granted.png) |

**3. Executed against a simulated component, then verified from the logs**

![Remediation history showing all four steps complete and the recovery checks that passed](docs/images/recovery-verified.png)

## Technology stack

| Area | Technologies |
|---|---|
| Language | Python 3.11 |
| API and service simulation | FastAPI, Uvicorn |
| Dashboard and charts | Streamlit, Altair, pandas |
| Workflow orchestration | LangGraph |
| LLM inference | Groq API |
| Retrieval and embeddings | ChromaDB, Sentence Transformers (`all-MiniLM-L6-v2`) |
| Persistence | SQLite |
| Testing | Pytest |
| Packaging | Docker (one image for the dashboard and the payment API) |
| Configuration | `python-dotenv`, environment variables |

<details>
<summary><b>Repository layout</b></summary>

```text
Agentic-incident-response-copilot/
├── app.py                         # Streamlit main page: monitoring, incidents, investigation
├── report_view.py                 # Investigation report and evidence explorer
├── remediation_view.py            # Dashboard remediation panel (approve/execute/verify)
├── ui_theme.py                    # Shared styling, navigation and safe text helpers
├── operator_auth_view.py          # Private-dashboard gate, viewer/operator sign-in, secrets bridge
├── payment_api.py                 # Simulated payment-service API (token-protected /logs, /demo/failure)
├── traffic_simulator.py           # Generates normal and failure traffic
├── rebuild_knowledge_base.py      # Rebuilds the local ChromaDB knowledge base
├── run_evaluation.py              # Runs the evaluation and exports JSON/CSV
├── pages/
│   ├── 1_Evaluation.py            # Evaluation dashboard page
│   └── 2_Analytics.py             # Incident analytics dashboard page (filters, charts, metrics)
├── .streamlit/config.toml         # Theme (colours, fonts); secrets.toml is git-ignored
├── static/fonts/                  # Inter and JetBrains Mono with licences (served without sign-in)
├── docs/images/                   # README screenshots and architecture diagram
├── requirements.txt               # Direct dependencies, pinned to tested versions (CPU-only torch on Linux)
├── Dockerfile                     # One image for the dashboard and the payment API
├── .dockerignore                  # Keeps .env, local data and the venv out of the image
├── CLAUDE.md                      # Architecture and conventions for AI coding assistants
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
│   ├── analytics.py               # Incident metrics, trends and filters (SQLite queries)
│   ├── evaluation_dataset.py      # Loads/validates the labelled evaluation scenarios
│   ├── evaluation_metrics.py      # Precision/recall/F1, confusion matrix, P@K/R@K, MRR
│   ├── evaluation_runner.py       # Runs rule-based and LLM evaluations, exports results
│   ├── grounding.py               # Evidence grounding and root-cause verification
│   ├── remediation_catalog.py     # Allowlist of simulated remediation actions
│   ├── remediation_engine.py      # Recommendations, approval, execution, verification
│   ├── simulated_environment.py   # Simulated components the actions operate on
│   ├── vector_store.py            # ChromaDB and embedding operations
│   ├── document_processor.py      # Knowledge chunking, front matter and section metadata
│   ├── log_parser.py              # Keyword log triage for manual intake
│   ├── sample_data.py             # Loads the bundled sample log
│   ├── monitor.py                 # Reads logs (file or authenticated HTTP) and invokes detection
│   ├── security.py                # API token, viewer/operator passwords, URL-safety helpers
│   ├── log_files.py               # Log location, bounded rotation, rotation-aware tailing
│   ├── schemas.py                 # Typed incident data model
│   └── config.py                  # Detection, remediation and model settings
├── data/
│   ├── logs/                      # Simulated service logs
│   ├── runbooks/                  # Operational guidance documents
│   ├── incidents/                 # Historical incident examples
│   ├── evaluation/                # Labelled scenarios, mock LLM responses, results/ (generated)
│   ├── chroma_db/                 # Generated vector database (local)
│   └── incidents.db               # Generated SQLite database (local)
└── tests/                         # Unit, integration, failure-path and dashboard tests
```

Paths marked as generated are created locally and are not in Git. The source modules and test files in the repository are the definitive reference for the current implementation.

</details>

## Testing and evaluation

These answer different questions, so read them separately:

| Check | Uses a real LLM? | What it tells you |
|---|---|---|
| **Automated tests** | No, Groq is always mocked | The code behaves as specified. **All 556 tests passed** at the redesign checkpoint (commit `7c3f086`, Windows, Python 3.11). |
| **Rule-based evaluation** | No | How detection, classification and retrieval behave on **synthetic**, hand-labelled scenarios. |
| **Offline LLM evaluation** (default) | No, uses hand-written **mock responses** | Whether parsing, citation checks and scoring work. It says nothing about model quality. |
| **Live LLM evaluation** (opt-in) | Yes, Groq | How the configured model performs on the same scenarios. Results vary, and **none are recorded in this repository**. |

> [!WARNING]
> **Evaluation scores are not production accuracy.** All 46 scenarios are synthetic and were written by the author of the classification rules. Perfect detection scores mostly show that the negative scenarios are easy to separate.

![Evaluation page with notices above the scores saying that scenarios are synthetic and LLM responses are mocks](docs/images/evaluation.png)

### Run the tests

From the project root, with the virtual environment active:

```powershell
python -m pytest -v
```

Groq is always mocked, so no API key is needed. Some retrieval tests query the local ChromaDB index, so build the knowledge base first.

<details>
<summary><b>What the test suite covers</b></summary>

The suite covers document processing, evidence retrieval, provenance and technical classification, multi-signal detection, schema migrations, incident deduplication and lifecycle, the simulated payment API, monitoring, LangGraph nodes, graph integration, Groq/report failure handling, evidence grounding and root-cause verification, metadata-aware retrieval, LLM retries/timeouts and the deterministic fallback, the remediation workflow (recommendations, approval rules, guarded execution, recovery verification, audit trail, and static checks that the remediation code cannot run commands or open network connections), regression tests for the four evaluation findings, the evaluation framework (metric functions with hand-computed expectations, dataset validation, runner sections, export and the evaluation page), incident analytics (every metric checked against hand-computed values, all filters, empty and incomplete data, time-zone handling, and the analytics page), headless Streamlit smoke tests including report rendering and the approve/execute/verify flow, and deployment hardening (API-token checks on `/logs` and `/demo/failure`, bounded log tailing, HTTP log retrieval over a real local uvicorn server including redirect and token-leak checks, knowledge-base auto-initialisation against a temporary ChromaDB store, operator sign-in gating every dashboard control, private-dashboard and viewer access on every page, Streamlit-secrets handling, and log rotation including reading across rotated files and failed rotations on Windows).

</details>

### Run the evaluation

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

**Held-out set.** `data/evaluation/holdout_scenarios.json` holds 16 more scenarios: 14 incidents (4 ambiguous) and 2 with no incident. They use different wording and failure mixes. They were written and labelled *before* the reliability fixes below and were never used to design them, so they check whether the fixes generalise. No mock LLM responses exist for them, so evaluate them with `--llm skip`.

**Rule-based section** (no LLM):
- **Detection:** precision, recall, F1 and accuracy of multi-signal detection, using the default thresholds and no lookback filter.
- **Classification:** accuracy (strict, unambiguous-only and lenient), per-category precision, recall and F1, macro averages, a confusion matrix over all nine labels, accuracy by confidence level, and precision and recall of the ambiguity flag.
- **Retrieval:** document-level Precision@K, Recall@K, hit rate and MRR, in two variants. `pipeline` filters by the classifier's predicted category, as the application does. `oracle_category` filters by the labelled category, to separate retrieval quality from classification errors. Precision@K divides by K, so with one or two relevant documents per scenario it is capped below 1 for larger K. Two noise measures cover incidents where little or nothing is relevant: documents (and historical incidents) returned when no document is relevant, and irrelevant documents returned for incidents classified as `unknown`.

**LLM section:**
- **Offline mode** (`offline_mock`, the default) sends hand-written responses from `mock_llm_responses.json` through the application's own parser and the grounding and verification code. Some responses contain deliberate defects (invented citations, unsupported facts, wrong or context-only hypotheses, unwarranted root-cause confirmations, malformed JSON), each listed in the file. These metrics test the pipeline and the scoring code. **They say nothing about any model's quality.**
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
- **A new false positive:** S06 (calls that "exceeded 3000ms budget" with HTTP 503) is now flagged ambiguous, although it is labelled unambiguous. None of the rules describe that wording, so the classifier only sees a 503. No rule was added for that wording, because it would only fit this dataset.
- **One cause is still confirmed.** S16 (out of memory) stays confirmed: its category is clear and its hypothesis names the mechanism. Confirmation now depends more on the deterministic classifier, so classifier mistakes can also block or allow confirmations.
- **Detection results are not meaningful.** The negative scenarios are easy to separate, so the perfect detection scores tell you little.
- **Behaviour change in the dashboard:** the default simulated failure (generic HTTP 500 on /payments) is now classified as ambiguous `payment_failure` with low confidence. As a result, the simulated remediation engine raises the risk of *Restart payment service* to High, which requires a written justification.

These results come from 46 synthetic scenarios written by the same author as the classification rules. They are not estimates of production accuracy.

## Installation and setup

### Requirements

- Python 3.11 recommended
- Windows (developed and tested on Windows 11). On Linux, the dashboard and the payment API have run together from the Docker image (Python 3.11, CPU-only PyTorch), but that image was built before the interface redesign and has not been rebuilt since. The test suite has only been run on Windows, and macOS has not been tested
- A Groq API key for live LLM investigations
- Internet access for the first download of the embedding model and for Groq API requests

`requirements.txt` lists only the packages the project uses directly, pinned to the versions the test suite was last run with: LangGraph, Groq, ChromaDB, Sentence Transformers, FastAPI, Pydantic, Uvicorn, Streamlit, Altair, pandas, `python-dotenv`, and Pytest and HTTPX for the tests. Their own dependencies are installed automatically and are not pinned, with one exception.

That exception is PyTorch: on Linux x86_64 (Python 3.11/3.12) it installs the CPU-only build directly from `download.pytorch.org`, which avoids several GB of unused CUDA libraries; elsewhere it installs `torch==2.15.0` from PyPI. See [Dependencies and CPU-only PyTorch](#dependencies-and-cpu-only-pytorch).

### Setup on Windows PowerShell

Clone the repository, then create the environment from the project root:

```powershell
git clone https://github.com/ramya63822/Agentic-incident-response-copilot.git
cd Agentic-incident-response-copilot

python -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

If PowerShell blocks virtual-environment activation, call the environment's Python directly, replacing `python` with `.\.venv\Scripts\python.exe` in the commands in this README. For example:

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

#### Configure the Groq API

Create a `.env` file in the project root and add:

```dotenv
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-20b
```

`GROQ_MODEL` is optional; the investigation module defaults to `openai/gpt-oss-20b` when it is not set. Without a key, the dashboard still works and investigations show a clearly labelled rule-based report instead. Keep `.env` private and do not commit API keys to Git.

No sign-in is needed for local development: with no passwords set, anyone who can open the local page can use every control. Streamlit listens on all network interfaces by default, so on a shared network add `--server.address=127.0.0.1` to the `streamlit run` command, or set the passwords described under [Access control](#access-control-and-a-private-demo).

#### Detection, LLM and remediation settings (optional)

Settings are read from environment variables (or `.env`). The detection defaults keep the original rule of 3 errors within 60 seconds.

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
| `IRC_LLM_MAX_LOG_LINES` | 20 | Most recent stored log lines sent to the LLM and grounded (older lines are reported as omitted) |
| `IRC_REMEDIATION_APPROVAL_TTL_SECONDS` | 900 | An approval must be executed within this time |
| `IRC_REMEDIATION_COOLDOWN_SECONDS` | 120 | Minimum gap between runs of the same action on the same target |
| `IRC_REMEDIATION_MAX_EXECUTIONS` | 3 | Remediation executions allowed per incident |
| `IRC_VERIFICATION_WINDOW_SECONDS` | 60 | Log observation window before recovery can be confirmed |
| `IRC_VERIFICATION_MIN_SUCCESSES` | 3 | Successful requests required in that window |
| `IRC_VERIFICATION_MAX_ERRORS` | 0 | Errors or slow requests tolerated in that window |
| `IRC_SIMULATE_REMEDIATION_FAILURE` | (empty) | Comma-separated action ids whose simulated run should fail (demo of the failure path) |

#### Build or refresh the knowledge base

The vector index is generated locally and is not in Git. When the ChromaDB collection is empty, the dashboard indexes the knowledge files automatically on its first start (and a search on an empty collection does the same), so a fresh checkout or container works without a manual step. Set `IRC_AUTO_INIT_KNOWLEDGE_BASE=false` to turn this off. Indexing uses stable chunk ids and upserts, so concurrent or repeated initialisation does not create duplicates.

Automatic initialisation never touches a collection that already has data. Run the rebuild yourself after adding or changing runbooks or historical-incident documents:

```powershell
python rebuild_knowledge_base.py
```

The script rebuilds the local ChromaDB collection from the project knowledge files. The first embedding-model load may take longer because the model must be downloaded.

### Run the application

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

Open the local URL printed by Streamlit in your browser. The traffic simulator sends requests to the payment API, which writes them to its log. Each time the main page loads or reruns, the monitor checks the last 60 seconds of that log and records any incident it detects, so refresh the page while traffic is running. Select an incident to review it, run its AI investigation or open its remediation panel. The **Evaluation** and **Analytics** pages are in the sidebar.

The workspace lists incidents beside the selected one, which has five tabs:

- **Overview:** details, stored evidence and engineer actions.
- **Investigation:** the AI report, starting with whether the root cause is confirmed.
- **Evidence:** citation checks, then each log line, runbook and past incident with the claims that cite it.
- **Response:** simulated remediation with separate approve, execute and verify steps.
- **Timeline:** every automatic and human change.

The selected incident stays open when new incidents arrive or its status changes. Use **Check logs now** to run detection again without signing out.

> Run `python -m streamlit` rather than a standalone `streamlit` command if multiple Python installations or virtual environments are present. This helps ensure Streamlit uses the same environment where project dependencies are installed.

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

Open the **Analytics** page from the Streamlit sidebar (`pages/2_Analytics.py`). Its calculations live in `incident_copilot/analytics.py`. Every figure is computed from the SQLite records when the page loads or a filter changes. The page never changes incident or remediation records, and nothing on it is hard-coded.

### Filters

| Filter | Behaviour |
|---|---|
| Date range | Detection date (`created_at`) in UTC, inclusive. Defaults to the full range of stored incidents. |
| Category, severity, service, status | Multi-select, listing only values present in the database. An empty selection means no filter. |
| Trend by | Auto, day or week. Affects only the trend charts. |

Filters combine with AND and apply to every section: remediation figures, for example, cover only the filtered incidents.

### Metric definitions

| Section | How it is calculated |
|---|---|
| Summary | Counts by status. **Active** = open and not mitigated (Active, Acknowledged, Investigating). **Mitigated** = status Mitigated. **Resolved** = closed by an engineer. **Closed** = Resolved + Recovered (auto-closed after errors stopped). |
| Incident trend | Incidents detected per day, by `created_at`, broken down by severity. Incidents closed per day, by the resolution or recovery date of incidents that are currently closed. Days with no incidents show as zero. Weekly buckets (starting Monday) are used automatically when the range exceeds 90 days, or can be chosen. The two dates are independent: the chart extends past the selected range when a selected incident closed later. Closed incidents that cannot be plotted, for example because the closing date is missing, are counted in a note above the chart. |
| Distribution | Counts by technical category and by severity, plus a category × severity table. |
| Most affected services | Incidents per service, plus detection cycles (`occurrence_count`), closed incidents and distinct categories. |
| Recurrence | **Repeat detections:** detection cycles that added new evidence to an already-open incident. **Recurring fingerprints:** a `service\|category` that has 2+ incident records, meaning the problem came back after closing. **Reopened:** incidents with a `reopened` timeline event. |
| Correlation | Groups of 2+ incidents that share a correlation ID (same service, close together in time), and how often category pairs occur together in those groups. |
| **MTTD** | Mean of `created_at − first_seen`: the first logged error in the detection evidence to the incident record. It includes the monitor's polling delay, because monitoring runs when the dashboard refreshes. It cannot see failures that began before the first logged error. |
| **MTTA** | Mean of `acknowledged_at − created_at`, over acknowledged incidents. Moving an unacknowledged incident straight to a later status also records an acknowledgement at that moment. |
| **MTTR** | Mean of `resolved_at − created_at`, over incidents currently **Resolved**. A reopened incident counts from first detection to its latest resolution. |
| Mean time to auto-recovery | Mean of `recovered_at − created_at`, over **Recovered** incidents. This is kept separate from MTTR because no human resolved them. Recovery is recorded when the main page next runs after errors stop, so the time includes any period when the dashboard was closed. |
| Remediation rates | **Approval rate:** approved ÷ (approved + rejected). **Execution rate:** executed ÷ approved. **Execution success:** non-failed executions ÷ executions. **Verification success:** verified ÷ (verified + not recovered); pending and inconclusive checks are excluded. Also shown: mean time from approval to execution, a per-action table, and counts of verification attempts. |

### Missing and invalid data

- Durations are computed by SQLite's `julianday`, which normalises UTC offsets.
- Records with a missing or unparseable timestamp, or a negative duration, are left out of a metric. For MTTD, MTTA, MTTR and auto-recovery, the number excluded is shown next to the metric.
- Each time metric shows its median and sample size alongside the mean, because a single long-running incident can dominate a mean.
- A metric with no valid inputs shows **N/A**, never 0.
- An empty database or a filter with no matches shows a message instead of charts.
- If the remediation tables are missing, remediation is reported as unavailable. If no remediation was decided for the filtered incidents, a message replaces the rates.
- A footer line counts data gaps in the filtered incidents, such as unparseable timestamps and unknown categories.

### Implementation

Counting and grouping are done in SQLite, with filter values passed as query parameters. The large evidence column is never read; only grouped results and individual durations (needed for medians) are returned to Python. Charts are built with Altair and have hover tooltips, and the underlying figures are also available as tables or summary metrics. An expander on the page shows the full metric definitions from the analytics module.

## Simulated remediation

Select an incident in the workspace and open its **Response** tab to see the **Remediation (simulated, approval required)** panel.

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

## Deployment

This section describes how to host the prototype. Nothing in the repository deploys automatically, and the system stays a simulation: remediation only changes simulated component state.

### Services

The project runs as two services built from the same image:

| Service | Start command | Port | Purpose |
|---|---|---|---|
| Dashboard | image default (`python -m streamlit run app.py --server.port=${PORT:-8501} --server.address=0.0.0.0 --server.headless=true`) | `$PORT` or 8501 | Monitoring, incidents, investigation, remediation, evaluation and analytics pages |
| Payment API | `sh -c 'exec python -m uvicorn payment_api:app --host 0.0.0.0 --port ${PORT:-8000}'` | `$PORT` or 8000 | Simulated payment service that writes the log |

The two services do not share a file system, so the dashboard reads the API's log through the authenticated `GET /logs` endpoint. Set `IRC_PAYMENT_LOG_URL` on the dashboard and the same `IRC_API_TOKEN` on both services. Without `IRC_PAYMENT_LOG_URL`, the dashboard reads the local log file as in local development.

Traffic still has to be generated, for example from your own machine:

```powershell
$env:IRC_PAYMENT_API_URL = "https://<payment-api-host>/payments"
$env:IRC_API_TOKEN = "<the API token>"    # needed with IRC_PAYMENTS_REQUIRE_TOKEN=true
python traffic_simulator.py --scenario db_timeout
```

The simulator sends the token only over HTTPS or to a loopback address.

### Dependencies and CPU-only PyTorch

`requirements.txt` is the only dependency file, for local development, Docker and Streamlit Community Cloud alike. On Linux x86_64 with Python 3.11 or 3.12 it installs the CPU-only PyTorch wheel (`torch 2.15.0+cpu`) from `download.pytorch.org` as a direct URL. On other platforms it installs `torch==2.15.0` from PyPI, whose Windows and macOS wheels are already CPU-only. Direct URLs work with both pip and uv and, unlike `--extra-index-url`, cannot make other packages resolve from the PyTorch index. Keep the three `torch` lines on the same version when upgrading.

### Docker

```bash
docker build -t incident-copilot .
```

The image:

- uses Python 3.11 and installs `requirements.txt`, which gives CPU-only PyTorch with no NVIDIA, CUDA or Triton packages;
- downloads the `all-MiniLM-L6-v2` embedding model at build time, then sets `HF_HUB_OFFLINE=1`;
- runs as user id 10001;
- sets `IRC_DASHBOARD_ACCESS=private` and `IRC_REQUIRE_OPERATOR_AUTH=true`, so the dashboard shows nothing and allows nothing until passwords are configured;
- keeps all runtime state under `/data`.

`.dockerignore` keeps `.env`, `.streamlit/secrets.toml`, the virtual environment and local data out of the image. The knowledge base is indexed on the dashboard's first page load.

Example: run both services locally on one Docker network with a persistent volume. Pass secrets by name so they don't appear on the command line:

```bash
export IRC_API_TOKEN=...  IRC_OPERATOR_PASSWORD=...  IRC_VIEWER_PASSWORD=...  GROQ_API_KEY=...
docker network create irc
docker volume create irc-api-data
docker volume create irc-dashboard-data

docker run -d --name payment-api --network irc -p 127.0.0.1:8000:8000 \
  -v irc-api-data:/data -e IRC_API_TOKEN -e IRC_PAYMENTS_REQUIRE_TOKEN=true \
  incident-copilot sh -c 'exec python -m uvicorn payment_api:app --host 0.0.0.0 --port 8000'

docker run -d --name dashboard --network irc -p 127.0.0.1:8501:8501 \
  -v irc-dashboard-data:/data \
  -e IRC_API_TOKEN -e IRC_OPERATOR_PASSWORD -e IRC_VIEWER_PASSWORD -e GROQ_API_KEY \
  -e IRC_PAYMENT_LOG_URL=http://payment-api:8000/logs -e IRC_ALLOW_INSECURE_LOG_URL=true \
  incident-copilot
```

<details>
<summary>The same commands in Windows PowerShell</summary>

```powershell
$env:IRC_API_TOKEN = "..."; $env:IRC_OPERATOR_PASSWORD = "..."; $env:IRC_VIEWER_PASSWORD = "..."; $env:GROQ_API_KEY = "..."
docker network create irc
docker volume create irc-api-data
docker volume create irc-dashboard-data

docker run -d --name payment-api --network irc -p 127.0.0.1:8000:8000 `
  -v irc-api-data:/data -e IRC_API_TOKEN -e IRC_PAYMENTS_REQUIRE_TOKEN=true `
  incident-copilot sh -c 'exec python -m uvicorn payment_api:app --host 0.0.0.0 --port 8000'

docker run -d --name dashboard --network irc -p 127.0.0.1:8501:8501 `
  -v irc-dashboard-data:/data `
  -e IRC_API_TOKEN -e IRC_OPERATOR_PASSWORD -e IRC_VIEWER_PASSWORD -e GROQ_API_KEY `
  -e IRC_PAYMENT_LOG_URL=http://payment-api:8000/logs -e IRC_ALLOW_INSECURE_LOG_URL=true `
  incident-copilot
```

</details>

Open `http://127.0.0.1:8501` and sign in with the operator password. Both ports are published on `127.0.0.1` only, so other machines cannot reach them. Because `IRC_PAYMENTS_REQUIRE_TOKEN=true`, set `IRC_API_TOKEN` in the terminal that runs `traffic_simulator.py` as well.

`IRC_ALLOW_INSECURE_LOG_URL=true` is only acceptable here because the traffic stays on a private Docker network. Over the internet, use an `https://` URL.

### Environment variables

Secrets go in the platform's secret store, never in the image or in Git.

| Variable | Service | Required | Meaning |
|---|---|---|---|
| `IRC_API_TOKEN` | both | yes | Shared token, at least 16 characters (e.g. `python -c "import secrets; print(secrets.token_urlsafe(32))"`). The API requires it on `GET /logs` and `POST /demo/failure`, sent as `Authorization: Bearer <token>` or `X-API-Key: <token>`. Without it those endpoints return 503 |
| `IRC_PAYMENTS_REQUIRE_TOKEN` | API | recommended | `true` also requires the token on `POST /payments`, so anonymous requests cannot write logs or raise incidents. Default `false` |
| `IRC_LOGS_MAX_LINES` | API | no | Largest `lines=` accepted by `GET /logs`. Default 5000; a request without `lines=` returns 1000 |
| `IRC_LOGS_MAX_BYTES` | API | no | Most bytes read from the end of the logs per request. Default 2 MiB; older lines are cut and `X-Log-Truncated: true` is set |
| `IRC_LOG_DIR` | API, dashboard (local-file mode) | no | Directory of `payment_api.log`. Default `data/logs`; `/data/logs` in the image |
| `IRC_LOG_ROTATE_BYTES` | API | no | Rotate the log at this size. Default 5 MiB; `0` disables rotation |
| `IRC_LOG_BACKUP_COUNT` | API | no | Rotated files kept (`payment_api.log.1` … `.N`). Default 3 |
| `IRC_SIMULATED_LATENCY_SECONDS` | API | no | Delay of the `latency_spike` scenario. Default 1.5 |
| `IRC_PAYMENT_LOG_URL` | dashboard | yes, when the API runs separately | Full URL of the API's log endpoint, e.g. `https://<payment-api-host>/logs`, optionally with `?lines=2000`. Must not contain credentials |
| `IRC_ALLOW_INSECURE_LOG_URL` | dashboard | no | `true` allows plain `http://` to a non-loopback host. For a private network between services only. Default `false` |
| `IRC_PAYMENT_LOG_TIMEOUT_SECONDS` | dashboard | no | Timeout for each log request. Default 5 |
| `IRC_PAYMENT_LOG_MAX_BYTES` | dashboard | no | Largest log response accepted. Default 4 MiB |
| `IRC_MONITOR_MAX_LOG_LINES` / `IRC_MONITOR_MAX_LOG_BYTES` | dashboard (local-file mode) | no | Most recent lines/bytes read from the local log and its rotated files. Defaults 20000 / 8 MiB |
| `IRC_DASHBOARD_ACCESS` | dashboard | yes | `private`: every page (main, Evaluation, Analytics) needs a viewer or operator sign-in. `public`: anyone can view read-only. Unset means `public`, for local development; any other value counts as `private`. The image sets `private` |
| `IRC_VIEWER_PASSWORD` | dashboard | optional | Read-only sign-in, at least 12 characters, for reviewers of a private dashboard |
| `IRC_OPERATOR_PASSWORD` | dashboard | yes | Sign-in, at least 12 characters, required to change incidents, run AI investigations, approve, execute or verify simulated remediation, and run the evaluation. Also grants viewing. Changing a password signs out the sessions that used it |
| `IRC_REQUIRE_OPERATOR_AUTH` | dashboard | set by the image | `true` disables all controls when no valid operator password is configured (fail closed) |
| `GROQ_API_KEY` | dashboard | for AI investigations | Without it, investigations show the deterministic fallback report |
| `GROQ_MODEL` | dashboard | no | Default `openai/gpt-oss-20b` |
| `IRC_AUTO_INIT_KNOWLEDGE_BASE` | dashboard | no | Index the knowledge files when the vector store is empty. Default `true` |
| `IRC_DB_PATH` | dashboard | no | SQLite file. Default `data/incidents.db`; `/data/incidents.db` in the image |
| `IRC_CHROMA_DIR` | dashboard | no | ChromaDB directory. Default `data/chroma_db`; `/data/chroma_db` in the image |
| `IRC_EVALUATION_RESULTS_DIR` | dashboard | no | Evaluation output. `/data/evaluation-results` in the image |
| `PORT` | both | set by most platforms | Listening port |

All other `IRC_*` settings in [Detection, LLM and remediation settings](#detection-llm-and-remediation-settings-optional) work unchanged.

### Access control and a private demo

Who can see and do what:

| Visitor | `IRC_DASHBOARD_ACCESS=public` | `IRC_DASHBOARD_ACCESS=private` |
|---|---|---|
| Anonymous | Sees incidents, evidence, remediation history, analytics and evaluation results. No controls | Sees only a sign-in form. Monitoring doesn't run for anonymous visits |
| Viewer password | — | Reads everything; no controls |
| Operator password | Reads everything; uses all controls | Reads everything; uses all controls |

AI investigation reports are kept per browser session and are never shared between visitors. The payment API's sensitive endpoints need `IRC_API_TOKEN` in every mode.

Recommended private-demo configuration:

1. Set `IRC_DASHBOARD_ACCESS=private`, a long random `IRC_OPERATOR_PASSWORD` that you keep to yourself, and optionally an `IRC_VIEWER_PASSWORD` to share with reviewers.
2. On the API, set `IRC_API_TOKEN` and `IRC_PAYMENTS_REQUIRE_TOKEN=true`. Serve both services over HTTPS.
3. Use a Groq key with a low spend limit. Only operators can trigger LLM calls.
4. Where the platform offers it, also restrict access at the platform level. On Streamlit Community Cloud, a private app with a viewer allow-list adds Google or email sign-in in front of the app's own sign-in.
5. Share only the viewer password. Rotate either password by changing the variable and restarting; affected sessions are signed out.

These are shared passwords, not user accounts: the engineer name in the timeline is still typed in, and the attempt limit (5 failures, then a 60-second wait) applies per browser session only.

### Data persistence

Runtime state and what a restart or redeploy without persistent storage loses:

| Data | Path (local / image) | Lost without a volume? | Impact |
|---|---|---|---|
| Incidents, timelines, notes, assignments, remediation records and verifications, simulated component state | `data/incidents.db` / `/data/incidents.db` (`IRC_DB_PATH`) | **Yes** | Incident history, analytics and audit trail start empty |
| Payment log and its rotated files | `data/logs/` / `/data/logs` (`IRC_LOG_DIR`) | **Yes** (API service) | Detection only needs the recent window, so the practical loss is the log history |
| Knowledge-base index | `data/chroma_db/` / `/data/chroma_db` (`IRC_CHROMA_DIR`) | Yes, but rebuilt | Re-indexed automatically on the next first page load (a few seconds) |
| Evaluation results | `data/evaluation/results/` / `/data/evaluation-results` | **Yes** | Run the evaluation again |
| Investigation reports | browser session | Always | Lost on reload, as locally |
| Runbooks, historical incidents, evaluation datasets, embedding model | inside the image | No | Part of the code |

To keep state:

- mount one persistent volume at **`/data`** on each service, writable by user id 10001;
- do **not** mount over `/app/data`, which would hide the bundled runbooks, historical incidents and evaluation datasets;
- run one dashboard instance only: SQLite does not support writers on several machines, and nothing migrates or merges databases between volumes;
- note that existing local data (`data/incidents.db`) is not copied into the image or a volume, so a deployment starts with an empty database.

Log retention is bounded: the API rotates `payment_api.log` at `IRC_LOG_ROTATE_BYTES` (5 MiB) and keeps `IRC_LOG_BACKUP_COUNT` (3) older files, about 20 MiB in total. `GET /logs` and the dashboard's local-file reader continue into the rotated files, so detection right after a rotation still sees the whole recent window. On Windows, a rotation that fails because another process has the file open is retried on a later write, and no record is lost.

### Hosting configuration

- **Health checks:** API `GET /health`; dashboard `GET /_stcore/health`.
- **HTTPS:** terminate TLS at the platform. The dashboard sends the API token only over `https://`, to loopback, or with `IRC_ALLOW_INSECURE_LOG_URL=true`, and it doesn't follow redirects, so `IRC_PAYMENT_LOG_URL` must be the final URL.
- **WebSockets:** Streamlit needs WebSocket support. Run exactly **one** dashboard instance (see Data persistence).
- **Resources:** the image is about 3.3 GB, and a running dashboard container used about 490 MiB of memory in one local reading (not a load test). Container memory for the payment API has not been measured.
- **Monitoring cadence:** detection runs only when a signed-in user loads or refreshes the main page. Nothing watches the logs in the background.

### Streamlit Community Cloud

Community Cloud runs only the Streamlit dashboard, so the payment API must be hosted elsewhere and reached through `IRC_PAYMENT_LOG_URL` over HTTPS. Per the [Community Cloud docs](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/app-dependencies):

- **Dependencies:** it installs the first dependency file it finds, in the entrypoint's directory and then the repository root, in the order `uv.lock`, `Pipfile`, `environment.yml`, `requirements.txt`, `pyproject.toml`. It tries `requirements.txt` with uv first and falls back to pip. A file with any other name is not used, which is why the CPU-only torch pin lives in `requirements.txt`. Don't add a `pyproject.toml` or `uv.lock` to the repository root without moving the pin there.
- **Python version:** the default is 3.12. Choose **3.11** (the tested version) under *Advanced settings* when deploying. The version cannot be changed later without deleting and redeploying the app. Both 3.11 and 3.12 get the CPU-only wheel; other versions would fall back to the PyPI torch build with CUDA.
- **Secrets:** paste them into the *Secrets* field as root-level TOML keys (`IRC_OPERATOR_PASSWORD = "..."`). Every page copies root-level secrets into environment variables that are not already set, because the code reads `os.getenv`. Never commit `.streamlit/secrets.toml`; it is git- and docker-ignored.
- **Storage:** the docs don't promise a persistent file system, so treat the database as lost on every reboot or redeploy. Apps also sleep after 12 hours without traffic.
- **Resources:** documented limits (as of February 2024) are 690 MB–2.7 GB of memory and up to 2 CPUs.
- **Visibility:** an app from a public repository is public. Keep `IRC_DASHBOARD_ACCESS=private`, or deploy from a private repository and use the viewer allow-list. Only one private app is allowed per workspace.

## Limitations and security

### Key points

- **Simulated environment.** The payment service, its failures, the knowledge base and all remediation targets are simulated. The project has not been connected to or validated on a production system.
- **Polling, not background monitoring.** Detection runs only when the main dashboard page loads or reruns. If nobody has it open, nothing is watched, and failures outside the lookback window (60 seconds by default) are missed.
- **A person approves every action.** Remediation is never automatic. Running an action updates a simulated component's state in SQLite; it does not restart a service, run a command or contact infrastructure.
- **AI output needs review.** Checks confirm that cited evidence exists, not that the model interpreted it correctly.
- **Basic access control.** Sign-in uses shared passwords, not user accounts. Without passwords, local development mode leaves every control open.

### Detailed limitations

- The payment API and traffic are simulated; this is not connected to a production monitoring environment.
- The knowledge base contains project runbooks and historical examples. Retrieved historical incidents provide context, not proof.
- LLM output can be incomplete or incorrect. Grounding checks that cited evidence exists and that facts relate to log lines; it does not prove that a statement correctly interprets that evidence. The word-overlap fallback can accept loosely related statements or reject correct paraphrases.
- Retrieval relevance is measured only on 34 labelled synthetic scenarios (21 development, 13 held-out) over a small fictional knowledge base (three runbooks, two historical incidents). Category/service filtering depends on hand-written tags; untagged documents are treated as general guidance.
- The evaluation datasets are small (30 development and 16 held-out scenarios), synthetic, and labelled by the same author who wrote the classification rules and the mock LLM responses, so they can share the same blind spots. No live-LLM evaluation results are recorded in this repository.
- Current monitoring is log/rule based and runs only while the main dashboard page is being loaded or refreshed. Failures that fall outside the lookback window between refreshes are missed. Production metrics, distributed tracing, and external observability integrations are not part of the demonstrated prototype.
- Technical classification uses keyword/field rules. Its confidence value is a transparent heuristic (evidence coverage, margin over the runner-up category, rule strength), not a calibrated probability, and it has not been validated against labelled production incidents.
- The rule kinds (specific, status, generic) and the ambiguity thresholds (0.75 score ratio; 2 lines and 25% for a competing failure mode; more than 50% of lines for overlapping descriptions) are design choices. They were not fitted or validated on real incidents. Wording that no rule covers (for example "exceeded budget") is invisible to the classifier.
- Root-cause confirmation relies on the rule-based classifier. If the classifier is wrong, a correct confirmation can be blocked or an incorrect one allowed. The check that a hypothesis matches the category is lexical and works only at category level.
- For unknown-category incidents, retrieval drops historical incidents but its ranking of runbooks is not improved. Embedding similarity alone does not reliably separate relevant from irrelevant documents in this knowledge base.
- Remediation is simulated end to end. Actions update simulated component state in SQLite; they do not restart the FastAPI process, change configuration or contact any infrastructure, and nothing runs without an engineer's approval. The action catalog, risk levels and category mapping are hand-written for this prototype and have not been validated against real incidents.
- Recovery verification relies on the payment-API log file and a simulated health flag. A "recovered" result means the logs in the observation window met the configured thresholds. It does not prove the action caused the recovery: stopping the failure injection has the same effect.
- Access control uses two shared passwords (viewer and operator), not individual accounts or roles. The engineer name recorded in the timeline is still free text typed by whoever signed in, and the sign-in attempt limit is per browser session, so it slows guessing but does not stop an automated attacker. Use long random passwords and, for anything beyond a demo, platform-level authentication.
- With `IRC_DASHBOARD_ACCESS=public` (the default outside Docker), anyone who can reach the dashboard can read incidents, evidence and remediation history.
- Investigation reports are kept only in the Streamlit session and are not persisted.
- Analytics are only as complete as the stored records:
  - Mitigation time isn't reported; MTTD/MTTR reflect the simulated environment and the dashboard's polling, not real service-level performance.
  - Incidents are counted once per record; detection cycles merged into an open incident are reported separately as repeat detections.
  - Date filters use detection time (`created_at`), so "closed" counts only include incidents detected within the selected range.
  - The analytics have not been benchmarked on large databases.
- Investigations analyse only the most recent `IRC_LLM_MAX_LOG_LINES` evidence lines, so an earlier, different failure pattern in a long-running incident can be missed (the report says how many lines were omitted). On Groq's on-demand tier (8000 tokens per minute for `openai/gpt-oss-20b`), two investigations in the same minute can still be rate-limited; the dashboard then shows the deterministic fallback report.
- The Groq SDK retries some failed requests on its own before the configured `IRC_LLM_MAX_ATTEMPTS` apply, so a slow investigation can take longer than `IRC_LLM_TIMEOUT_SECONDS`; live calls of 38–44 seconds were observed with the 30-second default.
- A corrupted SQLite file, or one locked by another process beyond the 10-second busy timeout, stops the main and Analytics pages with Streamlit's error view. Writes are transactional, so no partial records are saved.
- The embedding model is still loaded when the app starts. Unlike a damaged ChromaDB store, a missing model (not cached and not downloadable) is not handled separately; that case has not been tested.
- On narrow windows the Analytics filter boxes truncate selected values.
- Latency, throughput, cost, and production reliability have not been benchmarked; no p95 latency or production SLA is claimed.

### Security notes

- Store API credentials in `.env` or your deployment platform's secret manager.
- `IRC_API_TOKEN`, `IRC_OPERATOR_PASSWORD` and `GROQ_API_KEY` are only read from the environment. They are never written to logs, the database, error messages or the page; the token is only accepted in headers (never in the URL, so it cannot appear in access logs), and the dashboard refuses to send it over plain HTTP to a non-loopback host or to follow redirects.
- Protected endpoints fail closed: without a configured token, `GET /logs` and `POST /demo/failure` return 503.
- Do not commit `.env`, local databases, vector-store data, or private logs.
- Use synthetic or sanitized logs when sharing project examples.
- Keep any remediation actions under explicit engineer control. Remediation here is limited to an allowlist of simulated handlers; never wire LLM output to command execution or real infrastructure.

## License

Add a license file before describing this repository as open source. Until then, all rights are reserved by the repository owner.
