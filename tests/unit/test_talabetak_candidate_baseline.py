"""Frozen history plus explicit reviewed expectations; remaining misses stay visible."""

import json
import runpy
import socket
from decimal import Decimal
from pathlib import Path

import pytest

API = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/talabetak_candidate_baseline.py")
)
DATA = API["load_fixture"]()
CASES = DATA["cases"]


@pytest.fixture
def catalog():
    with API["offline_boundary"]():
        yield API["reference"](DATA["routing_reference"], DATA["routing_policy"])


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["bucket"] + ":" + c["id"])
def test_reviewed_current_contract_and_invariants(case, catalog):
    assert API["observe"](case, catalog) == case.get("current_baseline", case["observed_baseline"])
    if "exact_decimal" in case:
        order = API["draft"](case)
        assert isinstance(order.order_price, Decimal)
        assert order.order_price.as_tuple() == Decimal(case["exact_decimal"]).as_tuple()
    if case["contract"] != "routing":
        return
    components = case["source_components"]
    original = "\n".join(
        components[name]["text"]
        for name in ("dropdown_locality", "free_text_address")
        if components[name]["text"]
    )
    assert case["inputs"]["original_address"] == original
    assert case["inputs"]["clarified_address"] == (components["delivery_note"]["text"] or None)
    assert all(value["provenance"] for value in components.values())
    order = API["draft"](case)
    snapshot = catalog.snapshot_for(order)
    assert snapshot.coverage_complete is False
    assert len(snapshot.areas) <= DATA["routing_policy"]["candidate_limit"]
    if case["bucket"] == "R3":
        assert all(a.name != case.get("excluded_area") for a in snapshot.areas)
        if "forbidden_route" in case:
            assert all(
                assignment.route_id != case["forbidden_route"]
                for area in snapshot.areas
                for assignment in area.assignments
            )
    if case["desired_outcome"].get("no_match"):
        # Independently exercise actual exact + fuzzy retrieval, not just the recorded output.
        assert catalog._candidates(original) == []
        assert snapshot.areas == ()


def test_report_disaggregates_every_bucket_and_preserves_known_gaps(catalog):
    report = API["evaluate"](DATA, catalog, "minimal_ci_slice")
    assert report["areas"] == 11
    assert set(report["buckets"]) == {
        "P1",
        "P2",
        "P3",
        "M1",
        "M2",
        "M3",
        "M4",
        "F1",
        "F2",
        "F3",
        "R1",
        "R2",
        "R3",
        "R4",
    }
    assert all(row["matches_current_baseline"] for row in report["cases"])
    retrieval_revisions = {"SYN-ORD-092"}
    changed = {
        "SYN-ORD-034",
        "SYN-ORD-036",
        "SYN-ORD-038",
        "SYN-ORD-040",
        "SYN-ORD-042",
        "SYN-ORD-063",
        "SYN-ORD-064",
        "SYN-ORD-073",
        "SYN-ORD-076",
        "SYN-ORD-078",
        "SYN-ORD-080",
        "SYN-ORD-082",
        "SYN-ORD-089",
    }
    policy_revisions = {"SYN-ORD-085", "SYN-ORD-086", "SYN-ORD-088", "SYN-ORD-096"}
    assert {
        c["id"] for c in CASES if "current_baseline" in c
    } == changed | policy_revisions | retrieval_revisions
    assert (
        set(report["historical_difference_ids"]) == changed | policy_revisions | retrieval_revisions
    )
    assert set(report["policy_revision_ids"]) == policy_revisions
    assert set(report["historical_gaps_resolved"]) == changed
    assert not report["unexpected_difference_ids"]
    assert set(report["historical_gap_ids"]) == changed | set(report["remaining_gaps"])
    for row in report["cases"]:
        assert row["matches_frozen_baseline"] == (
            row["id"] not in changed | policy_revisions | retrieval_revisions
        )
    assert set(report["remaining_gaps"]) == set()
    contextual = next(row for row in report["cases"] if row["id"] == "SYN-ORD-064")
    assert contextual["measurement_scope"] == "grounded_value_with_supplied_price_context"
    assert contextual["historical_observation"] == {"status": "accepted", "result": "25"}
    assert contextual["observed"]["status"] == "rejected"
    for bucket, historical, current in [("P2", 5, 10), ("M3", 1, 3), ("F2", 1, 2), ("F3", 4, 8)]:
        assert report["buckets"][bucket]["historical_desired_hits"] == historical
        assert report["buckets"][bucket]["desired_hits"] == current
    assert report["buckets"]["R2"]["historical_desired_hits"] == 3
    assert report["buckets"]["R2"]["desired_hits"] == 4
    assert report["buckets"]["R2"]["metrics"]["both_side_conflict_recall"]["sum"] == 4
    assert report["buckets"]["R4"]["metrics"]["verified_no_match"]["sum"] == 2
    assert "overall_score" not in report


@pytest.mark.parametrize(
    "operation",
    [
        lambda: socket.socket(),
        lambda: socket.create_connection(("127.0.0.1", 80)),
        lambda: socket.getaddrinfo("example.invalid", 80),
    ],
)
def test_offline_boundary_rejects_even_loopback_and_dns(operation):
    with API["offline_boundary"](), pytest.raises(AssertionError, match="forbidden"):
        operation()


def test_fixture_is_self_contained_and_labels_authority_without_private_dependencies():
    assert DATA["route_authority"] == {
        "status": "owner_curated_test_reference",
        "source": "v7 Notes!A1",
        "draft_date": "2026-10-18",
        "T006": "open",
    }
    assert len({c["id"] for c in CASES}) == len(CASES)
    assert all(c["id"].startswith("SYN-ORD-") for c in CASES)
    assert len(DATA["sources"]) == 3
    assert all(len(s["sha256"]) == 64 for s in DATA["sources"])
    assert DATA["routing_reference"]["coverage_complete"] is False
    # Full private catalog is never loaded by these tests, even if an opt-in env var exists.
    assert DATA["routing_reference"]["counts"]["retained_assignments"] == 14
    assert "scratch/" not in json.dumps(DATA)
