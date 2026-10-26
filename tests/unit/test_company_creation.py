"""Company-creation contract tests with synthetic facts, never company calls."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.domain import (
    AccountContext,
    AccountOrderDefaults,
    CanonicalOrderDraft,
    CompanyOrderCreationRequest,
    CompanyOrderCreationResult,
    CompanyValidationIssue,
    GeoResolution,
    OrderCaseFile,
    OrderConfirmation,
    OrderSubmission,
)
from wasel_core.ports import CompanyOrderCreationPort

CHECKED_AT = datetime(2026, 10, 24, 10, tzinfo=UTC)
CONFIRMED_AT = CHECKED_AT + timedelta(minutes=1)
RECORDED_AT = CONFIRMED_AT + timedelta(seconds=1)


@pytest.fixture
def creation_request():
    order = CanonicalOrderDraft(
        merchant_id="001",
        created_by="staff-42",
        entry_mode="data_entry",
        source_channel="whatsapp",
        customer_name="Maya Hassan",
        customer_phone="+96170123456",
        original_address="Hamra, building A, floor 2",
        order_price="20.1234500",
        currency="USD",
        created_at=CHECKED_AT,
        updated_at=CHECKED_AT,
    )
    return CompanyOrderCreationRequest(
        order=order,
        account_context=AccountContext(
            actor_id=order.created_by,
            merchant_id=order.merchant_id,
            merchant_name="Example shop",
            entry_mode=order.entry_mode,
            defaults=AccountOrderDefaults(),
            checked_at=CHECKED_AT,
        ),
        confirmation=OrderConfirmation(
            confirmed_by=order.created_by,
            confirmed_at=CONFIRMED_AT,
            order_fingerprint=OrderConfirmation.fingerprint_for(order),
            evidence_reference="example-confirmation-message",
        ),
        submission_reference=uuid4(),
        country_context="LB",
    )


def result_for(request, status="accepted", *, submission_changes=None, **changes):
    submission = {
        "status": status,
        "submission_reference": request.submission_reference,
        "submitted_order": request.order,
        "submitted_geo_resolution": request.geo_resolution,
        "country_context": request.country_context,
        "recorded_at": RECORDED_AT,
        "reason": "Example definitive failure" if status in ("rejected", "failed") else None,
    } | (submission_changes or {})
    return CompanyOrderCreationResult.model_validate(
        {
            "submission": submission,
            "input_fingerprint": request.fingerprint(),
            "company_order_number": "example-00042" if status == "accepted" else None,
        }
        | changes
    )


def issue(**changes):
    return CompanyValidationIssue.model_validate(
        {
            "code": "example_price_rule",
            "message": "Example company price restriction",
            "severity": "error",
            "fields": ("order_price",),
        }
        | changes
    )


def test_confirmed_request_and_result_round_trip_without_external_effects(creation_request):
    before = creation_request.model_dump_json()
    result = result_for(creation_request)
    request_copy = CompanyOrderCreationRequest.model_validate_json(before)
    result_copy = CompanyOrderCreationResult.model_validate_json(result.model_dump_json())

    assert creation_request.model_dump_json() == before
    assert request_copy.fingerprint() == creation_request.fingerprint()
    assert result_copy == result
    assert result_copy.matches_request(request_copy)
    assert str(result.submission.submitted_order.order_price) == "20.1234500"
    assert result.submission.submission_reference != creation_request.order.draft_id


@pytest.mark.parametrize(
    "field", ["order", "account_context", "confirmation", "submission_reference", "country_context"]
)
def test_request_requires_complete_confirmed_inputs(creation_request, field):
    data = creation_request.model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        CompanyOrderCreationRequest.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [{"merchant_id": "other"}, {"created_by": "other"}, {"entry_mode": "merchant"}],
)
def test_request_rejects_inconsistent_account_identity(creation_request, changes):
    data = creation_request.model_dump()
    data["order"].update(changes)
    with pytest.raises(ValidationError):
        CompanyOrderCreationRequest.model_validate(data)


def test_confirmation_must_match_acting_account_and_exact_business_details(creation_request):
    data = creation_request.model_dump()
    data["confirmation"]["confirmed_by"] = "another-staff-member"
    with pytest.raises(ValidationError, match="confirmer"):
        CompanyOrderCreationRequest.model_validate(data)
    data = creation_request.model_dump()
    data["order"]["parcel_count"] = 2
    with pytest.raises(ValidationError, match="confirmation"):
        CompanyOrderCreationRequest.model_validate(data)


def test_merchant_entry_keeps_actor_and_merchant_identifiers_distinct(creation_request):
    data = creation_request.model_dump()
    data["order"]["entry_mode"] = data["account_context"]["entry_mode"] = "merchant"
    request = CompanyOrderCreationRequest.model_validate(data)
    assert request.confirmation.confirmed_by == request.account_context.actor_id
    assert request.account_context.actor_id != request.account_context.merchant_id


@pytest.mark.parametrize("status", [None, "resolved", "unresolved", "failed"])
def test_geography_is_optional_and_uncertainty_nonblocking(creation_request, status):
    geo = None
    if status is not None:
        geo = GeoResolution(
            draft_id=creation_request.order.draft_id,
            input_fingerprint=GeoResolution.fingerprint_for(
                creation_request.order, country_code="LB"
            ),
            status=status,
            evaluated_at=CHECKED_AT,
            locality="Example area",
            branch_id="example-branch" if status == "resolved" else None,
            route_id="example-route" if status == "resolved" else None,
            reasons=()
            if status == "resolved"
            else ("lookup_error" if status == "failed" else "missing_mapping",),
        )
    request = CompanyOrderCreationRequest.model_validate(
        creation_request.model_dump() | {"geo_resolution": geo}
    )
    result = result_for(request)
    assert result.matches_request(request)
    assert result.submission.submitted_geo_resolution == geo


@pytest.mark.parametrize("change", ["address", "country", "draft_id"])
def test_request_rejects_stale_geography(creation_request, change):
    data = creation_request.model_dump()
    data["geo_resolution"] = GeoResolution(
        draft_id=uuid4() if change == "draft_id" else creation_request.order.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(
            creation_request.order, country_code=None if change == "country" else "LB"
        ),
        status="unresolved",
        reasons=("missing_mapping",),
        evaluated_at=CHECKED_AT,
    )
    if change == "address":
        data["order"]["original_address"] += " new text"
        data["confirmation"]["order_fingerprint"] = OrderConfirmation.fingerprint_for(
            CanonicalOrderDraft.model_validate(data["order"])
        )
    with pytest.raises(ValidationError, match="geography"):
        CompanyOrderCreationRequest.model_validate(data)


def test_unknown_country_has_no_core_fallback(creation_request):
    request = CompanyOrderCreationRequest.model_validate(
        creation_request.model_dump() | {"country_context": None}
    )
    assert request.country_context is None
    assert result_for(request).matches_request(request)


@pytest.mark.parametrize("status", ["accepted", "rejected", "failed", "unknown"])
def test_all_return_outcomes_match_and_fit_existing_case(creation_request, status):
    result = result_for(creation_request, status)
    case = OrderCaseFile(
        order=creation_request.order,
        country_context=creation_request.country_context,
        confirmation=creation_request.confirmation,
        submission=result.submission,
        company_order_number=result.company_order_number,
        created_at=CHECKED_AT,
        updated_at=RECORDED_AT,
    )
    assert result.matches_request(creation_request)
    assert case.submission_status == status
    assert case.company_order_number == result.company_order_number


@pytest.mark.parametrize("status", ["not_attempted", "pending"])
def test_creation_cannot_return_nonoutcome_states(creation_request, status):
    submission = (
        OrderSubmission()
        if status == "not_attempted"
        else OrderSubmission(
            status="pending",
            submission_reference=creation_request.submission_reference,
            submitted_order=creation_request.order,
            recorded_at=RECORDED_AT,
        )
    )
    with pytest.raises(ValidationError, match="creation must return"):
        CompanyOrderCreationResult(
            submission=submission, input_fingerprint=creation_request.fingerprint()
        )


@pytest.mark.parametrize("number", [None, "", "   "])
def test_acceptance_requires_usable_official_number(creation_request, number):
    with pytest.raises(ValidationError):
        result_for(creation_request, company_order_number=number)


@pytest.mark.parametrize("status", ["rejected", "failed", "unknown"])
def test_other_outcomes_cannot_claim_official_number(creation_request, status):
    with pytest.raises(ValidationError):
        result_for(creation_request, status, company_order_number="example-42")


def test_input_rejection_reuses_structured_errors_including_unmapped_fields(creation_request):
    issues = (issue(), issue(code="example_order_rule", fields=()))
    result = result_for(creation_request, "rejected", rejection_kind="invalid_input", issues=issues)
    assert result.issues == issues
    assert result.matches_request(creation_request)
    assert result.submission.reason


@pytest.mark.parametrize(
    "issues", [(), (issue(severity="warning"),), (issue(), issue(severity="warning"))]
)
def test_input_rejection_requires_blocking_errors_only(creation_request, issues):
    with pytest.raises(ValidationError, match="blocking error"):
        result_for(creation_request, "rejected", rejection_kind="invalid_input", issues=issues)


def test_access_denial_has_safe_reason_and_no_findings(creation_request):
    result = result_for(creation_request, "rejected", rejection_kind="access_denied")
    assert result.issues == ()
    assert result.submission.reason
    with pytest.raises(ValidationError, match="order findings"):
        result_for(creation_request, "rejected", rejection_kind="access_denied", issues=(issue(),))


def test_unclassified_definitive_refusal_does_not_invent_input_errors(creation_request):
    result = result_for(creation_request, "rejected")
    assert result.rejection_kind is None
    assert result.issues == ()
    with pytest.raises(ValidationError, match="order findings"):
        result_for(creation_request, "rejected", issues=(issue(),))


@pytest.mark.parametrize("status", ["accepted", "failed", "unknown"])
@pytest.mark.parametrize("change", [{"rejection_kind": "access_denied"}, {"issues": (issue(),)}])
def test_other_outcomes_cannot_carry_rejection_details(creation_request, status, change):
    with pytest.raises(ValidationError, match="only rejected"):
        result_for(creation_request, status, **change)


@pytest.mark.parametrize("status", ["rejected", "failed"])
def test_definitive_refusal_and_technical_failure_require_reason(creation_request, status):
    with pytest.raises(ValidationError, match="require a reason"):
        result_for(creation_request, status, submission_changes={"reason": None})


def test_unknown_preserves_inputs_without_claiming_creation_or_retry_safety(creation_request):
    result = result_for(
        creation_request,
        "unknown",
        submission_changes={"reason": "No conclusive creation response"},
    )
    assert result.company_order_number is None
    assert result.matches_request(creation_request)
    assert result.submission.submitted_order == creation_request.order


@pytest.mark.parametrize(
    "field,value",
    [
        ("submission_reference", uuid4()),
        ("country_context", None),
        ("recorded_at", CHECKED_AT),
    ],
)
def test_copied_fingerprint_does_not_hide_inconsistent_submission(creation_request, field, value):
    result = result_for(creation_request, submission_changes={field: value})
    assert not result.matches_request(creation_request)


def test_exact_decimal_representation_is_part_of_request_matching(creation_request):
    data = creation_request.order.model_dump()
    data["order_price"] = "20.123450"
    order = CanonicalOrderDraft.model_validate(data)
    assert order.order_price == creation_request.order.order_price
    result = result_for(creation_request, submission_changes={"submitted_order": order})
    assert not result.matches_request(creation_request)


def test_result_rejects_another_order_and_unrequested_geography_when_matching(creation_request):
    data = creation_request.order.model_dump() | {"draft_id": uuid4()}
    assert not result_for(
        creation_request, submission_changes={"submitted_order": data}
    ).matches_request(creation_request)
    geo = GeoResolution(
        draft_id=creation_request.order.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(creation_request.order, country_code="LB"),
        status="failed",
        reasons=("lookup_error",),
        evaluated_at=CHECKED_AT,
    )
    assert not result_for(
        creation_request, submission_changes={"submitted_geo_resolution": geo}
    ).matches_request(creation_request)


@pytest.mark.parametrize("change", ["reference", "account", "confirmation", "country", "metadata"])
def test_full_request_fingerprint_detects_changed_inputs(creation_request, change):
    result = result_for(creation_request)
    data = creation_request.model_dump()
    if change == "reference":
        data["submission_reference"] = uuid4()
    elif change == "account":
        data["account_context"]["merchant_name"] = "Changed display name"
    elif change == "confirmation":
        data["confirmation"]["evidence_reference"] = "other-message"
    elif change == "country":
        data["country_context"] = None
    else:
        data["order"]["source_references"] = ("other-source",)
    changed = CompanyOrderCreationRequest.model_validate(data)
    assert not result.matches_request(changed)


def test_result_time_normalizes_to_utc_and_rejects_naive_time(creation_request):
    result = result_for(
        creation_request, submission_changes={"recorded_at": "2026-10-24T13:01:01+03:00"}
    )
    assert result.submission.recorded_at == RECORDED_AT
    assert result.submission.recorded_at.tzinfo == UTC
    with pytest.raises(ValidationError):
        result_for(creation_request, submission_changes={"recorded_at": datetime(2026, 10, 24, 10)})


@pytest.mark.parametrize(
    "field", ["credentials", "validation_report", "raw_payload", "retry_limit"]
)
def test_request_excludes_credentials_validation_reports_and_recovery_configuration(
    creation_request, field
):
    with pytest.raises(ValidationError):
        CompanyOrderCreationRequest.model_validate(
            creation_request.model_dump() | {field: "excluded"}
        )


@pytest.mark.parametrize("field", ["raw_response", "retryable", "suggested_values"])
def test_result_excludes_unverified_retry_advice_and_raw_responses(creation_request, field):
    result = result_for(creation_request)
    with pytest.raises(ValidationError):
        CompanyOrderCreationResult.model_validate(result.model_dump() | {field: "excluded"})


def test_request_result_and_nested_records_are_immutable(creation_request):
    result = result_for(creation_request)
    for record, field, value in (
        (creation_request, "submission_reference", uuid4()),
        (creation_request.confirmation, "confirmed_by", "other"),
        (creation_request.order, "parcel_count", 2),
        (result, "company_order_number", "other"),
        (result.submission, "status", "unknown"),
    ):
        with pytest.raises(ValidationError):
            setattr(record, field, value)


def test_async_port_with_synthetic_adapter_reports_one_outcome_without_mutating_request(
    creation_request,
):
    class SyntheticCreation:
        def __init__(self):
            self.calls = []

        async def create_order(self, request):
            self.calls.append(request.model_dump_json())
            return result_for(
                request, "unknown", submission_changes={"reason": "Synthetic uncertain response"}
            )

    adapter = SyntheticCreation()
    port: CompanyOrderCreationPort = adapter
    before = creation_request.model_dump_json()
    result = asyncio.run(port.create_order(creation_request))
    assert adapter.calls == [before]
    assert creation_request.model_dump_json() == before
    assert result.submission.status == "unknown"
    assert result.matches_request(creation_request)
