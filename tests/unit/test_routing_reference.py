"""Synthetic reference/service selection; no external geography or company facts."""

import json
from decimal import Decimal

import pytest
from pydantic import ValidationError

from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.geographic_resolution import GeoResolutionRequest
from wasel_core.domain.records import utc_now
from wasel_runtime.routing_reference import RoutingData, RoutingPolicy, RoutingReference


def assignment(
    row, area="Fixture Area Alpha - منطقة الاختبار", service="normal", context="Test group"
):
    return {
        "reference": f"test-source:{row}",
        "area": area,
        "area_context": context,
        "service": service,
        "branch_id": "B-heavy" if service == "bulky" else "B-normal",
        "branch_name": "Test branch",
        "route_id": f"R{row}",
        "route_name": "Test route",
        "source_row": row,
    }


def payload(*rows):
    rows = rows or (
        assignment(2),
        assignment(3, service="bulky"),
        assignment(4, area="Fixture Area Solo"),
    )
    return {
        "version": "test-reference-v1",
        "status": "owner_curated_test_reference",
        "source_sha256": "a" * 64,
        "source_sheet": "Test source",
        "coverage_complete": False,
        "policy": {},
        "counts": {
            "retained_assignments": len(rows),
            "retained_areas": len({(r["area_context"], r["area"]) for r in rows}),
        },
        "assignments": rows,
    }


def reference(data=None, **settings):
    return RoutingReference(
        RoutingData.model_validate(data or payload()),
        RoutingPolicy(dual_service_group="Test group", bulky_above_kg="10", **settings),
    )


def test_written_article_is_optional_for_candidate_retrieval(sample_order):
    ref = reference(payload(assignment(2, area="El Fixtureville - الاختبار")))
    for address in ("Fixtureville, Building 4", "اختبار بناية ٤"):
        order = sample_order.model_copy(
            update={"original_address": address, "weight_kg": Decimal("1")}
        )
        assert ref.snapshot_for(order).areas[0].name == "El Fixtureville - الاختبار"


@pytest.mark.parametrize(
    ("weight", "branch", "route"),
    [
        ("0.001", "B-normal", "R2"),
        ("10", "B-normal", "R2"),
        ("10.0001", "B-heavy", "R3"),
    ],
)
def test_weight_boundary_selects_only_eligible_assignment(sample_order, weight, branch, route):
    snapshot = reference().snapshot_for(
        sample_order.model_copy(update={"weight_kg": Decimal(weight)})
    )
    assert len(snapshot.areas) == 1
    assert snapshot.areas[0].assignments[0].branch_id == branch
    assert snapshot.areas[0].assignments[0].route_id == route
    assert not snapshot.coverage_complete


@pytest.mark.parametrize("context", ["Test group", "Outside test group"])
def test_sole_route_applies_to_heavy_order_in_every_context(sample_order, context):
    item = assignment(2, context=context)
    snapshot = reference(payload(item)).snapshot_for(
        sample_order.model_copy(update={"weight_kg": Decimal("99")})
    )
    assert snapshot.areas[0].assignments[0].route_id == "R2"


@pytest.mark.parametrize("address", ["منطقة الاختبار, مبنى أ", "Fixture Area Alpha, building A"])
def test_bilingual_name_candidates_preserve_source_and_inputs(sample_order, address):
    order = sample_order.model_copy(update={"original_address": address, "weight_kg": Decimal("1")})
    snapshot = reference().snapshot_for(order)
    assert snapshot.areas[0].reference == "test-source:2"
    assert order.original_address == address


def test_unknown_area_is_partial_empty_context_not_outside_coverage(sample_order):
    order = sample_order.model_copy(
        update={"original_address": "Unknown destination xyz", "weight_kg": Decimal("1")}
    )
    snapshot = reference().snapshot_for(order)
    assert not snapshot.areas and not snapshot.coverage_complete


def test_missing_weight_is_not_classified_as_normal(sample_order):
    with pytest.raises(ValueError, match="weight is required"):
        reference().snapshot_for(sample_order)


