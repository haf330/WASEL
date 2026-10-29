"""Preserve Arabic across offline CLI file and legacy-console boundaries."""

import argparse
import asyncio
import io
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wasel_core.domain.geo import GeoResolution
from wasel_core.geography.reasoning import PROMPT_VERSION, SYSTEM_PROMPT
from wasel_core.geography.resolver import configuration_fingerprint
from wasel_runtime.geography import cli
from wasel_runtime.geography.evaluation import ReferenceSuite
from wasel_runtime.geography.settings import (
    GeoSettings,
    load_credentials_file,
    load_geo_settings,
)
from wasel_runtime.geography.usage import UsageLedger


@pytest.fixture
def legacy_file_encoding(monkeypatch):
    """Exercise Windows cp1252 defaults even when CI normally uses UTF-8."""
    original_open = Path.open

    def legacy_open(self, mode="r", buffering=-1, encoding=None, errors=None, newline=None):
        if "b" not in mode and encoding in (None, "locale"):
            encoding = "cp1252"
        return original_open(self, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, "open", legacy_open)


@pytest.fixture
def offline_settings(tmp_path, monkeypatch):
    settings = load_geo_settings(Path("examples/geography.toml"))
    settings = GeoSettings.model_validate(
        settings.model_dump()
        | {
            "usage_ledger": tmp_path / "usage.sqlite3",
            "diagnostics_file": tmp_path / "diagnostics.jsonl",
        }
    )
    UsageLedger.initialize(settings.usage_ledger, settings.total_usage_usd)
    # These tests exercise text I/O only; no provider is constructed or contacted.
    monkeypatch.setattr(GeoSettings, "require_live_ready", lambda self: None)
    return settings


@pytest.fixture
def offline_resolver(monkeypatch):
    seen = []

    @asynccontextmanager
    async def no_network_client(**kwargs):
        yield None

    class Resolver:
        async def resolve_geography(self, request):
            seen.append(request)
            return GeoResolution(
                draft_id=request.order.draft_id,
                input_fingerprint=GeoResolution.fingerprint_for(
                    request.order, country_code=request.country_context
                ),
                status="unresolved",
                reasons=("missing_mapping",),
                evaluated_at=datetime.now(UTC),
            )

    monkeypatch.setattr(cli, "make_resolver", lambda *args, **kwargs: Resolver())
    monkeypatch.setattr(cli.httpx, "AsyncClient", no_network_client)
    return seen


def test_settings_and_credentials_accept_utf8_with_legacy_defaults(
    tmp_path, monkeypatch, legacy_file_encoding
):
    template = Path("examples/geography.toml").read_text(encoding="utf-8")
    template = template.replace("geographic-diagnostics.jsonl", "ملف.jsonl")
    settings_file = tmp_path / "settings.toml"
    settings_file.write_text(template, encoding="utf-8")
    assert load_geo_settings(settings_file).diagnostics_file.name == "ملف.jsonl"

    keys_file = tmp_path / "fixture.env"
    keys_file.write_text(
        "# ملف تجريبي\nOPENROUTER_API_KEY=fixture-openrouter\nGOOGLE_MAPS_API_KEY=fixture-google\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    load_credentials_file(keys_file)
    import os

    assert os.environ["OPENROUTER_API_KEY"] == "fixture-openrouter"
    assert os.environ["GOOGLE_MAPS_API_KEY"] == "fixture-google"


def test_resolve_preserves_arabic_request(
    tmp_path, sample_order, offline_settings, offline_resolver, legacy_file_encoding
):
    order = sample_order.model_dump(mode="json") | {"original_address": "بيروت، قرب الفرن"}
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps({"order": order, "country_context": "LB"}, ensure_ascii=False),
        encoding="utf-8",
    )
    args = argparse.Namespace(command="resolve", candidate=0, request=request)
    asyncio.run(cli.live_command(args, offline_settings))
    assert offline_resolver[0].order.original_address == order["original_address"]


