"""Offline checks for setup, durable spending limits and honest evaluation reports."""

import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from wasel_core.geography.execution import LimitReached
from wasel_runtime.geography.cli import main
from wasel_runtime.geography.evaluation import ReferenceCase, ReferenceSuite, summarize
from wasel_runtime.geography.settings import GeoSettings, load_credentials_file, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger


@pytest.fixture
def settings():
    return load_geo_settings(Path("examples/geography.toml"))


@pytest.mark.parametrize("limit", ["0", "-1", "10.01", "NaN", "Infinity"])
def test_ledger_rejects_unaccepted_limit(tmp_path, limit):
    with pytest.raises(ValueError):
        UsageLedger.initialize(tmp_path / "usage.sqlite3", Decimal(limit))


def test_ledger_preserves_reservations_across_instances_and_refuses_reset(tmp_path):
    path = tmp_path / "usage.sqlite3"
    UsageLedger.initialize(path, Decimal("10"))
    UsageLedger(path, Decimal("10")).reserve(Decimal("3.25"))
    assert UsageLedger(path, Decimal("10")).reserved_usd == Decimal("3.25")
    with pytest.raises(FileExistsError):
        UsageLedger.initialize(path, Decimal("10"))
    with pytest.raises(ValueError, match="mismatch"):
        UsageLedger(path, Decimal("9"))
    with pytest.raises(LimitReached):
        UsageLedger(path, Decimal("10")).reserve(Decimal("7"))
    assert UsageLedger(path, Decimal("10")).reserved_usd == Decimal("3.25")


def test_concurrent_reservations_cannot_overspend(tmp_path):
    path = tmp_path / "usage.sqlite3"
    UsageLedger.initialize(path, Decimal("10"))

    def reserve(_):
        try:
            UsageLedger(path, Decimal("10")).reserve(Decimal("3"))
            return True
        except LimitReached:
            return False

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert sum(executor.map(reserve, range(8))) == 3
    assert UsageLedger(path, Decimal("10")).reserved_usd == Decimal("9")


def test_deleted_ledger_is_not_recreated(tmp_path):
    path = tmp_path / "usage.sqlite3"
    UsageLedger.initialize(path, Decimal("10"))
    ledger = UsageLedger(path, Decimal("10"))
    path.unlink()
    import sqlite3

    with pytest.raises(sqlite3.OperationalError):
        ledger.reserve(Decimal("1"))
    assert not path.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"total_usage_usd": "11"},
        {"dataset": "real"},
        {"google_request_upper_usd": "NaN"},
        {"limits": {"model_attempts": 0}},
    ],
)
def test_settings_reject_unsafe_values(settings, change):
    with pytest.raises(ValidationError):
        GeoSettings.model_validate(settings.model_dump() | change)


def test_example_is_offline_valid_but_not_live_ready(settings):
    with pytest.raises(ValueError, match="pricing_not_verified"):
        settings.require_live_ready()
    assert settings.limits.total_seconds == 60
    assert settings.limits.evidence_retries == 1


def test_credentials_file_reads_only_allowed_names_without_shell_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "already-set")
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    monkeypatch.delenv("UNRELATED_FIXTURE", raising=False)
    path = tmp_path / ".env"
    path.write_text(
        'OPENROUTER_API_KEY=replacement\nGOOGLE_MAPS_API_KEY="$(echo fake)"\n'
        "UNRELATED_FIXTURE=ignored\n"
    )
    load_credentials_file(path)
    import os

    assert os.environ["OPENROUTER_API_KEY"] == "already-set"
    assert os.environ["GOOGLE_MAPS_API_KEY"] == "$(echo fake)"
    assert "UNRELATED_FIXTURE" not in os.environ


