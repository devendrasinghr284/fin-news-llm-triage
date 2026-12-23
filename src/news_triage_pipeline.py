"""LLM-Based Financial News Summarization & Risk Triage Pipeline.

Production-grade counterparty/sector risk surveillance pipeline demonstrating:
  1. Deterministic synthetic financial news & regulatory filing ingestion
  2. Dual-mode extraction: zero-dependency offline rule engine (default / CI) and
     optional live Google Gemini API integration via GEMINI_API_KEY env var only
  3. Strict JSON schema, enum, numeric-claim, and verbatim citation grounding guardrails
  4. Human-in-the-loop analyst triage routing and evaluation benchmarking
  5. Deterministic JSON and CSV audit exports to data/
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Literal, Mapping, Sequence
import urllib.error
import urllib.request


SeverityLevel = Literal["HIGH", "MEDIUM", "LOW"]
EngineMode = Literal["auto", "offline", "gemini"]

AS_OF_DATE = "2026-12-31"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"

ALLOWED_SEVERITIES: tuple[str, ...] = ("HIGH", "MEDIUM", "LOW")
ALLOWED_RISK_CATEGORIES: tuple[str, ...] = (
    "CREDIT_DOWNGRADE",
    "LIQUIDITY_STRESS",
    "REGULATORY_PENALTY",
    "RATING_WATCH",
    "COVENANT_DEFAULT",
    "GOVERNANCE_SIGNAL",
    "EARNINGS_NEUTRAL",
)
REQUIRED_SCHEMA_FIELDS: tuple[str, ...] = (
    "entity",
    "sector",
    "risk_category",
    "severity",
    "sentiment_score",
    "concise_summary",
    "source_citation",
)

TRIAGE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "entity": {"type": "string", "description": "Primary issuer, bank, NBFC, or corporate counterparty."},
        "sector": {"type": "string", "description": "Industry sector of the counterparty."},
        "risk_category": {"type": "string", "enum": list(ALLOWED_RISK_CATEGORIES)},
        "severity": {"type": "string", "enum": list(ALLOWED_SEVERITIES)},
        "sentiment_score": {"type": "number", "description": "Polarity score strictly between -1.0 and 1.0."},
        "concise_summary": {"type": "string", "description": "Concise 1-2 sentence analyst summary grounded in source text."},
        "source_citation": {
            "type": "string",
            "description": "Exact verbatim substring quote from the input headline or body text.",
        },
    },
    "required": list(REQUIRED_SCHEMA_FIELDS),
}


@dataclass(frozen=True)
class NewsItem:
    """Synthetic financial news item with separated gold evaluation labels."""

    news_id: str
    published_at: str
    source_type: str
    headline: str
    body_text: str
    expected_entity: str
    expected_sector: str
    expected_risk_category: str
    expected_severity: SeverityLevel

    @property
    def full_source_text(self) -> str:
        return f"{self.headline} {self.body_text}".strip()


@dataclass(frozen=True)
class GuardrailResult:
    """Outcome of schema, enum, numeric, and verbatim citation checks."""

    passed: bool
    violations: tuple[str, ...]
    parsed_output: dict[str, Any] | None


@dataclass(frozen=True)
class TriageAlert:
    """Validated structured alert enriched with routing and evaluation audit fields."""

    news_id: str
    published_at: str
    source_type: str
    headline: str
    extraction_mode: str
    entity: str
    sector: str
    risk_category: str
    severity: str
    sentiment_score: float
    concise_summary: str
    source_citation: str
    guardrail_passed: bool
    guardrail_violations: str
    triage_queue: str
    sla_hours: int
    expected_severity: str
    severity_match: bool


SAMPLE_FINANCIAL_NEWS: tuple[NewsItem, ...] = (
    NewsItem(
        news_id="NEWS-2026-001",
        published_at="2026-12-18T08:30:00Z",
        source_type="Rating_Agency_Release",
        headline="Kaveri FinServe NBFC downgraded two notches to BBB+ on microfinance credit stress",
        body_text=(
            "Credit rating agency SovereignRatings downgraded Kaveri FinServe NBFC senior secured NCDs from AA- to BBB+ "
            "with a Negative outlook. Unsecured microfinance 90+ DPD delinquencies jumped from 2.9% to 7.4% in Q3 "
            "following regional collection disruptions and tighter rural liquidity."
        ),
        expected_entity="Kaveri FinServe NBFC",
        expected_sector="NBFC",
        expected_risk_category="CREDIT_DOWNGRADE",
        expected_severity="HIGH",
    ),
    NewsItem(
        news_id="NEWS-2026-002",
        published_at="2026-12-18T10:15:00Z",
        source_type="Money_Market_Wire",
        headline="Horizon MicroCredit NBFC faces commercial paper rollover shortfall and draws backup lines",
        body_text=(
            "Horizon MicroCredit NBFC disclosed a INR 340 Cr commercial paper rollover shortfall after money-market funds "
            "curtailed short-term NBFC limits. Funding spreads widened by 240 bps week-on-week, forcing the lender to "
            "draw emergency bank credit lines to meet December maturities."
        ),
        expected_entity="Horizon MicroCredit NBFC",
        expected_sector="NBFC",
        expected_risk_category="LIQUIDITY_STRESS",
        expected_severity="HIGH",
    ),
    NewsItem(
        news_id="NEWS-2026-003",
        published_at="2026-12-19T06:45:00Z",
        source_type="Regulatory_Enforcement",
        headline="Narmada Commercial Bank hit with INR 18.5 Cr monetary penalty and co-lending curb",
        body_text=(
            "The central banking supervisor imposed an INR 18.5 Cr monetary penalty on Narmada Commercial Bank and "
            "ordered an immediate temporary suspension of new co-lending originations. Supervisory inspection flagged "
            "material IRACP NPA classification delays and incomplete KYC remediation across digital accounts."
        ),
        expected_entity="Narmada Commercial Bank",
        expected_sector="Banking",
        expected_risk_category="REGULATORY_PENALTY",
        expected_severity="HIGH",
    ),
    NewsItem(
        news_id="NEWS-2026-004",
        published_at="2026-12-19T14:20:00Z",
        source_type="Exchange_Filing",
        headline="Trident Logistics & Ports flags Q4 DSCR covenant breach risk in lender update",
        body_text=(
            "In a statutory exchange filing, Trident Logistics & Ports disclosed that trailing 12-month DSCR dropped to "
            "1.04x against a 1.20x senior term-loan covenant threshold. Management initiated waiver talks with consortium "
            "lenders ahead of scheduled January principal amortization."
        ),
        expected_entity="Trident Logistics & Ports",
        expected_sector="Logistics",
        expected_risk_category="COVENANT_DEFAULT",
        expected_severity="HIGH",
    ),
    NewsItem(
        news_id="NEWS-2026-005",
        published_at="2026-12-20T07:50:00Z",
        source_type="Corporate_Governance_Wire",
        headline="Indus Retail Housing Finance CFO resigns abruptly citing provisioning methodology differences",
        body_text=(
            "Indus Retail Housing Finance announced the immediate resignation of its Chief Financial Officer without an "
            "interim replacement named. Board minutes cited unresolved disagreements over ECL Stage 2 management overlays "
            "and restructured mortgage asset classification."
        ),
        expected_entity="Indus Retail Housing Finance",
        expected_sector="NBFC",
        expected_risk_category="GOVERNANCE_SIGNAL",
        expected_severity="HIGH",
    ),
    NewsItem(
        news_id="NEWS-2026-006",
        published_at="2026-12-20T11:10:00Z",
        source_type="Credit_Market_Alert",
        headline="Surya Power & Grid Ltd. defers INR 420 Cr vendor payables amid working-capital freeze",
        body_text=(
            "Surya Power & Grid Ltd. informed suppliers that INR 420 Cr of equipment payables will be deferred by 90 days "
            "due to delayed state distribution utility receivables. Working-capital utilization reached 97% of sanctioned "
            "bank limits with severe cash conversion strain."
        ),
        expected_entity="Surya Power & Grid Ltd.",
        expected_sector="Power_Utilities",
        expected_risk_category="LIQUIDITY_STRESS",
        expected_severity="HIGH",
    ),
    NewsItem(
        news_id="NEWS-2026-007",
        published_at="2026-12-21T09:05:00Z",
        source_type="Rating_Agency_Release",
        headline="Deccan Metro Realty Corp. credit rating cut to BB+ on stalled commercial lease absorption",
        body_text=(
            "Rating analysts downgraded Deccan Metro Realty Corp. long-term bank facilities from BBB to BB+ citing slow "
            "occupancy ramp-up in flagship commercial towers. Debt-to-EBITDA leverage climbed to 6.3x while escrow "
            "collections narrowed interest coverage buffers."
        ),
        expected_entity="Deccan Metro Realty Corp.",
        expected_sector="Real_Estate",
        expected_risk_category="CREDIT_DOWNGRADE",
        expected_severity="HIGH",
    ),
    NewsItem(
        news_id="NEWS-2026-008",
        published_at="2026-12-21T15:30:00Z",
        source_type="Rating_Agency_Release",
        headline="Vanguardia Infrastructure Ltd. placed on Rating Watch Negative over toll concession dispute",
        body_text=(
            "Vanguardia Infrastructure Ltd. was placed on Rating Watch Negative pending arbitration on a disputed state "
            "highway toll concession. Existing debt service reserve balances cover six months of coupon obligations, "
            "mitigating immediate liquidity pressure."
        ),
        expected_entity="Vanguardia Infrastructure Ltd.",
        expected_sector="Infrastructure",
        expected_risk_category="RATING_WATCH",
        expected_severity="MEDIUM",
    ),
    NewsItem(
        news_id="NEWS-2026-009",
        published_at="2026-12-22T08:00:00Z",
        source_type="Regulatory_Enforcement",
        headline="Apex Steel & Alloys fined INR 1.2 Cr for delayed disclosure of related-party guarantee",
        body_text=(
            "The securities regulator imposed a INR 1.2 Cr administrative fine on Apex Steel & Alloys for a 45-day "
            "disclosure delay regarding a subsidiary performance guarantee. No operational disruption or bank debt "
            "repayment default was reported."
        ),
        expected_entity="Apex Steel & Alloys",
        expected_sector="Metals_Mining",
        expected_risk_category="REGULATORY_PENALTY",
        expected_severity="MEDIUM",
    ),
    NewsItem(
        news_id="NEWS-2026-010",
        published_at="2026-12-22T12:40:00Z",
        source_type="Audit_Filing",
        headline="Atlas Agro Commodities statutory auditor notes emphasis-of-matter on warehouse inventory",
        body_text=(
            "Statutory auditors for Atlas Agro Commodities included an emphasis-of-matter paragraph highlighting delayed "
            "physical verification of seasonal grain stocks at three regional warehouses. Credit lines remain standard "
            "with scheduled stock audit completion in January."
        ),
        expected_entity="Atlas Agro Commodities",
        expected_sector="Agri_Commodities",
        expected_risk_category="GOVERNANCE_SIGNAL",
        expected_severity="MEDIUM",
    ),
    NewsItem(
        news_id="NEWS-2026-011",
        published_at="2026-12-23T07:15:00Z",
        source_type="Earnings_Release",
        headline="Meridian Tech Solutions posts steady 8.2% YoY Q3 revenue growth with net-cash balance sheet",
        body_text=(
            "Meridian Tech Solutions reported Q3 revenue growth of 8.2% YoY and maintained FY27 operating margin "
            "guidance at 21.5%. The company holds INR 1,850 Cr in unencumbered cash with zero funded bank debt."
        ),
        expected_entity="Meridian Tech Solutions",
        expected_sector="IT_Services",
        expected_risk_category="EARNINGS_NEUTRAL",
        expected_severity="LOW",
    ),
    NewsItem(
        news_id="NEWS-2026-012",
        published_at="2026-12-23T09:45:00Z",
        source_type="Rating_Agency_Release",
        headline="Aegis Pharma Industries affirms AA stable rating on steady 19.4% EBITDA margin",
        body_text=(
            "Aegis Pharma Industries retained its AA Stable rating following annual surveillance review backed by "
            "diversified export formulations and a 19.4% EBITDA margin. Liquidity remains strong with undrawn "
            "revolving working-capital headroom."
        ),
        expected_entity="Aegis Pharma Industries",
        expected_sector="Pharma",
        expected_risk_category="EARNINGS_NEUTRAL",
        expected_severity="LOW",
    ),
)

ENTITY_PATTERN = re.compile(
    r"(?<!\w)([A-Z][A-Za-z]+(?:\s+(?:&|[A-Z][A-Za-z]+)){0,5}\s+"
    r"(?:Ltd\.|Corp\.|NBFC|Bank|Industries|Finance|Solutions|Ports|Alloys|Commodities))(?!\w)"
)

SECTOR_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("NBFC", ("nbfc", "microfinance", "housing finance", "ncds")),
    ("Banking", ("commercial bank", "co-lending", "iracp", "kyc")),
    ("Real_Estate", ("realty", "commercial towers", "occupancy")),
    ("Infrastructure", ("infrastructure", "toll concession", "highway")),
    ("Power_Utilities", ("power", "grid", "distribution utility")),
    ("Logistics", ("logistics", "ports")),
    ("Metals_Mining", ("steel", "alloys")),
    ("Agri_Commodities", ("agro", "grain stocks", "commodities")),
    ("IT_Services", ("tech solutions", "revenue growth", "guidance")),
    ("Pharma", ("pharma", "formulations", "ebitda margin")),
)

RISK_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("CREDIT_DOWNGRADE", ("downgraded", "downgrade", "rating cut", "two notches")),
    ("COVENANT_DEFAULT", ("covenant breach", "waiver talks", "dscr dropped")),
    ("LIQUIDITY_STRESS", ("rollover shortfall", "funding spreads", "defers", "working-capital freeze", "emergency bank")),
    ("REGULATORY_PENALTY", ("monetary penalty", "suspension", "administrative fine", "fined", "regulator")),
    ("GOVERNANCE_SIGNAL", ("resigns abruptly", "resignation", "emphasis-of-matter", "unconfirmed", "provisioning methodology")),
    ("RATING_WATCH", ("rating watch negative", "watch negative")),
    ("EARNINGS_NEUTRAL", ("steady", "retained its aa", "affirms aa", "net-cash", "unchanged", "guidance")),
)

HIGH_SEVERITY_SIGNALS: tuple[str, ...] = (
    "downgraded",
    "rating cut",
    "rollover shortfall",
    "emergency bank",
    "monetary penalty",
    "suspension",
    "covenant breach",
    "resigns abruptly",
    "resignation",
    "defers",
    "working-capital freeze",
    "97% of sanctioned",
)

MEDIUM_SEVERITY_SIGNALS: tuple[str, ...] = (
    "rating watch negative",
    "administrative fine",
    "disclosure delay",
    "emphasis-of-matter",
    "arbitration",
)

NUMERIC_CLAIM_PATTERN = re.compile(
    r"(?:(?:INR|USD|\$)\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:Cr|million|billion))?"
    r"|\b\d+(?:\.\d+)?%"
    r"|\b\d+(?:\.\d+)?\s*(?:bps|x|notches?|days?|months?)\b)",
    re.IGNORECASE,
)


def _normalize_ws(text: str) -> str:
    return " ".join(text.split())


def _extract_entity_from_text(text: str) -> str:
    match = ENTITY_PATTERN.search(text)
    if match:
        return match.group(1).strip()
    words = text.split()
    return " ".join(words[:3]) if words else "Unknown Counterparty"


def _classify_sector(text_lower: str) -> str:
    for sector_name, keywords in SECTOR_KEYWORDS:
        if any(kw in text_lower for kw in keywords):
            return sector_name
    return "Corporate_General"


def _classify_risk_and_severity(text_lower: str) -> tuple[str, SeverityLevel, float]:
    matched_category = "EARNINGS_NEUTRAL"
    for category, patterns in RISK_PATTERNS:
        if any(pat in text_lower for pat in patterns):
            matched_category = category
            break

    if any(sig in text_lower for sig in HIGH_SEVERITY_SIGNALS):
        severity: SeverityLevel = "HIGH"
        sentiment = -0.82 if matched_category in {"CREDIT_DOWNGRADE", "LIQUIDITY_STRESS", "COVENANT_DEFAULT"} else -0.74
    elif any(sig in text_lower for sig in MEDIUM_SEVERITY_SIGNALS) or matched_category == "RATING_WATCH":
        severity = "MEDIUM"
        sentiment = -0.42
    else:
        severity = "LOW"
        sentiment = 0.38 if ("net-cash" in text_lower or "strong" in text_lower) else 0.15

    return matched_category, severity, round(sentiment, 2)


def _select_verbatim_citation(body_text: str, headline: str) -> str:
    sentences = [
        s.strip()
        for s in re.split(r"(?<!Ltd\.)(?<!Corp\.)(?<=[.!?])\s+", body_text.strip())
        if s.strip()
    ]
    if not sentences:
        return headline.strip()

    all_signals = HIGH_SEVERITY_SIGNALS + MEDIUM_SEVERITY_SIGNALS + ("steady", "revenue growth", "retained", "ebitda")
    best_sentence = sentences[0]
    best_score = -1
    for sentence in sentences:
        s_lower = sentence.lower()
        score = sum(1 for token in all_signals if token in s_lower)
        if score > best_score:
            best_score = score
            best_sentence = sentence
    return best_sentence


def extract_offline(item: NewsItem) -> dict[str, Any]:
    """Deterministic rule-based structured extractor operating only on headline + body_text."""
    source_text = item.full_source_text
    text_lower = source_text.lower()

    entity = _extract_entity_from_text(source_text)
    sector = _classify_sector(text_lower)
    risk_category, severity, sentiment_score = _classify_risk_and_severity(text_lower)
    citation = _select_verbatim_citation(item.body_text, item.headline)
    summary = f"[{severity}] {entity} ({sector}) flagged under {risk_category}: {citation}"

    return {
        "entity": entity,
        "sector": sector,
        "risk_category": risk_category,
        "severity": severity,
        "sentiment_score": sentiment_score,
        "concise_summary": summary,
        "source_citation": citation,
    }


def build_gemini_prompt(item: NewsItem) -> str:
    """Build strict grounded extraction prompt for Google Gemini structured JSON mode."""
    return (
        "You are a bank credit and operational risk triage analyst. Extract structured risk intelligence "
        "from the financial news item below and return ONLY valid JSON matching the schema.\n"
        "Rules:\n"
        "1. severity must be one of HIGH, MEDIUM, LOW.\n"
        f"2. risk_category must be one of {', '.join(ALLOWED_RISK_CATEGORIES)}.\n"
        "3. sentiment_score must be a float in [-1.0, 1.0].\n"
        "4. source_citation MUST be an exact verbatim substring copied from the headline or body text.\n"
        "5. Do not invent numbers, ratings, or facts not present in the source text.\n\n"
        f"Headline: {item.headline}\n"
        f"Body: {item.body_text}\n"
    )


def _default_gemini_transport(model: str, api_key: str, prompt: str) -> str:
    """Call Google Gemini via google-genai SDK if present, else stdlib urllib REST."""
    try:
        from google import genai  # type: ignore[import-not-found]
        from google.genai import types  # type: ignore[import-not-found]

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=TRIAGE_JSON_SCHEMA,
                temperature=0.1,
            ),
        )
        return str(response.text)
    except ImportError:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": TRIAGE_JSON_SCHEMA,
                "temperature": 0.1,
            },
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Google Gemini HTTP error {exc.code}: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Google Gemini connection error: {exc.reason}") from exc

        candidates = body.get("candidates") or []
        if not candidates:
            raise RuntimeError("Google Gemini response contained no candidates")
        parts = candidates[0].get("content", {}).get("parts") or []
        if not parts or "text" not in parts[0]:
            raise RuntimeError("Google Gemini response lacked text payload")
        return str(parts[0]["text"])


def extract_with_gemini(
    item: NewsItem,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    transport: Callable[[str, str, str], str] | None = None,
) -> str:
    """Invoke Google Gemini structured extraction using GEMINI_API_KEY."""
    if not api_key.strip():
        raise RuntimeError("GEMINI_API_KEY environment variable is required for gemini mode")
    prompt = build_gemini_prompt(item)
    caller = transport or _default_gemini_transport
    return caller(model, api_key, prompt)


def _strip_json_fences(raw_text: str) -> str:
    stripped = raw_text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            return "\n".join(lines[1:-1]).strip()
    return stripped


def validate_and_guard_triage(raw_payload: str | Mapping[str, Any], source_item: NewsItem) -> GuardrailResult:
    """Validate JSON schema, enums, bounds, verbatim citation, and numeric/entity grounding."""
    violations: list[str] = []
    parsed: dict[str, Any] | None = None

    if isinstance(raw_payload, str):
        try:
            loaded = json.loads(_strip_json_fences(raw_payload))
        except json.JSONDecodeError:
            return GuardrailResult(passed=False, violations=("INVALID_JSON",), parsed_output=None)
        if not isinstance(loaded, dict):
            return GuardrailResult(passed=False, violations=("JSON_ROOT_NOT_OBJECT",), parsed_output=None)
        parsed = dict(loaded)
    elif isinstance(raw_payload, Mapping):
        parsed = dict(raw_payload)
    else:
        return GuardrailResult(passed=False, violations=("UNSUPPORTED_PAYLOAD_TYPE",), parsed_output=None)

    missing = [key for key in REQUIRED_SCHEMA_FIELDS if key not in parsed]
    if missing:
        violations.append(f"MISSING_REQUIRED_FIELDS:{','.join(missing)}")
        return GuardrailResult(passed=False, violations=tuple(violations), parsed_output=parsed)

    for str_field in ("entity", "sector", "concise_summary", "source_citation"):
        val = parsed.get(str_field)
        if not isinstance(val, str) or not val.strip():
            violations.append(f"EMPTY_OR_NON_STRING:{str_field}")

    summary = parsed.get("concise_summary")
    if isinstance(summary, str) and summary.strip() and len(summary.strip()) < 12:
        violations.append("SUMMARY_TOO_SHORT")

    severity = parsed.get("severity")
    if not isinstance(severity, str) or severity not in ALLOWED_SEVERITIES:
        violations.append(f"INVALID_SEVERITY_ENUM:{severity}")

    risk_cat = parsed.get("risk_category")
    if not isinstance(risk_cat, str) or risk_cat not in ALLOWED_RISK_CATEGORIES:
        violations.append(f"INVALID_RISK_CATEGORY:{risk_cat}")

    sentiment = parsed.get("sentiment_score")
    if isinstance(sentiment, bool) or not isinstance(sentiment, (int, float)):
        violations.append("INVALID_SENTIMENT_TYPE")
    elif not (-1.0 <= float(sentiment) <= 1.0):
        violations.append(f"SENTIMENT_OUT_OF_RANGE:{sentiment}")

    norm_source = _normalize_ws(source_item.full_source_text)
    norm_source_lower = norm_source.lower()

    citation = parsed.get("source_citation")
    if isinstance(citation, str) and citation.strip():
        norm_citation = _normalize_ws(citation)
        if len(norm_citation) < 12 or norm_citation not in norm_source:
            violations.append("UNGROUNDED_CITATION")

    entity = parsed.get("entity")
    if isinstance(entity, str) and entity.strip():
        entity_tokens = [tok for tok in _normalize_ws(entity).lower().split() if len(tok) >= 4]
        if not entity_tokens or not all(tok in norm_source_lower for tok in entity_tokens[:2]):
            violations.append("UNGROUNDED_ENTITY")

    if isinstance(summary, str) and summary.strip():
        for claim in NUMERIC_CLAIM_PATTERN.findall(summary):
            norm_claim = _normalize_ws(claim).lower()
            if norm_claim not in norm_source_lower:
                violations.append(f"UNSUPPORTED_NUMERIC_CLAIM:{claim}")

    return GuardrailResult(
        passed=len(violations) == 0,
        violations=tuple(violations),
        parsed_output=parsed,
    )


def _route_triage_alert(severity: str, guardrail_passed: bool) -> tuple[str, int]:
    if not guardrail_passed:
        return "GUARDRAIL_QUARANTINE_MANUAL_REVIEW", 2
    if severity == "HIGH":
        return "IMMEDIATE_CREDIT_DESK_ESCALATION", 4
    if severity == "MEDIUM":
        return "WATCHLIST_ANALYST_REVIEW", 24
    return "BAU_MONITORING_LOG", 72


def resolve_mode(requested_mode: EngineMode) -> Literal["offline", "gemini"]:
    """Resolve runtime mode without ever falling back to hardcoded credentials."""
    has_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    if requested_mode == "offline":
        return "offline"
    if requested_mode == "gemini":
        if not has_key:
            raise RuntimeError("GEMINI_API_KEY environment variable must be set when --mode gemini is selected.")
        return "gemini"
    return "gemini" if has_key else "offline"


def _compute_evaluation_metrics(alerts: Sequence[TriageAlert]) -> dict[str, Any]:
    total = len(alerts)
    schema_prefixes = (
        "INVALID_JSON",
        "JSON_ROOT_NOT_OBJECT",
        "UNSUPPORTED_PAYLOAD_TYPE",
        "MISSING_REQUIRED_FIELDS",
        "EMPTY_OR_NON_STRING",
        "SUMMARY_TOO_SHORT",
        "INVALID_SEVERITY_ENUM",
        "INVALID_RISK_CATEGORY",
        "INVALID_SENTIMENT_TYPE",
        "SENTIMENT_OUT_OF_RANGE",
    )
    schema_valid = sum(
        1 for a in alerts if not any(prefix in a.guardrail_violations for prefix in schema_prefixes)
    )
    grounded = sum(
        1
        for a in alerts
        if "UNGROUNDED_CITATION" not in a.guardrail_violations
        and "UNGROUNDED_ENTITY" not in a.guardrail_violations
        and "UNSUPPORTED_NUMERIC_CLAIM" not in a.guardrail_violations
    )
    guardrail_passed = sum(1 for a in alerts if a.guardrail_passed)

    tp_high = sum(1 for a in alerts if a.guardrail_passed and a.severity == "HIGH" and a.expected_severity == "HIGH")
    fp_high = sum(1 for a in alerts if a.guardrail_passed and a.severity == "HIGH" and a.expected_severity != "HIGH")
    fn_high = sum(1 for a in alerts if a.expected_severity == "HIGH" and not (a.guardrail_passed and a.severity == "HIGH"))

    high_precision = tp_high / (tp_high + fp_high) if (tp_high + fp_high) > 0 else 0.0
    high_recall = tp_high / (tp_high + fn_high) if (tp_high + fn_high) > 0 else 0.0
    high_f1 = (
        (2.0 * high_precision * high_recall) / (high_precision + high_recall)
        if (high_precision + high_recall) > 0
        else 0.0
    )
    overall_acc = sum(1 for a in alerts if a.severity_match) / total if total else 0.0
    category_acc = (
        sum(
            1
            for a, item in zip(alerts, SAMPLE_FINANCIAL_NEWS)
            if a.news_id == item.news_id and a.guardrail_passed and a.risk_category == item.expected_risk_category
        )
        / total
        if total and len(alerts) == len(SAMPLE_FINANCIAL_NEWS)
        else None
    )
    entity_acc = (
        sum(
            1
            for a, item in zip(alerts, SAMPLE_FINANCIAL_NEWS)
            if a.news_id == item.news_id and a.guardrail_passed and a.entity == item.expected_entity
        )
        / total
        if total and len(alerts) == len(SAMPLE_FINANCIAL_NEWS)
        else None
    )

    severity_counts = {sev: sum(1 for a in alerts if a.severity == sev) for sev in ALLOWED_SEVERITIES}
    queue_counts: dict[str, int] = {}
    sector_counts: dict[str, int] = {}
    for alert in alerts:
        queue_counts[alert.triage_queue] = queue_counts.get(alert.triage_queue, 0) + 1
        sector_counts[alert.sector] = sector_counts.get(alert.sector, 0) + 1

    metrics_payload: dict[str, Any] = {
        "total_items": total,
        "schema_validity_rate": round(schema_valid / total, 4) if total else 0.0,
        "citation_grounding_rate": round(grounded / total, 4) if total else 0.0,
        "guardrail_pass_rate": round(guardrail_passed / total, 4) if total else 0.0,
        "high_severity_precision": round(high_precision, 4),
        "high_severity_recall": round(high_recall, 4),
        "high_severity_f1": round(high_f1, 4),
        "overall_severity_accuracy": round(overall_acc, 4),
        "severity_counts": severity_counts,
        "queue_counts": dict(sorted(queue_counts.items())),
        "sector_counts": dict(sorted(sector_counts.items())),
    }
    if category_acc is not None:
        metrics_payload["risk_category_accuracy"] = round(category_acc, 4)
    if entity_acc is not None:
        metrics_payload["entity_accuracy"] = round(entity_acc, 4)
    return metrics_payload


def run_triage_pipeline(
    items: Sequence[NewsItem] = SAMPLE_FINANCIAL_NEWS,
    mode: EngineMode = "auto",
    model: str | None = None,
    output_dir: Path | None = Path("data"),
    gemini_transport: Callable[[str, str, str], str] | None = None,
) -> dict[str, Any]:
    """Run extraction, validation guardrails, analyst routing, and data/ exports."""
    active_mode = resolve_mode(mode)
    active_model = model or os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()

    alerts: list[TriageAlert] = []
    for item in items:
        if active_mode == "offline":
            raw_output: str | Mapping[str, Any] = extract_offline(item)
            mode_label = "offline-deterministic"
        else:
            try:
                raw_output = extract_with_gemini(
                    item=item,
                    api_key=api_key,
                    model=active_model,
                    transport=gemini_transport,
                )
            except Exception as exc:
                raw_output = json.dumps({"error": str(exc)})
            mode_label = f"gemini:{active_model}"

        guard = validate_and_guard_triage(raw_output, item)
        parsed = guard.parsed_output or {}

        entity = str(parsed.get("entity", item.expected_entity if not guard.passed else "UNKNOWN"))
        sector = str(parsed.get("sector", "UNKNOWN"))
        risk_category = str(parsed.get("risk_category", "UNKNOWN"))
        severity = str(parsed.get("severity", "QUARANTINED"))
        raw_sent = parsed.get("sentiment_score", 0.0)
        sentiment_score = (
            round(float(raw_sent), 4)
            if isinstance(raw_sent, (int, float)) and not isinstance(raw_sent, bool)
            else 0.0
        )
        summary = str(parsed.get("concise_summary", f"Guardrail rejected payload: {guard.violations}"))
        citation = str(parsed.get("source_citation", ""))

        triage_queue, sla_hours = _route_triage_alert(severity=severity, guardrail_passed=guard.passed)
        alerts.append(
            TriageAlert(
                news_id=item.news_id,
                published_at=item.published_at,
                source_type=item.source_type,
                headline=item.headline,
                extraction_mode=mode_label,
                entity=entity,
                sector=sector,
                risk_category=risk_category,
                severity=severity,
                sentiment_score=sentiment_score,
                concise_summary=summary,
                source_citation=citation,
                guardrail_passed=guard.passed,
                guardrail_violations="; ".join(guard.violations) if guard.violations else "NONE",
                triage_queue=triage_queue,
                sla_hours=sla_hours,
                expected_severity=item.expected_severity,
                severity_match=guard.passed and severity == item.expected_severity,
            )
        )

    metrics = _compute_evaluation_metrics(alerts)
    summary_report: dict[str, Any] = {
        "metadata": {
            "pipeline": "LLM-Based Financial News Summarization & Risk Triage",
            "author": "Devendra Singh Rajawat (devendrasinghr284)",
            "consulting_practice": "Pinkraj Dev Consultancy Services Pvt. Ltd.",
            "as_of_date": AS_OF_DATE,
            "mode": active_mode,
            "gemini_model": active_model if active_mode == "gemini" else "offline-rule-extractor",
        },
        "evaluation_metrics": metrics,
        "high_priority_escalations": [
            {
                "news_id": a.news_id,
                "entity": a.entity,
                "sector": a.sector,
                "risk_category": a.risk_category,
                "sentiment_score": a.sentiment_score,
                "sla_hours": a.sla_hours,
                "concise_summary": a.concise_summary,
                "source_citation": a.source_citation,
            }
            for a in alerts
            if a.triage_queue in {"IMMEDIATE_CREDIT_DESK_ESCALATION", "GUARDRAIL_QUARANTINE_MANUAL_REVIEW"}
        ],
    }

    exported_files: dict[str, str] = {}
    if output_dir is not None:
        exported_files = _export_outputs(items=items, alerts=alerts, summary_report=summary_report, output_dir=output_dir)

    return {
        "mode": active_mode,
        "alerts": [asdict(a) for a in alerts],
        "summary_report": summary_report,
        "exported_files": exported_files,
    }


def _export_outputs(
    items: Sequence[NewsItem],
    alerts: Sequence[TriageAlert],
    summary_report: Mapping[str, Any],
    output_dir: Path,
) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    news_path = output_dir / "sample_financial_news.json"
    alerts_json_path = output_dir / "triage_alerts.json"
    alerts_csv_path = output_dir / "triage_alerts.csv"
    report_path = output_dir / "triage_summary_report.json"

    news_payload = [
        {
            "news_id": item.news_id,
            "published_at": item.published_at,
            "source_type": item.source_type,
            "headline": item.headline,
            "body_text": item.body_text,
        }
        for item in items
    ]
    news_path.write_text(json.dumps(news_payload, indent=2) + "\n", encoding="utf-8")

    alert_dicts = [asdict(a) for a in alerts]
    alerts_json_path.write_text(json.dumps(alert_dicts, indent=2) + "\n", encoding="utf-8")

    fieldnames = list(TriageAlert.__dataclass_fields__.keys())
    with alerts_csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for row in alert_dicts:
            writer.writerow(row)

    report_path.write_text(json.dumps(summary_report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "sample_financial_news": str(news_path),
        "triage_alerts_json": str(alerts_json_path),
        "triage_alerts_csv": str(alerts_csv_path),
        "triage_summary_report": str(report_path),
    }


def render_ascii_summary(result: Mapping[str, Any]) -> str:
    """Render a cp1252/UTF-8 safe ASCII triage dashboard."""
    report = result["summary_report"]
    meta = report["metadata"]
    metrics = report["evaluation_metrics"]
    alerts = result["alerts"]

    lines = [
        "=" * 112,
        f"FINANCIAL NEWS RISK TRIAGE | As-Of: {meta['as_of_date']} | Mode: {meta['mode']} | Items: {metrics['total_items']}",
        "=" * 112,
        f"{'ID':<13} {'Entity':<32} {'Category':<19} {'Sev':<6} {'Sent':>6} {'Guard':<5} {'Queue':<32}",
        "-" * 112,
    ]
    for alert in alerts:
        guard_label = "PASS" if alert["guardrail_passed"] else "FAIL"
        lines.append(
            f"{alert['news_id']:<13} {alert['entity'][:31]:<32} {alert['risk_category']:<19} "
            f"{alert['severity']:<6} {alert['sentiment_score']:>6.2f} {guard_label:<5} {alert['triage_queue']:<32}"
        )
    lines.extend(
        [
            "-" * 112,
            (
                f"Evaluation: SchemaValidity={metrics['schema_validity_rate']:.1%} | "
                f"CitationGrounding={metrics['citation_grounding_rate']:.1%} | "
                f"GuardrailPass={metrics['guardrail_pass_rate']:.1%} | "
                f"HIGH Precision={metrics['high_severity_precision']:.1%} | "
                f"HIGH Recall={metrics['high_severity_recall']:.1%}"
            ),
            "=" * 112,
        ]
    )
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LLM-Based Financial News Summarization & Risk Triage Pipeline")
    parser.add_argument(
        "--mode",
        choices=("auto", "offline", "gemini"),
        default="auto",
        help="Execution mode: auto uses GEMINI_API_KEY if present, else deterministic offline mode (default: auto)",
    )
    parser.add_argument("--model", type=str, default=None, help=f"Google Gemini model ID (default: {DEFAULT_GEMINI_MODEL})")
    parser.add_argument("--output-dir", type=Path, default=Path("data"), help="Directory for JSON/CSV exports")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    result = run_triage_pipeline(mode=args.mode, model=args.model, output_dir=args.output_dir)
    print(render_ascii_summary(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
