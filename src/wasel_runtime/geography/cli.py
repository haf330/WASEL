"""Explicit local live tools. No API call on import/config-check/doctor/budget-init."""

import argparse
import asyncio
import hashlib
import json
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import ValidationError

from wasel_core.domain.geographic_evidence import GeoEvidenceResult
from wasel_core.domain.geographic_resolution import GeoResolutionRequest
from wasel_core.geography.reasoning import PROMPT_VERSION, SYSTEM_PROMPT
from wasel_core.geography.resolver import GeographicResolver, configuration_fingerprint
from wasel_runtime.geography.evaluation import ReferenceSuite, score_case, summarize
from wasel_runtime.geography.grounding import GroundedGoogleEvidenceProvider
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import (
    credentials,
    load_credentials_file,
    load_geo_settings,
)
from wasel_runtime.geography.usage import UsageLedger


def append_report(path: Path, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(report, ensure_ascii=False) + "\n")


class FaultEvidence:
    """Deliberate labelled evaluation fault; never a simulator fallback for live use."""

    def __init__(self, fault: str, live) -> None:
        self.fault, self.live = fault, live

    async def lookup_evidence(self, request):
        if self.fault == "none":
            return await self.live.lookup_evidence(request)
        return GeoEvidenceResult(
            provider="injected-evaluation-fault",
            retrieved_at=datetime.now(UTC),
            input_fingerprint=request.fingerprint() if self.fault == "unavailable" else "0" * 64,
            status="temporarily_unavailable",
            reason="deliberate_evaluation_fault",
        )


def make_resolver(settings, endpoint, http, ledger, captures, *, fault="none", attributions=None):
    openrouter_key, google_key = credentials()
    model = OpenRouterModel(http, openrouter_key, endpoint)
    google = GroundedGoogleEvidenceProvider(
        http,
        google_key,
        request_upper_usd=settings.google_request_upper_usd,
        limits=settings.limits,
    )

    def diagnostics(report):
        try:
            reserved = str(ledger.reserved_usd)
        except sqlite3.Error:
            raise OSError("usage_diagnostic_unavailable") from None
        report = report | {
            "requested_model": endpoint.model,
            "requested_provider": endpoint.provider,
            "config_fingerprint": configuration_fingerprint(settings.model_dump(mode="json")),
            "reserved_campaign_usd": reserved,
            "evidence_fault": fault,
        }
        append_report(settings.diagnostics_file, report)
        captures.append(report)

    return GeographicResolver(
        model,
        FaultEvidence(fault, google),
        limits=settings.limits,
        allowance=ledger,
        diagnostics=diagnostics,
        attribution=attributions.append if attributions is not None else None,
    )