def test_doctor_reports_presence_without_key_contents(monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-fixture-do-not-print")
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    assert main(["--settings", "examples/geography.toml", "doctor"]) == 0
    output = capsys.readouterr().out
    assert "secret-fixture" not in output
    assert json.loads(output)["network_calls"] == 0


def test_live_command_without_setup_does_not_create_reports(tmp_path, capsys):
    assert (
        main(
            [
                "--settings",
                "examples/geography.toml",
                "resolve",
                "--synthetic-input",
                "--request",
                str(tmp_path / "does-not-exist.json"),
            ]
        )
        == 1
    )
    assert "setup_or_report_failure" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


@pytest.fixture
def reference(sample_order):
    return ReferenceCase(
        reference="test",
        request={"order": sample_order, "country_context": "LB"},
        expected_status="unresolved",
        expected_fields={"branch_id": None},
        sources=("synthetic:explicitly-absent-mappings",),
    )


def test_final_requires_thirty_distinct_case_references(reference):
    with pytest.raises(ValidationError):
        ReferenceSuite(
            reference="final", purpose="final", synthetic_company_data=True, cases=(reference,)
        )
    with pytest.raises(ValidationError):
        ReferenceSuite(
            reference="screen",
            purpose="screening",
            synthetic_company_data=True,
            cases=(reference, reference),
        )


def test_empty_and_missing_diagnostics_cannot_pass(reference):
    suite = ReferenceSuite(
        reference="screen", purpose="screening", synthetic_company_data=True, cases=(reference,)
    )
    empty = summarize(suite, [], repetitions=3)
    assert empty["completed_runs"] == 0
    assert empty["resolvable_accuracy"] is None
    assert not empty["acceptance_passed"]
    assert empty["prompt_tokens_known_total"] is None
    score = {
        "case_reference": "test",
        "expected_status": "unresolved",
        "actual_status": "unresolved",
        "critical_errors": [],
        "correct": True,
    }
    run = {"score": score, "diagnostic_saved": False, "diagnostic": None, "result_fingerprint": "x"}
    incomplete = summarize(suite, [run], repetitions=1)
    assert not incomplete["required_evidence_complete"]
    assert not incomplete["acceptance_passed"]


def test_unknown_provider_usage_remains_unknown(reference):
    suite = ReferenceSuite(
        reference="screen", purpose="screening", synthetic_company_data=True, cases=(reference,)
    )
    score = {
        "case_reference": "test",
        "expected_status": "unresolved",
        "actual_status": "unresolved",
        "critical_errors": [],
        "correct": True,
    }
    report = summarize(
        suite,
        [
            {
                "score": score,
                "diagnostic_saved": True,
                "result_fingerprint": "x",
                "diagnostic": {"elapsed_seconds": 1, "events": [{"kind": "model"}]},
            }
        ],
        repetitions=1,
    )
    assert report["prompt_tokens_known_total"] is None
    assert report["completion_tokens_known_total"] is None
    assert report["model_reported_cost_known_total_usd"] is None
    assert report["token_usage_reported_calls"] == 0
    assert report["model_successful_calls"] == 1
    assert not report["acceptance_passed"]


def test_shipped_reference_suites_are_valid_but_require_independent_review():
    for purpose, count in (("screening", 3), ("final", 32)):
        suite = ReferenceSuite.model_validate_json(
            Path(f"examples/geography/{purpose}.json").read_text(encoding="utf-8")
        )
        assert suite.purpose == purpose
        assert len(suite.cases) == count
        assert not suite.independent_reference_reviewed


@pytest.mark.parametrize("has_source", [False, True])
def test_landmark_scoring_requires_external_source_even_with_correct_fields(has_source):
    from datetime import UTC, datetime

    from wasel_core.domain.geo import GeoResolution
    from wasel_runtime.geography.evaluation import score_case

    suite = ReferenceSuite.model_validate_json(
        Path("examples/geography/screening-reviewed.json").read_text()
    )
    case = next(case for case in suite.cases if case.required_evidence)
    snapshot = case.request.company_geography
    references = (*snapshot.source_references, *(area.reference for area in snapshot.areas))
    if has_source:
        references += ("google:place:controlled-source",)
    result = GeoResolution(
        draft_id=case.request.order.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(
            case.request.order, country_code=case.request.country_context
        ),
        status="resolved",
        evaluated_at=datetime.now(UTC),
        mapping_version=snapshot.mapping_version,
        evidence_references=references,
        **case.expected_fields,
    )
    score = score_case(case, result)
    assert score["evidence_correct"] is has_source
    assert score["correct"] is has_source
    assert bool(score["critical_errors"]) is not has_source


@pytest.mark.parametrize(
    "wrong_resolved,critical,missing_diagnostic,expected",
    [
        (9, False, False, True),
        (10, False, False, False),
        (0, True, False, False),
        (0, False, True, False),
    ],
)
def test_final_thresholds_and_required_live_evidence(
    reference, wrong_resolved, critical, missing_diagnostic, expected
):
    cases = [
        ReferenceCase.model_validate(
            reference.model_dump()
            | {
                "reference": f"case-{i}",
                "expected_status": "resolved",
                "expected_fields": {"locality": "Fixture", "branch_id": "B", "route_id": "R"},
            }
        )
        for i in range(30)
    ]
    suite = ReferenceSuite(
        reference="threshold-test",
        purpose="final",
        synthetic_company_data=True,
        independent_reference_reviewed=True,
        cases=cases,
    )
    runs = []
    for case in cases:
        for _repeat in range(3):
            index = len(runs)
            runs.append(
                {
                    "score": {
                        "case_reference": case.reference,
                        "expected_status": "resolved",
                        "actual_status": "resolved",
                        "correct": index >= wrong_resolved,
                        "critical_errors": ["test-critical"] if critical and index == 0 else [],
                    },
                    "result_fingerprint": "stable",
                    "diagnostic_saved": not missing_diagnostic,
                    "diagnostic": {
                        "elapsed_seconds": 1,
                        "events": [
                            {"kind": "model", "prompt_tokens": 10, "completion_tokens": 2},
                            {
                                "kind": "http",
                                "provider": "places.googleapis.com",
                                "elapsed_seconds": 0.1,
                                "reserved_upper_usd": "0.01",
                            },
                            {
                                "kind": "evidence",
                                "provider": "google",
                                "findings": 1,
                                "status": "completed",
                            },
                        ],
                    },
                }
            )
    # Nine failures in ninety is exactly 90%, and therefore still passes.
    report = summarize(suite, runs, repetitions=3)
    assert report["acceptance_passed"] is expected
    assert report["resolvable_runs"] == 90
    assert report["production_accuracy_claimed"] is False


def test_evaluation_cannot_overwrite_its_diagnostic_stream(settings, tmp_path, monkeypatch):
    import argparse
    import asyncio
    from datetime import UTC, datetime

    from wasel_runtime.geography.cli import live_command

    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-key")
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fixture-key")
    settings = GeoSettings.model_validate(
        settings.model_dump()
        | {
            "usage_ledger": tmp_path / "usage.sqlite3",
            "diagnostics_file": tmp_path / "same.json",
            "pricing_checked_at": datetime.now(UTC),
            "provider_terms_checked": True,
        }
    )
    UsageLedger.initialize(settings.usage_ledger, settings.total_usage_usd)
    args = argparse.Namespace(
        command="screen",
        suite=Path("examples/geography/screening.json"),
        output=settings.diagnostics_file,
    )
    with pytest.raises(ValueError, match="outputs_must_be_separate"):
        asyncio.run(live_command(args, settings))
    assert not settings.diagnostics_file.exists()
    assert UsageLedger(settings.usage_ledger, settings.total_usage_usd).reserved_usd == 0
