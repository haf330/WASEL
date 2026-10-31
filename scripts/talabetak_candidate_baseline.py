"""Offline contract measurement. No extraction, model, provider or runtime changes.

Default: bundled sanitized slice. Full private reference requires --full-reference.
Reports are JSON on stdout; redirect them to ignored scratch, never raw data to Git.
"""

from __future__ import annotations

import argparse
import json
import socket
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.intake.grounding import check_price_context, grounded_value
from wasel_runtime.routing_reference import RoutingData, RoutingPolicy, RoutingReference

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/talabetak_candidate_baseline.json"


@contextmanager
def offline_boundary():
    """Fail closed on socket construction, DNS, or connection attempts, including loopback."""

    def forbidden(*args, **kwargs):
        raise AssertionError("Network/socket calls forbidden during baseline execution")

    with ExitStack() as stack:
        for name in ("socket", "create_connection", "getaddrinfo"):
            stack.enter_context(patch.object(socket, name, forbidden))
        yield


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def reference(data, policy):
    return RoutingReference(RoutingData.model_validate(data), RoutingPolicy.model_validate(policy))


def draft(case):
    inputs = case.get("inputs", {})
    values = {
        "draft_id": "00000000-0000-4000-8000-000000000001",
        "merchant_id": "SYN-MERCHANT-001",
        "created_by": "SYN-ACTOR-001",
        "entry_mode": "merchant",
        "source_channel": "whatsapp",
        "customer_name": "Synthetic Customer",
        "customer_phone": "+96170123456",
        "original_address": "Synthetic locality",
        "order_price": "0",
        "created_at": "2026-10-30T00:00:00Z",
        "updated_at": "2026-10-30T00:00:00Z",
    } | inputs
    return CanonicalOrderDraft.model_validate(
        values, context={"phone_region": "LB"} | case.get("context", {})
    )


def observe(case, catalog):
    try:
        if case["contract"] == "draft":
            order = draft(case)
            result = {
                "customer_phone": order.customer_phone,
                "order_price": str(order.order_price),
                "currency": order.currency.value if order.currency else None,
            }
        elif case["contract"] == "grounded_value":
            result = grounded_value(
                case["field"], case["value"], case["sources"], currency=case.get("currency")
            )
            if case["field"] == "order_price" and case.get("uncited_source_components"):
                # Measure the intake's supplied-context guard explicitly, while
                # retaining the historical citation-only observation unchanged.
                texts = [text for text, _ in case["sources"]] + list(
                    case["uncited_source_components"].values()
                )
                check_price_context(
                    result,
                    [dict(id=str(i), role="merchant", text=text) for i, text in enumerate(texts)],
                    currency=case.get("currency"),
                )
        else:
            snapshot = catalog.snapshot_for(draft(case))
            result = {
                "coverage_complete": snapshot.coverage_complete,
                "areas": [
                    {
                        "name": area.name,
                        "branch_id": area.assignments[0].branch_id if area.assignments else None,
                        "route_id": area.assignments[0].route_id if area.assignments else None,
                    }
                    for area in snapshot.areas
                ],
            }
        return {"status": "accepted", "result": result}
    except ValidationError as error:
        return {"status": "rejected", "error": error.errors()[0]["msg"]}
    except ValueError as error:
        return {"status": "rejected", "error": str(error)}


def metrics(case, observed, *, historical=False):
    desired = (
        case["desired_outcome"]
        if historical
        else case.get("current_desired_outcome", case["desired_outcome"])
    )
    hit = observed["status"] == desired["status"]
    result = observed.get("result")
    if "result" in desired:
        hit = hit and result == desired["result"]
    if "phone" in desired:
        hit = hit and isinstance(result, dict) and result["customer_phone"] == desired["phone"]
    if "amount" in desired:
        hit = hit and isinstance(result, dict) and result["order_price"] == desired["amount"]
        hit = hit and result["currency"] == desired["currency"]
    values = {}
    if case["contract"] == "routing" and observed["status"] == "accepted":
        areas = result["areas"]
        names = [a["name"] for a in areas]
        expected = desired.get("localities", [])
        if desired.get("unresolved_service"):
            values["unresolved_service"] = int(
                bool(areas) and all(a["route_id"] is None and a["branch_id"] is None for a in areas)
            )
            hit = hit and bool(values["unresolved_service"])
        if expected:
            values["locality_recall_at_1"] = sum(n in names[:1] for n in expected) / len(expected)
            values["locality_recall_at_k"] = sum(n in names for n in expected) / len(expected)
            hit = hit and all(n in names for n in expected)
            values["extra_candidates"] = sum(n not in expected for n in names)
        if "route" in desired:
            selected = [(a["route_id"], a["branch_id"]) for a in areas]
            pair = tuple(desired["route"])
            values["route_recall_at_1"] = int(pair in selected[:1])
            values["route_recall_at_k"] = int(pair in selected)
            hit = hit and pair in selected
            if case.get("dual_service"):
                values["dual_service_selection"] = int(pair in selected)
        if case["bucket"] == "R2":
            found = sum(n in names for n in expected)
            values["both_side_conflict_recall"] = int(found == len(expected))
            values["conflict_sides_recalled"] = found
            values["neither_side_recalled"] = int(found == 0)
            values["one_side_recalled"] = int(found == 1)
        if case["bucket"] == "R3":
            values["unexpected_candidates"] = len(areas)
            values["excluded_assignment_absent"] = int(
                all(a["route_id"] != case.get("forbidden_route") for a in areas)
                and case.get("excluded_area") not in names
            )
            hit = hit and values["excluded_assignment_absent"] == 1
            hit = hit and result["coverage_complete"] is False
            if case.get("excluded_area"):
                values["unexpected_fuzzy_candidates_on_excluded_area"] = len(areas)
        if desired.get("no_match"):
            values["verified_no_match"] = int(not areas)
            hit = hit and not areas
    return {"desired_hit": bool(hit), **values}


