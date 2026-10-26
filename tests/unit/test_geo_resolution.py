from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.domain import (
    CanonicalOrderDraft,
    GeoResolution,
    GeoResolutionReason,
    GeoResolutionStatus,
)


@pytest.fixture
def order():
    return CanonicalOrderDraft.model_validate(
        {
            "merchant_id": "00127",
            "created_by": "merchant-127",
            "entry_mode": "merchant",
            "source_channel": "whatsapp",
            "customer_name": "Maya Hassan",
            "customer_phone": "+96170123456",
            "original_address": "  الحمرا، بناية A، طابق ٢، اتصل قبل الوصول  ",
            "clarified_address": "Hamra, building A, floor 2, call before arrival",
            "map_link": "https://maps.example/pin?location=123#supplied",
            "order_price": "0",
        }
    )


@pytest.fixture
def result_data(order):
    return {
        "draft_id": order.draft_id,
        "input_fingerprint": GeoResolution.fingerprint_for(order, country_code="LB"),
        "status": "resolved",
        "locality": "الحمرا / Hamra",
        # Synthetic identifiers; these are not verified company mappings.
        "branch_id": "001",
        "route_id": "route-example",
        "evaluated_at": "2026-10-23T12:00:00+03:00",
    }


def test_resolved_result_round_trips_without_changing_order(order, result_data):
    original = order.model_dump_json()
    result = GeoResolution.model_validate(
        result_data
        | {
            "country_code": "LB",
            "zone_id": "zone-example",
            "mapping_version": "revision-1",
            "evidence_references": ["provider-result-17", "mapping-entry-9"],
        }
    )

    assert result.status == GeoResolutionStatus.RESOLVED
    assert result.branch_id == "001"
    assert not result.needs_operations_review
    assert result.matches_order(order, country_code="LB")
    assert result.evaluated_at == datetime(2026, 10, 23, 9, tzinfo=UTC)
    assert result.evaluated_at.tzinfo == UTC
    assert GeoResolution.model_validate_json(result.model_dump_json()) == result
    assert order.model_dump_json() == original


@pytest.mark.parametrize("field", ["draft_id", "input_fingerprint", "status", "evaluated_at"])
def test_evaluation_requires_identity_inputs_outcome_and_time(result_data, field):
    del result_data[field]
    with pytest.raises(ValidationError) as error:
        GeoResolution.model_validate(result_data)
    assert (field,) in [issue["loc"] for issue in error.value.errors()]


@pytest.mark.parametrize("field", ["locality", "branch_id", "route_id"])
def test_resolved_requires_locality_branch_and_route(result_data, field):
    del result_data[field]
    with pytest.raises(ValidationError, match="resolved requires"):
        GeoResolution.model_validate(result_data)


@pytest.mark.parametrize("partial", [{}, {"locality": "Hamra"}, {"branch_id": "001"}])
def test_unresolved_preserves_supported_partial_information(order, result_data, partial):
    data = {
        key: value
        for key, value in result_data.items()
        if key not in ("locality", "branch_id", "route_id")
    }
    result = GeoResolution.model_validate(
        data | partial | {"status": "unresolved", "reasons": ["missing_mapping"]}
    )

    assert result.needs_operations_review
    assert result.reasons == (GeoResolutionReason.MISSING_MAPPING,)
    for key, value in partial.items():
        assert getattr(result, key) == value
    assert result.matches_order(order, country_code="LB")
    # A result is separate: an uncertain destination does not invalidate the draft.
    assert CanonicalOrderDraft.model_validate_json(order.model_dump_json()) == order


def test_outside_coverage_can_retain_destination_and_assignments(result_data):
    result = GeoResolution.model_validate(
        result_data | {"status": "unresolved", "reasons": ["outside_coverage"]}
    )
    assert result.locality == result_data["locality"]
    assert result.needs_operations_review


def test_failed_lookup_needs_only_technical_reason_and_can_preserve_partial_data(result_data):
    result = GeoResolution.model_validate(
        result_data
        | {
            "status": "failed",
            "branch_id": None,
            "route_id": None,
            "reasons": ["provider_unavailable"],
        }
    )
    assert result.locality == result_data["locality"]
    assert result.needs_operations_review
    assert result.reasons == (GeoResolutionReason.PROVIDER_UNAVAILABLE,)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "unresolved"},
        {"status": "failed"},
        {"reasons": ["outside_coverage"]},
        {"status": "failed", "reasons": ["ambiguous_destination"]},
        {"status": "unresolved", "reasons": ["lookup_error"]},
        {"status": "unresolved", "reasons": ["invented_reason"]},
        {"status": "not_evaluated"},
    ],
)
def test_contradictory_outcomes_and_unknown_codes_are_rejected(result_data, changes):
    with pytest.raises(ValidationError):
        GeoResolution.model_validate(result_data | changes)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("locality", " "),
        ("branch_id", ""),
        ("branch_id", 1),
        ("route_id", "\t"),
        ("zone_id", " "),
        ("mapping_version", " "),
        ("evidence_references", [" "]),
        ("country_code", "lb"),
        ("country_code", "Lebanon"),
        ("input_fingerprint", " "),
        ("input_fingerprint", "g" * 64),
        ("input_fingerprint", "0" * 63),
        ("evaluated_at", datetime(2026, 10, 23)),
    ],
)
def test_invalid_values_are_rejected(result_data, field, value):
    with pytest.raises(ValidationError):
        GeoResolution.model_validate(result_data | {field: value})


