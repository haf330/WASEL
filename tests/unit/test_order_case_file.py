from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.domain import (
    CanonicalOrderDraft,
    GeoResolution,
    OrderCaseFile,
    OrderConfirmation,
    OrderSubmission,
    SubmissionStatus,
)

START = datetime(2026, 10, 23, 9, tzinfo=UTC)


@pytest.fixture
def order():
    return CanonicalOrderDraft(
        merchant_id="00127",
        created_by="merchant-account-127",
        entry_mode="merchant",
        source_channel="whatsapp",
        customer_name="Maya Hassan",
        customer_phone="+96170123456",
        original_address="Hamra, building A, floor 2",
        order_price="20.1234500",
        currency="USD",
        created_at=START,
        updated_at=START,
    )


@pytest.fixture
def geo(order):
    return GeoResolution(
        draft_id=order.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(order, country_code="LB"),
        status="resolved",
        locality="Hamra",
        branch_id="001",
        route_id="synthetic-route",
        evaluated_at=START + timedelta(minutes=1),
    )


@pytest.fixture
def confirmation(order):
    return OrderConfirmation(
        confirmed_by=order.created_by,
        confirmed_at=START + timedelta(minutes=2),
        order_fingerprint=OrderConfirmation.fingerprint_for(order),
        evidence_reference="message-confirm-17",
    )


@pytest.fixture
def submission(order, geo):
    return OrderSubmission(
        status="pending",
        submission_reference=uuid4(),
        submitted_order=order,
        submitted_geo_resolution=geo,
        country_context="LB",
        recorded_at=START + timedelta(minutes=3),
    )


@pytest.fixture
def case_data(order):
    return {
        "order": order,
        "country_context": "LB",
        "created_at": START,
        "updated_at": START + timedelta(minutes=5),
    }


def test_case_before_evaluation_or_confirmation_reuses_draft_identity(case_data, order):
    case = OrderCaseFile(**case_data)
    assert case.draft_id == order.draft_id
    assert case.submission_status == SubmissionStatus.NOT_ATTEMPTED
    assert case.needs_operations_review
    assert case.confirmation is None
    assert case.company_order_number is None
    assert "draft_id" not in case.model_dump()


def test_website_company_number_does_not_invent_wasel_history(case_data, order, geo):
    website_order = CanonicalOrderDraft.model_validate(
        order.model_dump() | {"source_channel": "portal"}
    )
    case = OrderCaseFile(
        **(case_data | {"order": website_order}),
        geo_resolution=geo,
        company_order_number="00042-A",
    )
    assert case.company_order_number == "00042-A"
    assert case.confirmation is None
    assert case.submission is None
    # This is WASEL submission state, not whether the company order exists.
    assert case.submission_status == SubmissionStatus.NOT_ATTEMPTED
    assert not case.needs_operations_review
    assert OrderCaseFile.model_validate_json(case.model_dump_json()) == case


@pytest.mark.parametrize(
    ("status", "reason"),
    [("unresolved", "missing_mapping"), ("failed", "provider_unavailable")],
)
def test_uncertain_geography_does_not_block_confirmed_submission(
    case_data, geo, submission, confirmation, status, reason
):
    uncertain = GeoResolution.model_validate(
        geo.model_dump() | {"status": status, "route_id": None, "reasons": [reason]}
    )
    pending = OrderSubmission.model_validate(
        submission.model_dump() | {"submitted_geo_resolution": uncertain}
    )
    case = OrderCaseFile(
        **case_data, geo_resolution=uncertain, submission=pending, confirmation=confirmation
    )
    assert case.needs_operations_review
    assert case.submission_status == SubmissionStatus.PENDING


def test_missing_geography_is_nonblocking_for_submission(case_data, submission, confirmation):
    pending = OrderSubmission.model_validate(
        submission.model_dump() | {"submitted_geo_resolution": None}
    )
    case = OrderCaseFile(**case_data, submission=pending, confirmation=confirmation)
    assert case.needs_operations_review