async def live_command(args, settings):
    settings.require_live_ready()
    ledger = UsageLedger(settings.usage_ledger, settings.total_usage_usd)
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        http = JsonHTTP(client)
        if args.command == "resolve":
            request = GeoResolutionRequest.model_validate_json(
                args.request.read_text(encoding="utf-8")
            )
            captured, attributions = [], []
            resolver = make_resolver(
                settings,
                settings.candidates[args.candidate],
                http,
                ledger,
                captured,
                attributions=attributions,
            )
            result = await resolver.resolve_geography(request)
            return {
                "result": result.model_dump(mode="json"),
                "diagnostic_saved": bool(captured),
                "source_attribution": attributions[-1] if attributions else {"sources": []},
            }
        suite = ReferenceSuite.model_validate_json(args.suite.read_text(encoding="utf-8"))
        report_paths = {args.output.resolve(), args.output.with_suffix(".runs.jsonl").resolve()}
        if report_paths.intersection(
            {settings.usage_ledger.resolve(), settings.diagnostics_file.resolve()}
        ):
            raise ValueError("evaluation_outputs_must_be_separate")
        if args.output.exists() or args.output.with_suffix(".runs.jsonl").exists():
            raise ValueError("evaluation_output_already_exists")
        fingerprints = [case_fingerprint(c) for c in suite.cases]
        if len(set(fingerprints)) != len(fingerprints):
            raise ValueError("duplicate_geographic_case_inputs")
        if not suite.independent_reference_reviewed:
            raise ValueError("independent_reference_review_required")
        if args.command == "screen" and suite.purpose != "screening":
            raise ValueError("screening_must_not_use_final_cases")
        if args.command == "pilot" and suite.purpose != "development":
            raise ValueError("pilot_requires_development_suite")
        if args.command == "evaluate" and suite.purpose != "final":
            raise ValueError("final_evaluation_requires_held_out_suite")
        if args.command == "evaluate":
            if args.screening_report is None:
                raise ValueError("screening_report_required")
            screening = json.loads(args.screening_report.read_text(encoding="utf-8"))
            if (
                screening.get("purpose") != "screening"
                or screening.get("prompt_version") != PROMPT_VERSION
                or screening.get("prompt_fingerprint")
                != configuration_fingerprint({"prompt": SYSTEM_PROMPT})
                or screening.get("config_fingerprint")
                != configuration_fingerprint(settings.model_dump(mode="json"))
            ):
                raise ValueError("screening_configuration_or_prompt_mismatch")
            exposed = set(screening.get("case_fingerprints", []))
            if not exposed or exposed.intersection(case_fingerprint(c) for c in suite.cases):
                raise ValueError("screening_final_case_overlap_or_missing_provenance")
            endpoint = settings.candidates[args.candidate]
            if not any(
                report.get("model") == endpoint.model
                and report.get("provider") == endpoint.provider
                and report.get("summary", {}).get("required_evidence_complete")
                and report.get("summary", {}).get("model_successful_calls", 0) > 0
                for report in screening.get("candidates", [])
            ):
                raise ValueError("selected_endpoint_missing_from_screening")
        endpoints = (
            settings.candidates
            if args.command == "screen"
            else (settings.candidates[args.candidate],)
        )
        candidates = []
        repetitions = 3 if args.command == "evaluate" else 1
        for endpoint in endpoints:
            runs = []
            for case in suite.cases:
                for repeat in range(repetitions):
                    captured = []
                    resolver = make_resolver(
                        settings, endpoint, http, ledger, captured, fault=case.evidence_fault
                    )
                    before = case.request.model_dump_json()
                    result = await resolver.resolve_geography(case.request)
                    score = score_case(case, result)
                    if before != case.request.model_dump_json():
                        score["critical_errors"].append("changed_input")
                        score["correct"] = False
                    result_content = result.model_dump(mode="json", exclude={"evaluated_at"})
                    fingerprint = hashlib.sha256(
                        json.dumps(result_content, sort_keys=True).encode()
                    ).hexdigest()
                    run = {
                        "repeat": repeat + 1,
                        "score": score,
                        "result_fingerprint": fingerprint,
                        "result": result.model_dump(mode="json"),
                        "diagnostic_saved": bool(captured),
                        "diagnostic": captured[-1] if captured else None,
                    }
                    runs.append(run)
                    append_report(args.output.with_suffix(".runs.jsonl"), run)
                    if ledger.reserved_usd >= settings.total_usage_usd:
                        break
            candidates.append(
                {
                    "model": endpoint.model,
                    "provider": endpoint.provider,
                    "summary": summarize(suite, runs, repetitions=repetitions),
                }
            )
        output = {
            "prompt_version": PROMPT_VERSION,
            "prompt_fingerprint": configuration_fingerprint({"prompt": SYSTEM_PROMPT}),
            "case_set_fingerprint": configuration_fingerprint(suite.model_dump(mode="json")),
            "config_fingerprint": configuration_fingerprint(settings.model_dump(mode="json")),
            "suite": suite.reference,
            "purpose": suite.purpose,
            "case_fingerprints": [case_fingerprint(c) for c in suite.cases],
            "candidates": candidates,
            "reserved_campaign_usd": str(ledger.reserved_usd),
            "selection_automatic": False,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
        return output


def case_fingerprint(case) -> str:
    # Bind geographic/company inputs, not random draft IDs/timestamps or case labels.
    order = case.request.order
    inputs = {key: getattr(order, key) for key in ("original_address", "clarified_address")}
    inputs["map_link"] = str(order.map_link) if order.map_link else None
    inputs["country_context"] = case.request.country_context
    inputs["company_geography"] = (
        case.request.company_geography.model_dump(mode="json")
        if case.request.company_geography
        else None
    )
    return configuration_fingerprint(inputs)


def parser():
    cli = argparse.ArgumentParser(description="WASEL Stage 1 geography tools")
    cli.add_argument("--settings", type=Path, required=True)
    cli.add_argument("--credentials-file", type=Path)
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("config-check", "doctor", "budget-init", "budget-status"):
        commands.add_parser(name)
    resolve = commands.add_parser("resolve")
    resolve.add_argument("--request", type=Path, required=True)
    resolve.add_argument("--candidate", type=int, choices=range(3), default=0)
    resolve.add_argument("--synthetic-input", action="store_true", required=True)
    for name in ("screen", "pilot", "evaluate"):
        command = commands.add_parser(name)
        command.add_argument("--suite", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--candidate", type=int, choices=range(3), default=0)
        command.add_argument("--synthetic-input", action="store_true", required=True)
        command.add_argument("--screening-report", type=Path)
    return cli


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.credentials_file:
            load_credentials_file(args.credentials_file)
        settings = load_geo_settings(args.settings)
        if hasattr(args, "candidate") and args.candidate >= len(settings.candidates):
            raise ValueError("candidate_not_configured")
        if args.command == "config-check":
            output = {"valid": True, "dataset": settings.dataset, "network_calls": 0}
        elif args.command == "doctor":
            output = {
                "credentials_present": {
                    name: bool(os.environ.get(name))
                    for name in (
                        "OPENROUTER_API_KEY",
                        "GOOGLE_MAPS_API_KEY",
                    )
                },
                "pricing_checked": settings.pricing_checked_at is not None,
                "provider_terms_checked": settings.provider_terms_checked,
                "usage_ledger_exists": settings.usage_ledger.is_file(),
                "network_calls": 0,
            }
        elif args.command == "budget-init":
            UsageLedger.initialize(settings.usage_ledger, settings.total_usage_usd)
            output = {"initialized": True, "limit_usd": str(settings.total_usage_usd)}
        elif args.command == "budget-status":
            ledger = UsageLedger(settings.usage_ledger, settings.total_usage_usd)
            output = {
                "reserved_upper_usd": str(ledger.reserved_usd),
                "limit_usd": str(ledger.limit_usd),
            }
        else:
            output = asyncio.run(live_command(args, settings))
        # ASCII escapes preserve JSON values even on a legacy-encoded stdout.
        print(json.dumps(output, ensure_ascii=True))
        return 0
    except ValidationError as error:
        # Pydantic's normal error text may contain input values; never print it.
        print(
            json.dumps(
                {
                    "error": "invalid_input",
                    "fields": [".".join(map(str, e["loc"])) for e in error.errors()],
                }
            ),
            file=sys.stderr,
        )
    except (ValueError, OSError, sqlite3.Error):
        print(
            json.dumps(
                {
                    "error": "setup_or_report_failure",
                    "hint": "run doctor; check configuration, inputs and writable output paths",
                }
            ),
            file=sys.stderr,
        )
    return 1