@pytest.mark.parametrize(
    "field",
    [
        "latitude",
        "longitude",
        "candidates",
        "confidence",
        "operations_note",
        "original_address",
        "clarified_address",
        "map_link",
        "needs_operations_review",
        "geography_status",
        "routing_status",
        "resolution_id",
    ],
)
def test_result_excludes_order_inputs_and_unapproved_fields(result_data, field):
    with pytest.raises(ValidationError, match="Extra inputs"):
        GeoResolution.model_validate(result_data | {field: "unexpected"})


def test_snapshot_and_collections_are_immutable(result_data):
    result = GeoResolution.model_validate(result_data | {"evidence_references": ["record-1"]})
    with pytest.raises(ValidationError, match="frozen"):
        result.route_id = "another-route"
    assert isinstance(result.evidence_references, tuple)
    assert isinstance(result.reasons, tuple)


@pytest.mark.parametrize(
    "changes",
    [
        {"original_address": "Different town, building A"},
        {"original_address": "الحمرا، بناية A، طابق ٢، اتصل قبل الوصول"},
        {"clarified_address": None},
        {"clarified_address": "Hamra, building B"},
        {"map_link": None},
        {"map_link": "https://maps.example/other"},
    ],
)
def test_address_changes_make_result_stale(order, result_data, changes):
    result = GeoResolution.model_validate(result_data)
    edited = CanonicalOrderDraft.model_validate(order.model_dump() | changes)
    assert not result.matches_order(edited, country_code="LB")


@pytest.mark.parametrize("country_code", [None, "GB"])
def test_country_context_changes_make_result_stale(order, result_data, country_code):
    result = GeoResolution.model_validate(result_data)
    assert not result.matches_order(order, country_code=country_code)


def test_same_address_on_another_draft_does_not_match(order, result_data):
    result = GeoResolution.model_validate(result_data)
    other_order = CanonicalOrderDraft.model_validate(order.model_dump() | {"draft_id": uuid4()})
    assert not result.matches_order(other_order, country_code="LB")


def test_unrelated_order_edits_leave_result_current(order, result_data):
    result = GeoResolution.model_validate(result_data)
    edited = CanonicalOrderDraft.model_validate(
        order.model_dump()
        | {
            "parcel_count": 2,
            "customer_phone": "+442083661177",
            "order_price": "15",
            "currency": "USD",
            "updated_at": order.updated_at + timedelta(seconds=1),
        }
    )
    assert result.matches_order(edited, country_code="LB")


def test_fingerprint_is_stable_across_json_round_trips(order):
    restored = CanonicalOrderDraft.model_validate_json(order.model_dump_json())
    assert GeoResolution.fingerprint_for(restored, country_code="LB") == (
        GeoResolution.fingerprint_for(order, country_code="LB")
    )


def test_country_has_no_core_default_and_fingerprint_validates_context(order, result_data):
    result = GeoResolution.model_validate(result_data)
    assert result.country_code is None
    assert GeoResolution.fingerprint_for(order, country_code=None)
    with pytest.raises(ValidationError):
        GeoResolution.fingerprint_for(order, country_code="lb")
    with pytest.raises(TypeError):
        GeoResolution.fingerprint_for(order)


def test_evaluation_accepts_any_aware_timezone_and_requires_actual_time(result_data):
    timestamp = datetime(2026, 10, 23, 5, tzinfo=timezone(timedelta(hours=-4)))
    result = GeoResolution.model_validate(result_data | {"evaluated_at": timestamp})
    assert result.evaluated_at == datetime(2026, 10, 23, 9, tzinfo=UTC)


def test_missing_result_does_not_require_new_order_fields(order):
    assert "geo_resolution" not in CanonicalOrderDraft.model_fields
    with pytest.raises(ValidationError, match="Extra inputs"):
        CanonicalOrderDraft.model_validate(order.model_dump() | {"geo_resolution": None})