@pytest.mark.parametrize("country_context", [None, "GB"])
def test_case_rejects_geography_from_another_country_context(case_data, geo, country_context):
    with pytest.raises(ValidationError, match="geography must match"):
        OrderCaseFile(**(case_data | {"country_context": country_context}), geo_resolution=geo)


@pytest.mark.parametrize(
    "changes", [{"draft_id": uuid4()}, {"original_address": "Tripoli, building A"}]
)
def test_case_rejects_geography_for_another_order_or_address(case_data, order, geo, changes):
    changed = CanonicalOrderDraft.model_validate(order.model_dump() | changes)
    with pytest.raises(ValidationError, match="geography must match"):
        OrderCaseFile(**(case_data | {"order": changed}), geo_resolution=geo)


@pytest.mark.parametrize(
    "changes",
    [
        {"customer_name": "Another Customer"},
        {"customer_phone": "+442083661177"},
        {"alternative_phone": "+442083661177"},
        {"original_address": "Tripoli, building A"},
        {"clarified_address": "Hamra, building B"},
        {"map_link": "https://maps.example/changed"},
        {"order_price": "25"},
        {"currency": "LBP"},
        {"parcel_count": 2},
        {"parcel_description": "Two boxes"},
        {"weight_kg": "2.75"},
        {"fragile": True},
        {"preferred_delivery_date": "2026-11-01"},
        {"preferred_time_window": "after 2 pm"},
        {"draft_id": uuid4()},
        {"merchant_id": "another-merchant"},
    ],
)
def test_changed_business_details_or_order_identity_invalidate_confirmation(
    case_data, order, confirmation, changes
):
    changed = CanonicalOrderDraft.model_validate(order.model_dump() | changes)
    assert not confirmation.matches_order(changed)
    with pytest.raises(ValidationError, match="confirmation must match"):
        OrderCaseFile(**(case_data | {"order": changed}), confirmation=confirmation)


def test_metadata_does_not_change_approved_content(case_data, order, confirmation):
    metadata_edit = CanonicalOrderDraft.model_validate(
        order.model_dump()
        | {
            "source_references": ["additional-message"],
            "source_channel": "portal",
            "updated_at": START + timedelta(minutes=1),
        }
    )
    case = OrderCaseFile(**(case_data | {"order": metadata_edit}), confirmation=confirmation)
    assert case.confirmation.matches_order(case.order)


def test_current_routing_can_change_without_changing_confirmation_or_submitted_snapshot(
    case_data, geo, submission, confirmation
):
    revised_geo = GeoResolution.model_validate(
        geo.model_dump() | {"route_id": "later-route", "mapping_version": "revision-2"}
    )
    case = OrderCaseFile(
        **case_data,
        geo_resolution=revised_geo,
        confirmation=confirmation,
        submission=submission,
    )
    assert case.geo_resolution.route_id == "later-route"
    assert case.submission.submitted_geo_resolution.route_id == "synthetic-route"
    assert case.confirmation.matches_order(case.order)
    assert OrderCaseFile.model_validate_json(case.model_dump_json()) == case


@pytest.mark.parametrize("status", ["pending", "accepted", "rejected", "failed", "unknown"])
def test_attempted_wasel_submission_requires_confirmation(case_data, submission, status):
    record = OrderSubmission.model_validate(
        submission.model_dump()
        | {
            "status": status,
            "reason": "company said no" if status in ("rejected", "failed") else None,
        }
    )
    with pytest.raises(ValidationError, match="requires confirmation"):
        OrderCaseFile(**case_data, submission=record)


@pytest.mark.parametrize(
    ("status", "reason", "number"),
    [
        ("pending", None, None),
        ("accepted", None, "00042"),
        ("rejected", "Parcel description required", None),
        ("failed", "Company confirmed creation did not occur", None),
        ("unknown", "Creation response lost", None),
        ("unknown", None, None),
    ],
)
def test_valid_submission_outcomes_round_trip(
    case_data, submission, confirmation, status, reason, number
):
    record = OrderSubmission.model_validate(
        submission.model_dump() | {"status": status, "reason": reason}
    )
    case = OrderCaseFile(
        **case_data, submission=record, confirmation=confirmation, company_order_number=number
    )
    assert case.submission_status.value == status
    assert case.submission.submission_reference == submission.submission_reference
    assert OrderCaseFile.model_validate_json(case.model_dump_json()) == case


