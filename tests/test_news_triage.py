"""Offline automated pytest suite for fin-news-llm-triage."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from src.news_triage_pipeline import (
    ALLOWED_RISK_CATEGORIES,
    ALLOWED_SEVERITIES,
    REQUIRED_SCHEMA_FIELDS,
    SAMPLE_FINANCIAL_NEWS,
    main,
    resolve_mode,
    run_triage_pipeline,
    validate_and_guard_triage,
)


SRC_PIPELINE_PATH = Path(__file__).resolve().parent.parent / "src" / "news_triage_pipeline.py"


def test_offline_determinism_and_no_openai_dependency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert resolve_mode("auto") == "offline"

    src_text = SRC_PIPELINE_PATH.read_text(encoding="utf-8").lower()
    assert "openai" not in src_text

    dir_a = tmp_path / "run_a"
    dir_b = tmp_path / "run_b"
    res_a = run_triage_pipeline(mode="auto", output_dir=dir_a)
    res_b = run_triage_pipeline(mode="offline", output_dir=dir_b)

    assert res_a["mode"] == "offline"
    assert res_a["alerts"] == res_b["alerts"]
    assert (dir_a / "triage_alerts.json").read_text(encoding="utf-8") == (
        dir_b / "triage_alerts.json"
    ).read_text(encoding="utf-8")
    assert (dir_a / "triage_alerts.csv").read_text(encoding="utf-8") == (
        dir_b / "triage_alerts.csv"
    ).read_text(encoding="utf-8")
    assert (dir_a / "triage_summary_report.json").read_text(encoding="utf-8") == (
        dir_b / "triage_summary_report.json"
    ).read_text(encoding="utf-8")


def test_offline_extraction_schema_enums_and_benchmark_metrics() -> None:
    result = run_triage_pipeline(mode="offline", output_dir=None)
    alerts = result["alerts"]
    metrics = result["summary_report"]["evaluation_metrics"]

    assert len(alerts) == len(SAMPLE_FINANCIAL_NEWS) == 12
    for alert in alerts:
        assert alert["entity"].strip()
        assert alert["sector"].strip()
        assert alert["risk_category"] in ALLOWED_RISK_CATEGORIES
        assert alert["severity"] in ALLOWED_SEVERITIES
        assert -1.0 <= alert["sentiment_score"] <= 1.0
        assert len(alert["concise_summary"].strip()) >= 12
        assert len(alert["source_citation"].strip()) >= 12
        assert alert["guardrail_passed"] is True
        assert alert["guardrail_violations"] == "NONE"

    assert metrics["schema_validity_rate"] == 1.0
    assert metrics["citation_grounding_rate"] == 1.0
    assert metrics["guardrail_pass_rate"] == 1.0
    assert metrics["high_severity_precision"] == 1.0
    assert metrics["high_severity_recall"] == 1.0
    assert metrics["overall_severity_accuracy"] == 1.0
    assert metrics["risk_category_accuracy"] == 1.0
    assert metrics["entity_accuracy"] == 1.0


def test_guardrails_reject_malformed_and_ungrounded_outputs() -> None:
    sample = SAMPLE_FINANCIAL_NEWS[0]
    valid_citation = (
        "Credit rating agency SovereignRatings downgraded Kaveri FinServe NBFC senior secured NCDs from AA- to BBB+ "
        "with a Negative outlook."
    )
    base_valid = {
        "entity": "Kaveri FinServe NBFC",
        "sector": "NBFC",
        "risk_category": "CREDIT_DOWNGRADE",
        "severity": "HIGH",
        "sentiment_score": -0.85,
        "concise_summary": "Kaveri FinServe NBFC downgraded from AA- to BBB+ after delinquencies rose to 7.4%.",
        "source_citation": valid_citation,
    }

    assert validate_and_guard_triage(base_valid, sample).passed is True
    fenced = f"```json\n{json.dumps(base_valid)}\n```"
    assert validate_and_guard_triage(fenced, sample).passed is True

    # 1. Malformed JSON string.
    bad_json = validate_and_guard_triage("{invalid json", sample)
    assert not bad_json.passed
    assert "INVALID_JSON" in bad_json.violations

    # 2. Missing required key.
    missing_key = dict(base_valid)
    missing_key.pop("source_citation")
    res_missing = validate_and_guard_triage(missing_key, sample)
    assert not res_missing.passed
    assert any(v.startswith("MISSING_REQUIRED_FIELDS:") for v in res_missing.violations)

    # 3. Disallowed severity enum & risk category.
    bad_enum = dict(base_valid, severity="CRITICAL", risk_category="UNKNOWN_RISK")
    res_enum = validate_and_guard_triage(bad_enum, sample)
    assert not res_enum.passed
    assert any(v.startswith("INVALID_SEVERITY_ENUM:") for v in res_enum.violations)
    assert any(v.startswith("INVALID_RISK_CATEGORY:") for v in res_enum.violations)

    # 4. Out-of-bounds or boolean sentiment.
    bad_sent = dict(base_valid, sentiment_score=-1.5)
    assert not validate_and_guard_triage(bad_sent, sample).passed
    bool_sent = dict(base_valid, sentiment_score=True)
    assert "INVALID_SENTIMENT_TYPE" in validate_and_guard_triage(bool_sent, sample).violations

    # 5. Empty summary.
    empty_sum = dict(base_valid, concise_summary="   ")
    assert not validate_and_guard_triage(empty_sum, sample).passed

    # 6. Hallucinated source_citation not present in source text.
    hallucinated_quote = dict(
        base_valid,
        source_citation="Kaveri FinServe NBFC filed for insolvency protection in Mumbai.",
    )
    res_quote = validate_and_guard_triage(hallucinated_quote, sample)
    assert not res_quote.passed
    assert "UNGROUNDED_CITATION" in res_quote.violations

    # 7. Hallucinated entity & unsupported numeric claim.
    hallucinated_entity_num = dict(
        base_valid,
        entity="Imaginary Capital Corp",
        concise_summary="Imaginary Capital Corp lost INR 999 Cr and 45% of deposits.",
    )
    res_halluc = validate_and_guard_triage(hallucinated_entity_num, sample)
    assert not res_halluc.passed
    assert "UNGROUNDED_ENTITY" in res_halluc.violations
    assert any(v.startswith("UNSUPPORTED_NUMERIC_CLAIM:") for v in res_halluc.violations)


def test_gemini_mode_requires_key_and_quarantines_ungrounded_responses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        resolve_mode("gemini")

    monkeypatch.setenv("GEMINI_API_KEY", "test-dummy-env-key")
    assert resolve_mode("auto") == "gemini"
    assert resolve_mode("gemini") == "gemini"

    sample_pair = SAMPLE_FINANCIAL_NEWS[:2]

    def fake_gemini_transport(model: str, api_key: str, prompt: str) -> str:
        assert api_key == "test-dummy-env-key"
        assert "gemini" in model
        if "Kaveri FinServe NBFC" in prompt:
            return json.dumps(
                {
                    "entity": "Kaveri FinServe NBFC",
                    "sector": "NBFC",
                    "risk_category": "CREDIT_DOWNGRADE",
                    "severity": "HIGH",
                    "sentiment_score": -0.80,
                    "concise_summary": "Kaveri FinServe NBFC downgraded to BBB+ with delinquencies at 7.4%.",
                    "source_citation": (
                        "Unsecured microfinance 90+ DPD delinquencies jumped from 2.9% to 7.4% in Q3 "
                        "following regional collection disruptions and tighter rural liquidity."
                    ),
                }
            )
        # Second item simulates an ungrounded hallucinated quote from LLM.
        return json.dumps(
            {
                "entity": "Horizon MicroCredit NBFC",
                "sector": "NBFC",
                "risk_category": "LIQUIDITY_STRESS",
                "severity": "HIGH",
                "sentiment_score": -0.75,
                "concise_summary": "Horizon MicroCredit NBFC missed INR 900 Cr bond payment.",
                "source_citation": "This exact quote does not exist in the article.",
            }
        )

    res = run_triage_pipeline(
        items=sample_pair,
        mode="gemini",
        output_dir=None,
        gemini_transport=fake_gemini_transport,
    )
    alerts = res["alerts"]
    assert alerts[0]["guardrail_passed"] is True
    assert alerts[0]["triage_queue"] == "IMMEDIATE_CREDIT_DESK_ESCALATION"
    assert alerts[0]["sla_hours"] == 4

    assert alerts[1]["guardrail_passed"] is False
    assert "UNGROUNDED_CITATION" in alerts[1]["guardrail_violations"]
    assert alerts[1]["triage_queue"] == "GUARDRAIL_QUARANTINE_MANUAL_REVIEW"
    assert alerts[1]["sla_hours"] == 2


def test_cli_and_exports_in_offline_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    exit_code = main(["--mode", "offline", "--output-dir", str(tmp_path)])
    assert exit_code == 0

    stdout = capsys.readouterr().out
    assert "FINANCIAL NEWS RISK TRIAGE" in stdout
    assert stdout.isascii()

    expected_files = (
        "sample_financial_news.json",
        "triage_alerts.json",
        "triage_alerts.csv",
        "triage_summary_report.json",
    )
    for fname in expected_files:
        path = tmp_path / fname
        assert path.exists() and path.stat().st_size > 0

    alerts_json = json.loads((tmp_path / "triage_alerts.json").read_text(encoding="utf-8"))
    assert len(alerts_json) == 12
    for row in alerts_json:
        for req_field in REQUIRED_SCHEMA_FIELDS:
            assert req_field in row

    with (tmp_path / "triage_alerts.csv").open("r", encoding="utf-8", newline="") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert len(csv_rows) == 12

    report = json.loads((tmp_path / "triage_summary_report.json").read_text(encoding="utf-8"))
    assert report["metadata"]["mode"] == "offline"
    assert report["evaluation_metrics"]["guardrail_pass_rate"] == 1.0
