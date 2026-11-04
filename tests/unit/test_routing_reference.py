"""Synthetic reference/service selection; no external geography or company facts."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from wasel_core.domain.enums import ParcelService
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
    ("service", "weight", "branch", "route"),
    [
        ("normal", None, "B-normal", "R2"),
        ("bulky_heavy", None, "B-heavy", "R3"),
        ("normal", "99", "B-normal", "R2"),
        ("bulky_heavy", "0.001", "B-heavy", "R3"),
    ],
)
def test_explicit_service_selects_assignment_independently_of_weight(
    sample_order, service, weight, branch, route
):
    snapshot = reference().snapshot_for(
        sample_order.model_copy(
            update={
                "weight_kg": Decimal(weight) if weight else None,
                "parcel_service": ParcelService(service),
            }
        )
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
    area = reference().snapshot_for(sample_order).areas[0]
    assert area.name.startswith("Fixture Area Alpha") and not area.assignments
    assert "Is the parcel bulky or heavy?" in area.description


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
    normal = sample_order.model_copy(update={"parcel_service": ParcelService.NORMAL})
    heavy = sample_order.model_copy(update={"parcel_service": ParcelService.BULKY_HEAVY})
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
    assert "test-source:4" in {a.reference for a in ref.snapshot_for(order).areas}


@pytest.mark.parametrize("service", [None, *ParcelService])
@pytest.mark.parametrize("weight", [None, "0.01", "10", "10.01", "100"])
def test_sole_assignment_covers_both_categories_and_unknown(sample_order, service, weight):
    order = sample_order.model_copy(
        update={
            "parcel_service": service,
            "weight_kg": Decimal(weight) if weight else None,
        }
    )
    ref = reference(payload(assignment(2)))
    assert ref.snapshot_for(order).areas[0].assignments[0].route_id == "R2"
    assert ref.references_for(order, order.original_address) == ("test-source:2",)


@pytest.mark.parametrize("service", [None, ParcelService.UNKNOWN])
@pytest.mark.parametrize("weight", [None, "0.01", "10", "10.01", "100"])
def test_unknown_dual_service_keeps_area_but_no_assignment(sample_order, service, weight):
    order = sample_order.model_copy(
        update={
            "parcel_service": service,
            "weight_kg": Decimal(weight) if weight else None,
        }
    )
    ref = reference()
    area = ref.snapshot_for(order).areas[0]
    assert area.name.startswith("Fixture Area Alpha") and not area.assignments
    assert "unknown" in area.description and "operations review" in area.description
    assert ref.references_for(order, order.original_address) == (area.reference,)
    request = GeoResolutionRequest(
        order=order, country_context="LB", company_geography=ref.snapshot_for(order)
    )
    partial = GeoResolution(
        draft_id=order.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(order, country_code="LB"),
        status="unresolved",
        evaluated_at=utc_now(),
        locality=area.name,
        reasons=("missing_mapping",),
        evidence_references=(area.reference,),
        mapping_version=ref.version,
    )
    assert request.accepts_result(partial) and partial.needs_operations_review
    assert not request.accepts_result(
        partial.model_copy(update={"branch_id": "B-normal", "route_id": "R2"})
    )


def test_new_selection_invalidates_former_weight_policy_mapping_version(sample_order):
    import hashlib

    ref = reference()
    legacy_binding = json.dumps(
        {"data": ref.data.model_dump(mode="json"), "policy": ref.policy.model_dump(mode="json")},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    old_version = ref.data.version + ":" + hashlib.sha256(legacy_binding.encode()).hexdigest()
    assert ref.version != old_version
    # The old config keyword is accepted, documented as ignored, never a fallback.
    assert RoutingPolicy(dual_service_group="Test group").bulky_above_kg is None


def test_company_context_corrobates_same_named_areas(sample_order):
    first = assignment(2, area="Marj", context="Riyaq")
    first["route_name"] = "Marj · Bar Elias"
    second = assignment(4, area="Marj", context="Keserwan")
    ref = reference(payload(first, second))
    assert ref._candidates("Riyaq, Marj")[0] == ("Riyaq", "Marj")
    assert ref.references_for(sample_order, "Bar Elias") == ("test-source:2",)


def test_exact_city_does_not_hide_fuzzy_specific_area():
    ref = reference(payload(assignment(2, area="Broad City"), assignment(4, area="Specific Place")))
    assert ("Test group", "Specific Place") in ref._candidates("Broad City, Specific Plase")


@pytest.mark.parametrize("area", ["Daoura - دورة", "Daoura"])
@pytest.mark.parametrize(
    "service", [None, ParcelService.UNKNOWN, ParcelService.NORMAL, ParcelService.BULKY_HEAVY]
)
def test_dora_conflict_keeps_exact_area_first_and_explicit_service(sample_order, area, service):
    exact = "Hasbaiya el Metn - حاصبيّا المتن"
    ref = reference(
        payload(
            assignment(2, area=area),
            assignment(3, area=area, service="bulky"),
            assignment(4, area=exact),
        )
    )
    order = sample_order.model_copy(
        update={
            "original_address": "Alley Hasbaiya el Metn - حاصبيّا المتن\nDora Highway",
            "parcel_service": service,
            "weight_kg": Decimal("1"),
        }
    )
    snapshot = ref.snapshot_for(order)
    assert [a.name for a in snapshot.areas] == [exact, area]
    assert not snapshot.coverage_complete
    assignments = snapshot.areas[1].assignments
    if service in (None, ParcelService.UNKNOWN):
        assert assignments == ()
    else:
        assert len(assignments) == 1
        assert assignments[0].branch_id == (
            "B-normal" if service == ParcelService.NORMAL else "B-heavy"
        )
        assert assignments[0].route_id == ("R2" if service == ParcelService.NORMAL else "R3")
    assert ref.references_for(order, "Dora Highway") == (
        "test-source:3" if service == ParcelService.BULKY_HEAVY else "test-source:2",
    )


@pytest.mark.parametrize(
    ("area", "query"), [("Dora", "Daoura"), ("Daoura", "Doura"), ("Doura", "Dora")]
)
def test_latin_vowel_folding_is_symmetric(area, query):
    assert reference(payload(assignment(2, area=area)))._candidates(query) == [("Test group", area)]


@pytest.mark.parametrize("address", ["Main Road", "Near Mall", "East Side", "West Road"])
def test_short_address_words_do_not_fuzzy_match_area_labels(address):
    ref = reference(
        payload(
            *(
                assignment(i, area=area)
                for i, area in enumerate(
                    ["Daoura - دورة", "Moin", "Roud", "Neer", "Mell", "Est", "Sidi", "Wast"], 2
                )
            )
        )
    )
    assert ref._candidates(address) == []


def test_vowel_folding_preserves_sanitized_r3_r4_negative_controls():
    data = json.loads(
        (Path(__file__).parents[1] / "fixtures/talabetak_candidate_baseline.json").read_text(
            encoding="utf-8"
        )
    )
    ref = RoutingReference(
        RoutingData.model_validate(data["routing_reference"]),
        RoutingPolicy.model_validate(data["routing_policy"]),
    )
    controls = [
        case
        for case in data["cases"]
        if case["bucket"] in ("R3", "R4") and case["desired_outcome"].get("no_match")
    ]
    assert controls
    for case in controls:
        assert ref._candidates(case["inputs"]["original_address"]) == []