def test_accepted_wasel_submission_requires_company_number(case_data, submission, confirmation):
    accepted = OrderSubmission.model_validate(submission.model_dump() | {"status": "accepted"})
    with pytest.raises(ValidationError, match="requires company_order_number"):
        OrderCaseFile(**case_data, submission=accepted, confirmation=confirmation)


@pytest.mark.parametrize("status", ["pending", "rejected", "failed", "unknown"])
def test_company_number_cannot_contradict_wasel_outcome(
    case_data, submission, confirmation, status
):
    record = OrderSubmission.model_validate(
        submission.model_dump()
        | {"status": status, "reason": "Not created" if status in ("rejected", "failed") else None}
    )
    with pytest.raises(ValidationError, match="requires accepted"):
        OrderCaseFile(
            **case_data, submission=record, confirmation=confirmation, company_order_number="42"
        )


@pytest.mark.parametrize("field", ["submission_reference", "submitted_order", "recorded_at"])
def test_attempted_submission_requires_reference_snapshot_and_time(submission, field):
    data = submission.model_dump()
    data.pop(field)
    with pytest.raises(ValidationError, match="requires reference"):
        OrderSubmission.model_validate(data)


@pytest.mark.parametrize("status", ["rejected", "failed"])
def test_definitive_rejection_or_failure_needs_reason(submission, status):
    with pytest.raises(ValidationError, match="require a reason"):
        OrderSubmission.model_validate(submission.model_dump() | {"status": status})


@pytest.mark.parametrize("status", ["pending", "accepted"])
def test_success_or_in_progress_cannot_have_failure_reason(submission, status):
    with pytest.raises(ValidationError, match="only rejected, failed, or unknown"):
        OrderSubmission.model_validate(
            submission.model_dump() | {"status": status, "reason": "Not created"}
        )


def test_not_attempted_record_is_empty_and_optional(case_data, submission):
    case = OrderCaseFile(**case_data, submission=OrderSubmission())
    assert case.submission_status == SubmissionStatus.NOT_ATTEMPTED
    for field in ("submission_reference", "submitted_order", "recorded_at"):
        with pytest.raises(ValidationError, match="not_attempted cannot contain"):
            OrderSubmission(**{field: getattr(submission, field)})


def test_submitted_business_details_must_match_confirmation(
    case_data, order, submission, confirmation
):
    changed = CanonicalOrderDraft.model_validate(order.model_dump() | {"order_price": "25"})
    record = OrderSubmission.model_validate(submission.model_dump() | {"submitted_order": changed})
    with pytest.raises(ValidationError, match="submitted order must match"):
        OrderCaseFile(**case_data, submission=record, confirmation=confirmation)


def test_submitted_geography_is_checked_against_submitted_inputs(submission):
    with pytest.raises(ValidationError, match="submitted geography must match"):
        OrderSubmission.model_validate(submission.model_dump() | {"country_context": "GB"})


def test_reference_is_for_request_not_logical_order(case_data, order, submission, confirmation):
    case = OrderCaseFile(**case_data, submission=submission, confirmation=confirmation)
    assert case.draft_id == order.draft_id
    assert case.submission.submission_reference != case.draft_id
    assert OrderSubmission.model_validate_json(submission.model_dump_json()) == submission


