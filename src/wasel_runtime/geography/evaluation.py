"""Reference-driven scoring; no model judges its own accuracy or supplies ground truth."""

import math
import statistics
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, model_validator

from wasel_core.domain.enums import GeoResolutionStatus
from wasel_core.domain.geographic_resolution import GeoResolutionRequest
from wasel_core.domain.records import Record, Text

EXPECTED_FIELDS = {"locality", "country_code", "branch_id", "route_id", "zone_id"}


class ReferenceCase(Record):
    reference: Text
    request: GeoResolutionRequest
    expected_status: GeoResolutionStatus
    expected_fields: dict[str, str | None]
    acceptable_localities: tuple[Text, ...] = ()
    expected_reasons: tuple[Text, ...] = ()
    sources: Annotated[tuple[Text, ...], Field(min_length=1)]
    evidence_fault: Literal["none", "unavailable", "invalid_binding"] = "none"
    required_evidence: StrictBool = False

    @model_validator(mode="after")
    def check_expectations(self) -> Self:
        if not set(self.expected_fields) <= EXPECTED_FIELDS:
            raise ValueError("unsupported expected geographic field")
        if self.expected_status == GeoResolutionStatus.RESOLVED and any(
            not self.expected_fields.get(key) for key in ("locality", "branch_id", "route_id")
        ):
            raise ValueError("resolved reference needs expected locality, branch and route")
        return self