@pytest.mark.parametrize(
    "command,purpose", [("screen", "screening"), ("pilot", "development"), ("evaluate", "final")]
)
def test_evaluation_reads_and_writes_utf8_with_legacy_defaults(
    command, purpose, tmp_path, offline_settings, offline_resolver, legacy_file_encoding
):
    candidate = 0
    if command == "pilot":
        original = offline_settings.candidates[0].model_dump()
        offline_settings = GeoSettings.model_validate(
            offline_settings.model_dump()
            | {"candidates": [original | {"model": f"fixture/model-{i}"} for i in range(3)]}
        )
        candidate = 1
    data = json.loads(Path(f"examples/geography/{purpose}.json").read_text(encoding="utf-8"))
    data |= {"reference": "ملف التقييم", "independent_reference_reviewed": True}
    # Reviewed flags are synthetic test setup, not a review of the real reference facts.
    suite = ReferenceSuite.model_validate(data)
    suite_file = tmp_path / "suite.json"
    suite_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    screening_file = tmp_path / "screening.json"
    endpoint = offline_settings.candidates[0]
    screening_file.write_text(
        json.dumps(
            {
                "purpose": "screening",
                "prompt_version": PROMPT_VERSION,
                "prompt_fingerprint": configuration_fingerprint({"prompt": SYSTEM_PROMPT}),
                "config_fingerprint": configuration_fingerprint(
                    offline_settings.model_dump(mode="json")
                ),
                "case_fingerprints": ["synthetic-other-input"],
                "candidates": [
                    {
                        "model": endpoint.model,
                        "provider": endpoint.provider,
                        "summary": {
                            "required_evidence_complete": True,
                            "model_successful_calls": 1,
                        },
                    }
                ],
                "fixture_note": "ملف تجريبي",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    output = tmp_path / "report.json"
    args = argparse.Namespace(
        command=command,
        candidate=candidate,
        suite=suite_file,
        output=output,
        screening_report=screening_file,
    )
    result = asyncio.run(cli.live_command(args, offline_settings))
    assert result["suite"] == "ملف التقييم"
    assert json.loads(output.read_text(encoding="utf-8"))["suite"] == result["suite"]
    repetitions = 3 if command == "evaluate" else 1
    expected_addresses = [
        case.request.order.original_address for case in suite.cases for _ in range(repetitions)
    ]
    assert [request.order.original_address for request in offline_resolver] == expected_addresses
    assert len(output.with_suffix(".runs.jsonl").read_text(encoding="utf-8").splitlines()) == len(
        expected_addresses
    )
    runs = [
        json.loads(line)
        for line in output.with_suffix(".runs.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert all(run["result"]["status"] == "unresolved" for run in runs)
    assert all("original_address" not in run["result"] for run in runs)
    if command == "pilot":
        assert len(result["candidates"]) == 1
        assert result["candidates"][0]["model"] == "fixture/model-1"
        assert result["candidates"][0]["summary"]["repetitions"] == 1
        assert not result["candidates"][0]["summary"]["acceptance_passed"]


@pytest.mark.parametrize("purpose", ["screening", "final"])
def test_pilot_rejects_non_development_inputs_before_resolver_calls(
    purpose, tmp_path, offline_settings, offline_resolver
):
    data = json.loads(Path(f"examples/geography/{purpose}.json").read_text(encoding="utf-8"))
    data["independent_reference_reviewed"] = True
    suite_file = tmp_path / "suite.json"
    suite_file.write_text(json.dumps(data), encoding="utf-8")
    output = tmp_path / "report.json"
    args = argparse.Namespace(command="pilot", candidate=0, suite=suite_file, output=output)
    with pytest.raises(ValueError, match="pilot_requires_development_suite"):
        asyncio.run(cli.live_command(args, offline_settings))
    assert not offline_resolver
    assert not output.exists()


def test_json_console_preserves_arabic_on_legacy_stdout(monkeypatch):
    async def offline_command(*args):
        return {"locality": "بيروت"}

    monkeypatch.setattr(cli, "live_command", offline_command)
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252")
    monkeypatch.setattr(cli.sys, "stdout", stream)
    assert (
        cli.main(
            [
                "--settings",
                "examples/geography.toml",
                "resolve",
                "--request",
                "unused-offline-fixture.json",
                "--synthetic-input",
            ]
        )
        == 0
    )
    stream.flush()
    assert json.loads(buffer.getvalue())["locality"] == "بيروت"