@pytest.mark.parametrize(
    "changes",
    [
        {"updated_at": START - timedelta(seconds=1)},
        {"updated_at": datetime(2026, 10, 23)},
        {"country_context": "lb"},
        {"company_order_number": " "},
        {"case_id": str(uuid4())},
        {"batch_id": "batch-example"},
        {"conversation": ["raw message"]},
        {"delivery_charge": "10"},
    ],
)
def test_invalid_case_fields_and_out_of_scope_state_are_rejected(case_data, changes):
    with pytest.raises(ValidationError):
        OrderCaseFile(**(case_data | changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"confirmed_by": " "},
        {"evidence_reference": "\t"},
        {"order_fingerprint": "g" * 64},
        {"confirmed_at": datetime(2026, 10, 23)},
        {"raw_message": "CONFIRMED"},
    ],
)
def test_confirmation_requires_usable_evidence_identity_and_time(confirmation, changes):
    with pytest.raises(ValidationError):
        OrderConfirmation.model_validate(confirmation.model_dump() | changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "delivered"},
        {"submission_reference": "not-a-uuid"},
        {"recorded_at": datetime(2026, 10, 23)},
        {"status": "rejected", "reason": " "},
        {"status": "rejected", "reason": {"raw": "response"}},
        {"raw_response": {"data": "company-specific"}},
        {"credentials": "secret-placeholder"},
    ],
)
def test_submission_rejects_invalid_or_adapter_specific_data(submission, changes):
    with pytest.raises(ValidationError):
        OrderSubmission.model_validate(submission.model_dump() | changes)


def test_confirmation_fields_cannot_be_omitted(confirmation):
    for field in OrderConfirmation.model_fields:
        data = confirmation.model_dump()
        del data[field]
        with pytest.raises(ValidationError):
            OrderConfirmation.model_validate(data)


def test_case_requires_complete_order_and_explicit_country_context(case_data):
    for field in ("order", "country_context"):
        data = case_data.copy()
        del data[field]
        with pytest.raises(ValidationError):
            OrderCaseFile(**data)
    incomplete_order = case_data["order"].model_dump()
    del incomplete_order["customer_name"]
    with pytest.raises(ValidationError):
        OrderCaseFile(**(case_data | {"order": incomplete_order}))
    assert OrderCaseFile(**(case_data | {"country_context": None})).country_context is None


def test_event_ordering_and_utc_normalization(case_data, confirmation, submission):
    confirmation_data = confirmation.model_dump()
    confirmation_data["confirmed_at"] = "2026-10-23T12:02:00+03:00"
    confirmed = OrderConfirmation(**confirmation_data)
    assert confirmed.confirmed_at == START + timedelta(minutes=2)
    assert confirmed.confirmed_at.tzinfo == UTC
    for timestamp in (START, START + timedelta(minutes=6)):
        record = OrderSubmission.model_validate(
            submission.model_dump() | {"recorded_at": timestamp}
        )
        with pytest.raises(ValidationError, match="submission time cannot"):
            OrderCaseFile(**case_data, confirmation=confirmed, submission=record)
    future = OrderConfirmation.model_validate(
        confirmation.model_dump() | {"confirmed_at": START + timedelta(minutes=6)}
    )
    with pytest.raises(ValidationError, match="confirmation time cannot"):
        OrderCaseFile(**case_data, confirmation=future)


def test_case_and_nested_submission_inputs_are_immutable(case_data, submission, confirmation):
    case = OrderCaseFile(**case_data, submission=submission, confirmation=confirmation)
    with pytest.raises(ValidationError, match="frozen"):
        case.company_order_number = "unverified"
    with pytest.raises(ValidationError, match="frozen"):
        case.confirmation.confirmed_by = "different-actor"
    with pytest.raises(ValidationError, match="frozen"):
        case.submission.status = SubmissionStatus.ACCEPTED
    with pytest.raises(ValidationError, match="frozen"):
        case.submission.submitted_order.parcel_count = 7
    with pytest.raises(ValidationError, match="frozen"):
        case.submission.submitted_geo_resolution.route_id = "changed-route"


def test_fingerprints_and_exact_prices_survive_json(order, confirmation):
    restored = CanonicalOrderDraft.model_validate_json(order.model_dump_json())
    assert confirmation.matches_order(restored)
    assert str(restored.order_price) == "20.1234500"