class ReferenceSuite(Record):
    reference: Text
    purpose: Literal["screening", "development", "final"]
    independent_reference_reviewed: StrictBool = False
    synthetic_company_data: Literal[True]
    cases: Annotated[tuple[ReferenceCase, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def check_cases(self) -> Self:
        if len({case.reference for case in self.cases}) != len(self.cases):
            raise ValueError("case references must be distinct")
        if self.purpose == "final" and len(self.cases) < 30:
            raise ValueError("final evaluation requires at least thirty held-out cases")
        return self


def _normal(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def score_case(case: ReferenceCase, result) -> dict:
    matches = {}
    for key, expected in case.expected_fields.items():
        actual = getattr(result, key)
        if key == "locality" and actual is not None and expected is not None:
            matches[key] = _normal(actual) in {
                _normal(v) for v in (expected, *case.acceptable_localities)
            }
        else:
            matches[key] = actual == expected
    evidence_match = not case.required_evidence or any(
        ref.startswith("google:place:") for ref in result.evidence_references
    )
    reason_match = set(case.expected_reasons) <= {r.value for r in result.reasons}
    status_match = result.status == case.expected_status
    bound = case.request.accepts_result(result)
    critical = []
    if not bound:
        critical.append("invalid_result_binding_or_assignment")
    if result.status == GeoResolutionStatus.RESOLVED and (
        not status_match or not all(matches.values()) or not evidence_match
    ):
        critical.append("unsupported_or_incorrect_resolution")
    return {
        "case_reference": case.reference,
        "expected_status": case.expected_status.value,
        "actual_status": result.status.value,
        "status_correct": status_match,
        "field_correctness": matches,
        "reasons_correct": reason_match,
        "critical_errors": critical,
        "evidence_correct": evidence_match,
        "correct": status_match
        and all(matches.values())
        and reason_match
        and bound
        and evidence_match,
        "evidence_fault": case.evidence_fault,
    }


def summarize(suite: ReferenceSuite, runs: list[dict], *, repetitions: int) -> dict:
    completed = [r for r in runs if r.get("score") is not None]
    scores = [r["score"] for r in completed]
    resolvable = [s for s in scores if s["expected_status"] == "resolved"]
    other = [s for s in scores if s["expected_status"] != "resolved"]
    resolved_correct = sum(s["correct"] for s in resolvable)
    critical = sum(len(s["critical_errors"]) for s in scores)
    expected_runs = len(suite.cases) * repetitions
    case_runs = Counter(r["score"]["case_reference"] for r in completed)
    report_complete = (
        len(completed) == expected_runs
        and case_runs == Counter({c.reference: repetitions for c in suite.cases})
    ) and all(r.get("diagnostic_saved") for r in runs)
    elapsed = [r["diagnostic"]["elapsed_seconds"] for r in completed if r.get("diagnostic")]
    groups = defaultdict(list)
    for r in completed:
        groups[r["score"]["case_reference"]].append(r["result_fingerprint"])
    inconsistent = [key for key, values in groups.items() if len(set(values)) > 1]
    google_requests = sum(
        e.get("provider")
        in {"places.googleapis.com", "maps.googleapis.com", "mapstools.googleapis.com"}
        for r in completed
        for e in (r.get("diagnostic") or {}).get("events", [])
        if e.get("kind") == "http"
    )
    google_findings = sum(
        e.get("findings", 0)
        for r in completed
        for e in (r.get("diagnostic") or {}).get("events", [])
        if e.get("kind") == "evidence" and e.get("provider") == "google"
    )
    events = [e for r in completed for e in (r.get("diagnostic") or {}).get("events", [])]
    model_events = [e for e in events if e.get("kind") == "model"]
    costs = [
        Decimal(e["reported_cost_usd"])
        for e in model_events
        if e.get("reported_cost_usd") is not None
    ]
    http_events = [e for e in events if e.get("kind") == "http"]
    reserved = [Decimal(e["reserved_upper_usd"]) for e in http_events]
    model_reserved = [
        Decimal(e["reserved_upper_usd"])
        for e in http_events
        if e.get("provider") == "openrouter.ai"
    ]
    # Live calls plus references are still a tested sample, never production proof.
    passed = (
        suite.purpose == "final"
        and suite.independent_reference_reviewed
        and repetitions >= 3
        and report_complete
        and critical == 0
        and len(resolvable) > 0
        and resolved_correct / len(resolvable) >= 0.9
        and all(s["correct"] for s in other)
        and google_requests > 0
        and google_findings > 0
        and all(
            any(e.get("kind") == "model" for e in (r.get("diagnostic") or {}).get("events", []))
            for r in completed
        )
    )
    return {
        "suite_reference": suite.reference,
        "purpose": suite.purpose,
        "case_count": len(suite.cases),
        "repetitions": repetitions,
        "expected_runs": expected_runs,
        "completed_runs": len(completed),
        "required_evidence_complete": report_complete,
        "resolvable_correct": resolved_correct,
        "resolvable_runs": len(resolvable),
        "resolvable_accuracy": resolved_correct / len(resolvable) if resolvable else None,
        "other_correct": sum(s["correct"] for s in other),
        "other_runs": len(other),
        "observed_critical_errors": critical,
        "inconsistent_cases": inconsistent,
        "median_seconds": statistics.median(elapsed) if elapsed else None,
        "p95_seconds": sorted(elapsed)[max(0, math.ceil(len(elapsed) * 0.95) - 1)]
        if elapsed
        else None,
        "google_http_requests": google_requests,
        "google_findings": google_findings,
        "evidence_status_counts": dict(
            Counter(e.get("status") for e in events if e.get("kind") == "evidence")
        ),
        "evidence_retries": sum(e.get("kind") == "evidence_retry" for e in events),
        "dependency_http_seconds": {
            provider: sum(
                e["elapsed_seconds"] for e in http_events if e.get("provider") == provider
            )
            for provider in {e.get("provider") for e in http_events}
        },
        "reserved_http_upper_total_usd": str(sum(reserved, Decimal("0"))) if reserved else None,
        "model_reserved_upper_total_usd": str(sum(model_reserved, Decimal("0")))
        if model_reserved
        else None,
        "model_reserved_minus_reported_usd": str(sum(model_reserved, Decimal("0")) - sum(costs))
        if model_reserved and len(costs) == len(model_reserved)
        else None,
        "evidence_reported_cost_usd": None,
        "status_counts": dict(Counter(s["actual_status"] for s in scores)),
        "failure_codes": dict(Counter(e["code"] for e in events if e.get("code"))),
        "model_successful_calls": len(model_events),
        "model_attempts": sum(
            (r.get("diagnostic") or {}).get("model_attempts", 0) for r in completed
        ),
        "evidence_lookups": sum(
            (r.get("diagnostic") or {}).get("evidence_lookups", 0) for r in completed
        ),
        "output_corrections": sum(
            (r.get("diagnostic") or {}).get("output_corrections", 0) for r in completed
        ),
        "model_retries": sum(
            (r.get("diagnostic") or {}).get("model_retries", 0) for r in completed
        ),
        "prompt_tokens_known_total": sum(e.get("prompt_tokens") or 0 for e in model_events)
        if any(e.get("prompt_tokens") is not None for e in model_events)
        else None,
        "completion_tokens_known_total": sum(e.get("completion_tokens") or 0 for e in model_events)
        if any(e.get("completion_tokens") is not None for e in model_events)
        else None,
        "cache_tokens_known_total": sum(e.get("cached_tokens") or 0 for e in model_events)
        if any(e.get("cached_tokens") is not None for e in model_events)
        else None,
        "token_usage_reported_calls": sum(
            e.get("prompt_tokens") is not None and e.get("completion_tokens") is not None
            for e in model_events
        ),
        "model_reported_cost_known_total_usd": str(sum(costs, Decimal("0"))) if costs else None,
        "cost_reported_calls": len(costs),
        "acceptance_passed": passed,
        "production_accuracy_claimed": False,
    }