def test_source_and_policy_change_mapping_version(sample_order):
    original = reference()
    changed = payload()
    changed["assignments"][0]["route_id"] = "other-route"
    assert original.version != reference(changed).version
    changed_policy = RoutingReference(
        original.data, RoutingPolicy(dual_service_group="Test group", bulky_above_kg="20")
    )
    assert original.version != changed_policy.version


def test_old_normal_result_cannot_match_new_heavy_request(sample_order):
    normal = sample_order.model_copy(update={"weight_kg": Decimal("10")})
    heavy = sample_order.model_copy(update={"weight_kg": Decimal("11")})
    catalog = reference()
    old = GeoResolution(
        draft_id=normal.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(normal, country_code="LB"),
        status="resolved",
        evaluated_at=utc_now(),
        locality="Fixture Area Alpha",
        branch_id="B-normal",
        route_id="R2",
        evidence_references=("test-source:2",),
        mapping_version=catalog.version,
    )
    assert GeoResolutionRequest(
        order=normal, country_context="LB", company_geography=catalog.snapshot_for(normal)
    ).accepts_result(old)
    assert not GeoResolutionRequest(
        order=heavy, country_context="LB", company_geography=catalog.snapshot_for(heavy)
    ).accepts_result(old)


@pytest.mark.parametrize(
    "mutation", ["complete", "count", "duplicate", "outside", "missing-normal"]
)
def test_invalid_reference_fails_instead_of_becoming_absent_mapping(mutation):
    raw = payload()
    if mutation == "complete":
        raw["coverage_complete"] = True
    if mutation == "count":
        raw["counts"]["retained_assignments"] = 99
    if mutation == "duplicate":
        raw["assignments"][1]["service"] = "normal"
    if mutation == "outside":
        raw["assignments"][1]["area_context"] = "Outside test group"
    if mutation == "missing-normal":
        raw["assignments"][0]["area"] = "Different area"
    with pytest.raises((ValueError, ValidationError)):
        reference(raw)


def test_file_loader_and_bounded_context(tmp_path, sample_order):
    raw = payload(*[assignment(index + 2, area=f"Shared area {index}") for index in range(12)])
    path = tmp_path / "reference.json"
    path.write_text(json.dumps(raw))
    catalog = RoutingReference.load(
        path, RoutingPolicy(dual_service_group="Test group", bulky_above_kg="10", candidate_limit=3)
    )
    order = sample_order.model_copy(
        update={
            "original_address": (
                "Shared area 1 and Shared area 2 and Shared area 3 and Shared area 4"
            ),
            "weight_kg": Decimal("1"),
        }
    )
    assert len(catalog.snapshot_for(order).areas) == 3


def test_evidence_research_preserves_initial_candidate_and_adds_reference_area(sample_order):
    ref = reference(
        payload(
            assignment(2, area="Broad City"),
            assignment(4, area="Specific Place"),
        )
    )
    order = sample_order.model_copy(
        update={"original_address": "Broad City, mysterious landmark", "weight_kg": Decimal("1")}
    )
    initial = ref.snapshot_for(order)
    expanded = ref.snapshot_for(order, evidence_text="Specific Place, Broad City")
    assert [a.reference for a in initial.areas] == ["test-source:2"]
    assert {a.reference for a in expanded.areas} == {"test-source:2", "test-source:4"}
    assert expanded.mapping_version == initial.mapping_version
    assert not expanded.coverage_complete


def test_individual_clue_search_finds_specific_area_despite_broad_exact_match(sample_order):
    ref = reference(
        payload(
            assignment(2, area="Broad City"),
            assignment(4, area="Specific Place"),
        )
    )
    order = sample_order.model_copy(
        update={"original_address": "Broad City, Specific Plase", "weight_kg": Decimal("1")}
    )
    assert ref.references_for(order, "Broad City") == ("test-source:2",)
    assert "test-source:4" in ref.references_for(order, "Specific Plase")
    assert "test-source:4" not in {a.reference for a in ref.snapshot_for(order).areas}
