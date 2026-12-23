# Executive Case Brief — LLM Financial News Summarization & Risk Triage

**Author:** Devendra Singh Rajawat (`devendrasinghr284`)  
**Practice:** Pinkraj Dev Consultancy Services Pvt. Ltd.  
**Target Domain:** Applied GenAI · FinTech & Credit Risk Surveillance · Banking / NBFC Early Warning Systems

---

## 1. Problem Framing for Banks & NBFCs

Commercial banks, NBFCs, and fixed-income credit desks monitor thousands of borrowers and counterparties across unsecured retail, SME, infrastructure, and corporate exposures. Material credit deterioration rarely waits for quarterly audited financial statements—it surfaces weeks or months earlier in **rating-agency rationales, money-market commercial paper chatter, statutory exchange filings, auditor emphasis-of-matter notes, CFO resignations, and regulatory enforcement orders**.

Manual credit analyst screening fails at two failure modes:
1. **Information Overload & Latency:** Analysts spend disproportionate time reading benign earnings updates (`LOW` risk) while acute liquidity freezes or rating downgrades wait in the same inbox.
2. **Unconstrained LLM Hallucinations:** Naive generative summaries can fabricate numbers, misclassify severity, omit entities, or paraphrase away critical covenant thresholds—unacceptable in regulated credit risk workflows.

`fin-news-llm-triage` solves both problems by pairing **strict schema-constrained extraction** (deterministic offline rule baseline or Google Gemini structured JSON via `GEMINI_API_KEY`) with **deterministic anti-hallucination guardrails** and **SLA-driven human-in-the-loop (HITL) triage queues**.

---

## 2. Human-in-the-Loop (HITL) Analyst Triage Workflow

Every incoming financial headline/filing passes through extraction and deterministic verification before hitting an analyst desk:

```text
Ingested Financial Headline / Filing
   │
   ▼
Extraction Engine (Offline Deterministic Baseline OR Google Gemini 2.5 Flash)
   │  -> Outputs strict JSON {entity, sector, risk_category, severity, sentiment, summary, citation}
   ▼
Hallucination & Schema Guardrail Gate (validate_and_guard_triage)
   ├──► FAIL (Schema, Enum, Bounds, Ungrounded Quote/Entity/Number)
   │       └──► GUARDRAIL_QUARANTINE_MANUAL_REVIEW (SLA: 2h) — Analyst inspects raw source text
   │
   └──► PASS (100% Schema + Verbatim Citation Grounded)
           ├──► HIGH   -> IMMEDIATE_CREDIT_DESK_ESCALATION (SLA: 4h) — Limit freeze / RM call / EWS check
           ├──► MEDIUM -> WATCHLIST_ANALYST_REVIEW (SLA: 24h) — Add to sector/counterparty watchlist
           └──► LOW    -> BAU_MONITORING_LOG (SLA: 72h) — Automated archive & exposure digest
```

### Operational Escalation Responsibilities
- **`IMMEDIATE_CREDIT_DESK_ESCALATION` (`HIGH`, 4h SLA):** Covers `CREDIT_DOWNGRADE`, `LIQUIDITY_STRESS`, `COVENANT_DEFAULT`, severe `REGULATORY_PENALTY`, and key executive `GOVERNANCE_SIGNAL` triggers. Credit officers verify live undrawn limits, collateral buffers, and early-warning flags.
- **`WATCHLIST_ANALYST_REVIEW` (`MEDIUM`, 24h SLA):** Covers `RATING_WATCH`, administrative fines, and audit stock-verification flags. Logged for next-cycle credit review and covenant monitoring.
- **`GUARDRAIL_QUARANTINE_MANUAL_REVIEW` (2h SLA):** Any LLM response that fails JSON parsing, violates allowed enums, or introduces unverified numbers/quotes is **never silently trusted**; it is quarantined with exact violation codes so analysts review the raw source directly.

---

## 3. Hallucination & Output Guardrails

Because regulated financial institutions cannot rely on prompt wording alone, `src/news_triage_pipeline.py` enforces **code-level deterministic verification**:

1. **Strict Schema & Controlled Vocabulary (`TRIAGE_JSON_SCHEMA`):** Enforces all 7 required keys, `severity in {"HIGH", "MEDIUM", "LOW"}`, `risk_category` membership in 7 canonical risk classes, non-empty analyst summaries, and `sentiment_score in [-1.0, 1.0]`.
2. **Verbatim Substring Citation Check (`UNGROUNDED_CITATION`):** Requires `source_citation` (>= 12 chars) to appear verbatim (after whitespace normalization) inside the original headline/body text.
3. **Entity Grounding Check (`UNGROUNDED_ENTITY`):** Verifies extracted counterparty tokens exist in the source text, blocking hallucinated issuer swaps.
4. **Numeric Claim Consistency (`UNSUPPORTED_NUMERIC_CLAIM`):** Scans currency values (`INR`/`USD`), percentages (`%`), basis points (`bps`), multiples (`x`), and rating notches in `concise_summary` and verifies each figure is present in the source article.

---

## 4. Latency, Throughput & Cost Optimization Notes

- **Flash-Tier Model Selection (`gemini-2.5-flash`):** Triage classification and single-document structured extraction do not require expensive reasoning-heavy models; using `gemini-2.5-flash` at `temperature=0.1` with `response_schema` minimizes latency and output token inflation while locking JSON structure.
- **Deterministic Pre-Filtering & Deduplication:** In production feeds, identical wire syndications are deduplicated by normalized headline/content hash prior to LLM invocation, cutting API volume by ~30–50% on wire bursts.
- **Zero-Cost Offline Baseline & Regression Harness:** The deterministic offline extractor provides a zero-cost benchmark for CI/CD regression checks, edge-case testing, and graceful degradation when external API keys or network connectivity are unavailable.
- **Prompt Token Discipline:** Prompts restrict output length (`concise_summary` 1–2 sentences + 1 verbatim sentence citation), keeping output tokens low and predictable across high-volume daily news batches.
