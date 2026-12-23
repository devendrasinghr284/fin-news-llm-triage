# LLM-Based Financial News Summarization & Risk Triage (`fin-news-llm-triage`)

An end-to-end, production-grade **Applied GenAI & FinTech Credit Risk Surveillance** pipeline for banks and NBFCs—ingesting financial news, statutory exchange filings, and regulatory headlines, extracting structured counterparty/sector risk intelligence using **Google Gemini (`gemini-2.5-flash`)** or a **deterministic offline baseline**, verifying outputs against **anti-hallucination guardrails**, and routing alerts into SLA-driven analyst triage queues.

**Author:** Devendra Singh Rajawat ([GitHub: `devendrasinghr284`](https://github.com/devendrasinghr284))  
**Practice:** Pinkraj Dev Consultancy Services Pvt. Ltd.  
**License:** [MIT](LICENSE)

---

## 1. End-to-End Process Flowchart

```mermaid
flowchart TD
    A["1. Financial News & Regulatory Feed<br/>(Rating Agencies, Exchange Filings, Regulators, Wire Alerts)"] --> B{"2. Runtime Mode Resolver<br/>(--mode auto / offline / gemini)"}
    B -- "GEMINI_API_KEY Absent or --mode offline" --> C["3A. Deterministic Offline Extractor<br/>(Zero-Dependency Python 3.11+ Rules)"]
    B -- "GEMINI_API_KEY Present" --> D["3B. Google Gemini LLM Engine<br/>(gemini-2.5-flash, JSON Schema, Temp=0.1)"]
    C --> E["4. Structured JSON Extraction<br/>{entity, sector, risk_category, severity, sentiment_score, concise_summary, source_citation}"]
    D --> E
    E --> F{"5. Anti-Hallucination Guardrail Gate<br/>(validate_and_guard_triage)"}
    F -- "FAIL: Invalid JSON / Enum / Ungrounded Quote or Number" --> G["GUARDRAIL_QUARANTINE_MANUAL_REVIEW<br/>SLA: 2 Hours (Analyst Reads Raw Text)"]
    F -- "PASS + HIGH Severity" --> H["IMMEDIATE_CREDIT_DESK_ESCALATION<br/>SLA: 4 Hours (Limit Freeze / RM Call)"]
    F -- "PASS + MEDIUM Severity" --> I["WATCHLIST_ANALYST_REVIEW<br/>SLA: 24 Hours (Watchlist & Covenant Check)"]
    F -- "PASS + LOW Severity" --> J["BAU_MONITORING_LOG<br/>SLA: 72 Hours (Automated Digest Archive)"]
    G --> K["6. Audit-Ready Outputs (data/)<br/>triage_alerts.json · triage_alerts.csv · triage_summary_report.json"]
    H --> K
    I --> K
    J --> K
```

---

## 2. How the LLM Architecture Works in This Project

Rather than calling an LLM with an unconstrained free-text prompt, this pipeline implements a **4-stage production GenAI pattern** designed specifically for regulated financial risk teams:

### A. LLM Execution & Guardrail Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    participant Feed as NewsItem (Headline + Body)
    participant Prompt as Prompt Builder (build_gemini_prompt)
    participant LLM as Google Gemini (gemini-2.5-flash)
    participant Guard as Guardrail Engine (validate_and_guard_triage)
    participant Queue as Analyst Triage Queue

    Feed->>Prompt: Pass untrusted headline & body_text only (no gold labels)
    Prompt->>LLM: Send instructions + TRIAGE_JSON_SCHEMA (temperature=0.1, response_mime_type="application/json")
    LLM-->>Guard: Return raw JSON payload
    Guard->>Guard: 1. Parse JSON & check all 7 required keys
    Guard->>Guard: 2. Enforce severity & risk_category enums + sentiment [-1.0, 1.0]
    Guard->>Guard: 3. Verify verbatim substring source_citation in source text
    Guard->>Guard: 4. Verify entity tokens & numeric claims (INR/%, bps, x) in source text
    alt All Guardrails PASS
        Guard->>Queue: Route to HIGH (4h), MEDIUM (24h), or LOW (72h) queue
    else Any Violation Detected
        Guard->>Queue: Quarantine to MANUAL_REVIEW (2h) with exact violation codes
    end
```

### B. LLM Structured Output Schema (`TRIAGE_JSON_SCHEMA`)

Every LLM response (and offline baseline output) is locked to the following 7-field JSON contract:

| Field | Type / Constraint | Role in Credit & Risk Triage |
| :--- | :--- | :--- |
| `entity` | Non-empty `string` | Identifies the primary borrower, bank, NBFC, or issuer for counterparty exposure lookup. |
| `sector` | Non-empty `string` | Maps exposure concentration across `NBFC`, `Banking`, `Infrastructure`, `Real_Estate`, `Logistics`, etc. |
| `risk_category` | Controlled enum (7 classes) | `CREDIT_DOWNGRADE`, `LIQUIDITY_STRESS`, `REGULATORY_PENALTY`, `RATING_WATCH`, `COVENANT_DEFAULT`, `GOVERNANCE_SIGNAL`, `EARNINGS_NEUTRAL`. |
| `severity` | Strict enum `HIGH \| MEDIUM \| LOW` | Drives automated analyst escalation urgency and SLA timers. |
| `sentiment_score` | `float` in `[-1.0, 1.0]` | Quantifies credit-risk polarity for time-series counterparty sentiment tracking. |
| `concise_summary` | `string` (`>= 12` chars) | Analyst-ready 1–2 sentence brief citing key operational/financial drivers. |
| `source_citation` | Verbatim substring `string` | Exact quote copied from the source headline/body to prove grounding and eliminate fabrication. |

### C. Why Every Output Passes Through Code-Level Guardrails
Even with `response_schema` enabled in Gemini, production banking systems enforce deterministic post-LLM verification (`validate_and_guard_triage`):
1. **Schema & Enum Firewall:** Rejects malformed JSON, missing fields, non-canonical severities (e.g., `"CRITICAL"`), or boolean/out-of-range sentiment values.
2. **Verbatim Citation Grounding (`UNGROUNDED_CITATION`):** Collapses whitespace and verifies `source_citation` exists verbatim inside the input article (`len >= 12`).
3. **Entity Grounding (`UNGROUNDED_ENTITY`):** Confirms extracted entity tokens actually appear in the source text so the LLM cannot swap issuer names.
4. **Anti-Fabrication Numeric Audit (`UNSUPPORTED_NUMERIC_CLAIM`):** Scans currency values (`INR`/`USD`), `%`, `bps`, and `x` multiples in `concise_summary` and verifies each number exists in the source text—flagging fabricated metrics before they ever reach a credit committee.

---

## 3. How to Use the LLM & Pipeline in Your Workflow

### Mode 1: Deterministic Offline Baseline (Zero Dependencies & CI Default)
When `GEMINI_API_KEY` is not set (or `--mode offline` is passed), `src/news_triage_pipeline.py` runs purely on the Python 3.11+ standard library with zero network calls or API costs:
```bash
python src/news_triage_pipeline.py
```

### Mode 2: Live Google Gemini API (`GEMINI_API_KEY`)
1. Export your Google Gemini API key as an environment variable (never hardcode keys in code or `.env` commits):
   ```powershell
   # Windows PowerShell
   $env:GEMINI_API_KEY="your-gemini-api-key"
   ```
   ```bash
   # Linux / macOS
   export GEMINI_API_KEY="your-gemini-api-key"
   ```
2. *(Optional)* Install the official Google GenAI SDK (`pip install google-genai`), or run directly—`src/news_triage_pipeline.py` automatically uses `google-genai` when installed and falls back cleanly to standard-library `urllib.request` REST calls against `generativelanguage.googleapis.com`:
   ```bash
   python src/news_triage_pipeline.py --mode gemini --model gemini-2.5-flash
   ```
   *(With `--mode auto`, the pipeline automatically selects Gemini whenever `GEMINI_API_KEY` is present and falls back to offline mode when absent.)*

### Mode 3: Programmatic Use on Custom News Items in Python
You can pass your own ingested news articles or exchange filings directly into `run_triage_pipeline`:
```python
from pathlib import Path
from src.news_triage_pipeline import NewsItem, run_triage_pipeline

custom_feed = [
    NewsItem(
        news_id="CUSTOM-001",
        published_at="2026-12-23T10:00:00Z",
        source_type="Exchange_Filing",
        headline="Example NBFC reports 180 bps rise in funding costs amid CP rollover squeeze",
        body_text="Example NBFC disclosed tighter short-term CP liquidity and drew backup bank facilities.",
        expected_entity="Example NBFC",
        expected_sector="NBFC",
        expected_risk_category="LIQUIDITY_STRESS",
        expected_severity="HIGH",
    )
]

# Uses GEMINI_API_KEY automatically if set (--mode auto), else deterministic offline mode
result = run_triage_pipeline(items=custom_feed, mode="auto", output_dir=Path("data"))
print(result["alerts"])
```

### Automated Test Verification (Runs 100% Offline)
```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate

pip install -r requirements.txt
python src/news_triage_pipeline.py --mode offline
pytest -q
```

---

## 4. Portfolio Risk Distribution & Sample Verified Outputs (`As-Of: 2026-12-31`)

### Risk & Queue Distribution Across the 12-Item Benchmark (`offline` mode)

```mermaid
flowchart LR
    T["12 Financial News & Filing Items"] --> H["HIGH: 7 Items (58.3%)<br/>Queue: IMMEDIATE_CREDIT_DESK_ESCALATION (4h SLA)"]
    T --> M["MEDIUM: 3 Items (25.0%)<br/>Queue: WATCHLIST_ANALYST_REVIEW (24h SLA)"]
    T --> L["LOW: 2 Items (16.7%)<br/>Queue: BAU_MONITORING_LOG (72h SLA)"]
    H --> EV["Evaluation Gates:<br/>Schema Validity 100.0% | Grounding 100.0%<br/>HIGH Precision 100.0% | HIGH Recall 100.0%"]
    M --> EV
    L --> EV
```

### Sample Structured JSON Output (`data/triage_alerts.json`)
```json
{
  "news_id": "NEWS-2026-001",
  "entity": "Kaveri FinServe NBFC",
  "sector": "NBFC",
  "risk_category": "CREDIT_DOWNGRADE",
  "severity": "HIGH",
  "sentiment_score": -0.82,
  "concise_summary": "[HIGH] Kaveri FinServe NBFC (NBFC) flagged under CREDIT_DOWNGRADE: Credit rating agency SovereignRatings downgraded Kaveri FinServe NBFC senior secured NCDs from AA- to BBB+ with a Negative outlook.",
  "source_citation": "Credit rating agency SovereignRatings downgraded Kaveri FinServe NBFC senior secured NCDs from AA- to BBB+ with a Negative outlook.",
  "guardrail_passed": true,
  "triage_queue": "IMMEDIATE_CREDIT_DESK_ESCALATION",
  "sla_hours": 4
}
```

### Complete Triage Alert Table (`data/triage_alerts.csv`)

| ID | Entity | Sector | Risk Category | Severity | Sentiment | Guardrail | Triage Queue (SLA) |
| :--- | :--- | :--- | :--- | :--- | ---: | :--- | :--- |
| `NEWS-2026-001` | Kaveri FinServe NBFC | `NBFC` | `CREDIT_DOWNGRADE` | `HIGH` | -0.82 | `PASS` | `IMMEDIATE_CREDIT_DESK_ESCALATION` (4h) |
| `NEWS-2026-002` | Horizon MicroCredit NBFC | `NBFC` | `LIQUIDITY_STRESS` | `HIGH` | -0.82 | `PASS` | `IMMEDIATE_CREDIT_DESK_ESCALATION` (4h) |
| `NEWS-2026-003` | Narmada Commercial Bank | `Banking` | `REGULATORY_PENALTY` | `HIGH` | -0.74 | `PASS` | `IMMEDIATE_CREDIT_DESK_ESCALATION` (4h) |
| `NEWS-2026-004` | Trident Logistics & Ports | `Logistics` | `COVENANT_DEFAULT` | `HIGH` | -0.82 | `PASS` | `IMMEDIATE_CREDIT_DESK_ESCALATION` (4h) |
| `NEWS-2026-005` | Indus Retail Housing Finance | `NBFC` | `GOVERNANCE_SIGNAL` | `HIGH` | -0.74 | `PASS` | `IMMEDIATE_CREDIT_DESK_ESCALATION` (4h) |
| `NEWS-2026-006` | Surya Power & Grid Ltd. | `Power_Utilities` | `LIQUIDITY_STRESS` | `HIGH` | -0.82 | `PASS` | `IMMEDIATE_CREDIT_DESK_ESCALATION` (4h) |
| `NEWS-2026-007` | Deccan Metro Realty Corp. | `Real_Estate` | `CREDIT_DOWNGRADE` | `HIGH` | -0.82 | `PASS` | `IMMEDIATE_CREDIT_DESK_ESCALATION` (4h) |
| `NEWS-2026-008` | Vanguardia Infrastructure Ltd. | `Infrastructure` | `RATING_WATCH` | `MEDIUM` | -0.42 | `PASS` | `WATCHLIST_ANALYST_REVIEW` (24h) |
| `NEWS-2026-009` | Apex Steel & Alloys | `Metals_Mining` | `REGULATORY_PENALTY` | `MEDIUM` | -0.42 | `PASS` | `WATCHLIST_ANALYST_REVIEW` (24h) |
| `NEWS-2026-010` | Atlas Agro Commodities | `Agri_Commodities` | `GOVERNANCE_SIGNAL` | `MEDIUM` | -0.42 | `PASS` | `WATCHLIST_ANALYST_REVIEW` (24h) |
| `NEWS-2026-011` | Meridian Tech Solutions | `IT_Services` | `EARNINGS_NEUTRAL` | `LOW` | 0.38 | `PASS` | `BAU_MONITORING_LOG` (72h) |
| `NEWS-2026-012` | Aegis Pharma Industries | `Pharma` | `EARNINGS_NEUTRAL` | `LOW` | 0.38 | `PASS` | `BAU_MONITORING_LOG` (72h) |

---

## 5. Repository Structure & Links

```text
fin-news-llm-triage/
├── .github/workflows/ci.yml        # Python 3.11 CI running offline triage + pytest -q
├── AGENTS.md                       # Non-negotiable invariants (synthetic data, Gemini-only env var, offline pytest)
├── LICENSE                         # MIT License
├── README.md                       # Architecture diagrams, LLM workflow, usage & verified results
├── pyproject.toml                  # Package metadata & pytest configuration
├── requirements.txt                # Test dependency (pytest) + optional google-genai note
├── docs/
│   ├── case-brief.md               # Bank/NBFC framing, HITL workflow, guardrails & latency/cost notes
│   └── prompt-evaluation-rubric.md # Precision/recall gates, schema validity & grounding checklist
├── src/
│   ├── __init__.py
│   └── news_triage_pipeline.py     # Corpus, offline/Gemini extractors, guardrails, routing & CLI
├── data/                           # Deterministic offline JSON & CSV exports
│   ├── sample_financial_news.json
│   ├── triage_alerts.json
│   ├── triage_alerts.csv
│   └── triage_summary_report.json
└── tests/
    └── test_news_triage.py         # Offline determinism, schema/guardrail rejection & mocked Gemini tests
```

- [Executive Case Brief](docs/case-brief.md) — Bank/NBFC surveillance framing, HITL triage SLAs, anti-hallucination guardrails, and latency/cost tuning.
- [Prompt Evaluation Rubric](docs/prompt-evaluation-rubric.md) — Quantitative precision/recall gates, schema validity targets, and adversarial stress-test checklist.
- [News Triage Pipeline](src/news_triage_pipeline.py) — Synthetic corpus, offline/Gemini dual extraction, guardrails, routing, and exports.
- [Automated Pytest Suite](tests/test_news_triage.py) — Offline unit, schema/enum, hallucination rejection, mocked Gemini, and export tests.
- [Repository Invariants (`AGENTS.md`)](AGENTS.md) & [CI Workflow (`.github/workflows/ci.yml`)](.github/workflows/ci.yml).
