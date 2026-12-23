# AGENTS.md — Repository Invariants & Guardrails

This file defines non-negotiable engineering, data-privacy, and LLM-safety invariants for **`fin-news-llm-triage` (LLM-Based Financial News Summarization & Risk Triage)**.

## 1. Synthetic Headlines & Zero Hardcoded Secrets
- **Synthetic Corpus Only:** All sample headlines, filings, issuer names, and regulatory actions in `src/` and `data/` MUST be 100% synthetic. Never commit confidential bank extracts, customer PII, or proprietary vendor news feeds.
- **Google Gemini API Only (Optional Live Mode):** Optional live LLM inference MUST target the **Google Gemini API** strictly via the `GEMINI_API_KEY` environment variable.
  - **NEVER** integrate or import OpenAI SDKs or `OPENAI_API_KEY`.
  - **NEVER** hardcode API keys, bearer tokens, or credentials anywhere in code, tests, docs, or CI workflows.

## 2. Offline Determinism & Zero-Network CI Mandate
- **Offline Default:** `src/news_triage_pipeline.py` MUST default to deterministic offline execution when `GEMINI_API_KEY` is absent (or when `--mode offline` is passed), requiring zero external network calls and zero third-party runtime dependencies beyond the Python 3.11+ standard library.
- **Deterministic Outputs:** Repeated offline runs MUST produce byte-identical JSON and CSV outputs in `data/` (with deterministic row ordering and a fixed benchmark `as_of_date = "2026-12-31"`).
- **Offline Test Execution:** All tests in `tests/test_news_triage.py` MUST run completely offline (`pytest -q`) with mocked transports for any Gemini adapter unit tests.

## 3. Schema, Enum & Grounding Guardrail Invariants
Every extracted triage payload MUST pass `validate_and_guard_triage(...)` before automated downstream routing:
- **Required Schema Keys:** `entity`, `sector`, `risk_category`, `severity`, `sentiment_score`, `concise_summary`, `source_citation`.
- **Allowed Enums & Bounds:**
  - `severity` MUST belong strictly to `{"HIGH", "MEDIUM", "LOW"}`.
  - `risk_category` MUST belong strictly to `ALLOWED_RISK_CATEGORIES`.
  - `-1.0 <= sentiment_score <= 1.0` (strict numeric bound, excluding booleans).
  - `entity`, `sector`, `concise_summary`, and `source_citation` MUST be non-empty strings.
- **Verbatim Citation & Anti-Hallucination Grounding:**
  - `source_citation` MUST match a verbatim substring (whitespace-normalized) inside the source headline/body text.
  - `entity` and quantitative claims in `concise_summary` MUST be grounded in the source text.
  - Any payload failing schema, enum, or grounding validation MUST be flagged (`guardrail_passed = False`) and routed to `GUARDRAIL_QUARANTINE_MANUAL_REVIEW`.

## 4. Cross-Platform Safety & Required Verification
- Terminal stdout tables MUST remain pure ASCII so Windows (`cp1252`) and Linux CI (`UTF-8`) render without encoding errors.
- Before committing or pushing any change, run and verify offline:
  ```bash
  python src/news_triage_pipeline.py
  pytest -q
  ```