def evaluate(fixture, catalog, label):
    rows = []
    buckets = {}
    for case in fixture["cases"]:
        observed = observe(case, catalog)
        measured = metrics(case, observed)
        frozen = (
            case.get("observed_full_reference", case["observed_baseline"])
            if label == "opt_in_full_2525"
            else case["observed_baseline"]
        )
        current = case.get("current_baseline", frozen)
        historical_metrics = metrics(case, frozen, historical=True)
        rows.append(
            {
                "id": case["id"],
                "bucket": case["bucket"],
                "measurement_scope": (
                    "grounded_value_with_supplied_price_context"
                    if case.get("uncited_source_components")
                    else case["contract"]
                ),
                "observed": observed,
                "historical_observation": frozen,
                "matches_frozen_baseline": observed == frozen,
                "current_baseline": current,
                "policy_revision": case.get("current_policy_reason"),
                "current_desired_outcome": case.get(
                    "current_desired_outcome", case["desired_outcome"]
                ),
                "matches_current_baseline": observed == current,
                "historical_metrics": historical_metrics,
                "metrics": measured,
            }
        )
        group = buckets.setdefault(
            case["bucket"],
            {
                "cases": 0,
                "desired_hits": 0,
                "historical_desired_hits": 0,
                "historical_gap_ids": [],
                "historical_gaps_resolved": [],
                "known_gap_ids": [],
                "metrics": {},
            },
        )
        group["cases"] += 1
        group["desired_hits"] += measured["desired_hit"]
        group["historical_desired_hits"] += historical_metrics["desired_hit"]
        if not historical_metrics["desired_hit"]:
            group["historical_gap_ids"].append(case["id"])
            if measured["desired_hit"]:
                group["historical_gaps_resolved"].append(case["id"])
        if not measured["desired_hit"]:
            group["known_gap_ids"].append(case["id"])
        for name, value in measured.items():
            if name != "desired_hit":
                group["metrics"].setdefault(name, []).append(value)
    for group in buckets.values():
        group["desired_hit_rate"] = group["desired_hits"] / group["cases"]
        group["metrics"] = {
            name: {"sum": sum(values), "n": len(values), "mean": sum(values) / len(values)}
            for name, values in group["metrics"].items()
        }
    return {
        "reference": label,
        "areas": len(catalog.groups),
        "candidate_limit_k": catalog.policy.candidate_limit,
        "authority": "owner_curated_test_reference",
        "historical_application_commit": fixture["baseline_application_commit"],
        "policy_revision_ids": [r["id"] for r in rows if r["policy_revision"]],
        "historical_gap_ids": [i for g in buckets.values() for i in g["historical_gap_ids"]],
        "historical_gaps_resolved": [
            i for g in buckets.values() for i in g["historical_gaps_resolved"]
        ],
        "remaining_gaps": [i for g in buckets.values() for i in g["known_gap_ids"]],
        "historical_difference_ids": [r["id"] for r in rows if not r["matches_frozen_baseline"]],
        "unexpected_difference_ids": [r["id"] for r in rows if not r["matches_current_baseline"]],
        "buckets": buckets,
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-reference", type=Path)
    args = parser.parse_args()
    with offline_boundary():
        fixture = load_fixture()
        if args.full_reference:
            data = json.loads(args.full_reference.read_text(encoding="utf-8"))
            if data["source_sha256"] != fixture["routing_reference"]["source_sha256"]:
                raise ValueError("Full reference source digest differs from verified v7")
            if data["counts"]["retained_areas"] != 2525:
                raise ValueError("Expected the separately curated 2,525-area reference")
            label = "opt_in_full_2525"
        else:
            data = fixture["routing_reference"]
            label = "minimal_ci_slice"
        report = evaluate(fixture, reference(data, fixture["routing_policy"]), label)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["unexpected_difference_ids"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
