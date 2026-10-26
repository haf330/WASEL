"""Lookup contracts with supplied synthetic evidence, never real company lookup."""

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
    CompanyOrderLookupRequest,
    CompanyOrderLookupResult,
    CompanyOrderLookupStatus,
    GeoResolution,
    OrderCaseFile,
    OrderConfirmation,
    OrderSubmission,
)
from wasel_core.ports import CompanyOrderLookupPort

START = datetime(2026, 10, 24, 10, tzinfo=UTC)
CONFIRMED_AT = START + timedelta(minutes=1)
LOOKUP_AT = START + timedelta(minutes=2)
EVALUATED_AT = LOOKUP_AT + timedelta(seconds=1)
NON_FOUND = tuple(status for status in CompanyOrderLookupStatus if status != "found")


@pytest.fixture
def lookup_request():
    order = CanonicalOrderDraft(
        merchant_id="001",
        created_by="example-staff-42",
        entry_mode="data_entry",
        source_channel="whatsapp",
        customer_name="Maya Hassan",
        customer_phone="+96170123456",
        original_address="Hamra, building A, floor 2",
        order_price="20.1234500",
        currency="USD",
        created_at=START,
        updated_at=START,
    )
    original_context = AccountContext(
        actor_id=order.created_by,
        merchant_id=order.merchant_id,
        merchant_name="Example shop",
        entry_mode=order.entry_mode,
        defaults=AccountOrderDefaults(),
        checked_at=START,
    )
    creation = CompanyOrderCreationRequest(
        order=order,
        account_context=original_context,
        confirmation=OrderConfirmation(
            confirmed_by=order.created_by,
            confirmed_at=CONFIRMED_AT,
            order_fingerprint=OrderConfirmation.fingerprint_for(order),
            evidence_reference="example-confirmation",
        ),
        submission_reference=uuid4(),
        country_context="LB",
        geo_resolution=GeoResolution(
            draft_id=order.draft_id,
            input_fingerprint=GeoResolution.fingerprint_for(order, country_code="LB"),
            status="unresolved",
            reasons=("missing_mapping",),
            evaluated_at=START,
        ),
    )
    return CompanyOrderLookupRequest(
        creation_request=creation,
        account_context=AccountContext.model_validate(
            original_context.model_dump() | {"checked_at": LOOKUP_AT}
        ),
    )


def result_for(request, status="found", **changes):
    return CompanyOrderLookupResult.model_validate(
        {
            "submission_reference": request.creation_request.submission_reference,
            "input_fingerprint": request.fingerprint(),
            "evaluated_at": EVALUATED_AT,
            "status": status,
            "company_order_number": "example-created-00042" if status == "found" else None,
            "reason": None if status == "found" else "Synthetic evidence or lookup failure basis",
        }
        | changes
    )


def test_original_request_survives_later_context_without_reconstruction(lookup_request):
    original = lookup_request.creation_request
    original_fingerprint = original.fingerprint()
    restored = CompanyOrderLookupRequest.model_validate_json(lookup_request.model_dump_json())
    assert restored.fingerprint() == lookup_request.fingerprint()
    assert restored.creation_request.model_dump_json() == original.model_dump_json()
    assert restored.creation_request.fingerprint() == original_fingerprint
    assert restored.account_context.checked_at == LOOKUP_AT
    assert restored.creation_request.account_context.checked_at == START
    assert str(restored.creation_request.order.order_price) == "20.1234500"
    assert restored.creation_request.geo_resolution.status == "unresolved"


def test_same_operation_can_reuse_original_account_context(lookup_request):
    request = CompanyOrderLookupRequest(
        creation_request=lookup_request.creation_request,
        account_context=lookup_request.creation_request.account_context,
    )
    assert result_for(request).matches_request(request)


def test_later_lookup_actor_is_not_forced_to_be_original_creator(lookup_request):
    context = AccountContext.model_validate(
        lookup_request.account_context.model_dump()
        | {"actor_id": "example-other-account", "entry_mode": "merchant"}
    )
    request = CompanyOrderLookupRequest(
        creation_request=lookup_request.creation_request, account_context=context
    )
    assert request.creation_request.confirmation.confirmed_by == "example-staff-42"
    assert request.account_context.actor_id == "example-other-account"
    # Shape consistency does not establish that the company authorizes this actor.
    assert result_for(request, "access_denied").matches_request(request)


def test_lookup_rejects_a_different_selected_merchant(lookup_request):
    context = AccountContext.model_validate(
        lookup_request.account_context.model_dump() | {"merchant_id": "other"}
    )
    with pytest.raises(ValidationError, match="lookup merchant"):
        CompanyOrderLookupRequest(
            creation_request=lookup_request.creation_request, account_context=context
        )


@pytest.mark.parametrize("field", ["creation_request", "account_context"])
def test_lookup_requires_original_request_and_operation_context(lookup_request, field):
    data = lookup_request.model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        CompanyOrderLookupRequest.model_validate(data)


def test_no_creation_result_is_required_or_invented_after_interruption(lookup_request):
    assert set(CompanyOrderLookupRequest.model_fields) == {"creation_request", "account_context"}
    result = result_for(lookup_request, "inconclusive", reason="Synthetic incomplete evidence")
    assert result.matches_request(lookup_request)
    # Constructing either record does not establish dispatch or execute recovery.
    assert result.company_order_number is None


@pytest.mark.parametrize("country", [None, "LB"])
@pytest.mark.parametrize("geography", [None, "resolved", "unresolved", "failed"])
def test_lookup_preserves_original_geography_and_explicit_country(
    lookup_request, country, geography
):
    creation = lookup_request.creation_request
    geo = None
    if geography is not None:
        geo = GeoResolution(
            draft_id=creation.order.draft_id,
            input_fingerprint=GeoResolution.fingerprint_for(creation.order, country_code=country),
            status=geography,
            evaluated_at=START,
            locality="Example area" if geography == "resolved" else None,
            branch_id="example-branch" if geography == "resolved" else None,
            route_id="example-route" if geography == "resolved" else None,
            reasons=()
            if geography == "resolved"
            else ("lookup_error" if geography == "failed" else "missing_mapping",),
        )
    original = CompanyOrderCreationRequest.model_validate(
        creation.model_dump() | {"geo_resolution": geo, "country_context": country}
    )
    request = CompanyOrderLookupRequest(
        creation_request=original, account_context=lookup_request.account_context
    )
    assert result_for(request).matches_request(request)
    assert request.creation_request.country_context == country


@pytest.mark.parametrize("status", list(CompanyOrderLookupStatus))
def test_all_outcomes_are_separate_immutable_reports_and_round_trip(lookup_request, status):
    before = lookup_request.model_dump_json()
    result = result_for(lookup_request, status)
    restored = CompanyOrderLookupResult.model_validate_json(result.model_dump_json())
    assert restored == result
    assert restored.matches_request(lookup_request)
    assert lookup_request.model_dump_json() == before
    assert not hasattr(result, "submission")
    assert not hasattr(result, "retryable")


@pytest.mark.parametrize("number", [None, "", "   ", 42])
def test_found_requires_a_usable_official_number(lookup_request, number):
    with pytest.raises(ValidationError):
        result_for(lookup_request, company_order_number=number)


def test_found_cannot_also_claim_a_failure_reason(lookup_request):
    with pytest.raises(ValidationError, match="found requires"):
        result_for(lookup_request, reason="Unexpected failure")


@pytest.mark.parametrize("status", NON_FOUND)
def test_non_found_outcomes_cannot_disclose_a_company_number(lookup_request, status):
    with pytest.raises(ValidationError, match="no company order number"):
        result_for(lookup_request, status, company_order_number="example-42")


@pytest.mark.parametrize("status", NON_FOUND)
@pytest.mark.parametrize("reason", [None, "", " \t"])
def test_non_found_outcomes_require_a_safe_explanation_field(lookup_request, status, reason):
    with pytest.raises(ValidationError):
        result_for(lookup_request, status, reason=reason)


def test_inconclusive_is_distinct_from_claimed_definitive_noncreation(lookup_request):
    inconclusive = result_for(
        lookup_request, "inconclusive", reason="Synthetic empty lookup; visibility not established"
    )
    definitive = result_for(
        lookup_request,
        "not_created",
        reason="Synthetic authoritative final noncreation evidence; no real company guarantee",
    )
    assert inconclusive.status != definitive.status
    assert definitive.reason != inconclusive.reason
    # Validators check supplied claims, not whether evidence proves noncreation.
    assert definitive.company_order_number is inconclusive.company_order_number is None


@pytest.mark.parametrize(
    "changes",
    [
        {"submission_reference": uuid4()},
        {"input_fingerprint": "0" * 64},
        {"evaluated_at": CONFIRMED_AT - timedelta(seconds=1)},
        {"evaluated_at": LOOKUP_AT - timedelta(seconds=1)},
    ],
)
def test_matching_rejects_wrong_request_or_impossible_result_time(lookup_request, changes):
    assert not result_for(lookup_request, **changes).matches_request(lookup_request)


@pytest.mark.parametrize(
    "change",
    [
        "reference",
        "confirmation",
        "original_account",
        "lookup_account",
        "decimal",
        "metadata",
        "country",
        "geography",
    ],
)
def test_matching_binds_all_exact_original_and_lookup_inputs(lookup_request, change):
    result = result_for(lookup_request)
    data = lookup_request.model_dump()
    original = data["creation_request"]
    if change == "reference":
        original["submission_reference"] = uuid4()
    elif change == "confirmation":
        original["confirmation"]["evidence_reference"] = "other-message"
    elif change == "original_account":
        original["account_context"]["merchant_name"] = "Changed original label"
    elif change == "lookup_account":
        data["account_context"]["merchant_name"] = "Changed lookup label"
    elif change == "decimal":
        original["order"]["order_price"] = "20.123450"
        order = CanonicalOrderDraft.model_validate(original["order"])
        original["confirmation"]["order_fingerprint"] = OrderConfirmation.fingerprint_for(order)
    elif change == "metadata":
        original["order"]["source_references"] = ("other-message",)
    elif change == "country":
        original["country_context"] = None
        original["geo_resolution"] = None
    else:
        original["geo_resolution"] = None
    changed = CompanyOrderLookupRequest.model_validate(data)
    assert not result.matches_request(changed)


@pytest.mark.parametrize(
    "field", ["submission_reference", "input_fingerprint", "evaluated_at", "status"]
)
def test_result_requires_reference_inputs_time_and_status(lookup_request, field):
    data = result_for(lookup_request).model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        CompanyOrderLookupResult.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "not_found"},
        {"status": "accepted"},
        {"submission_reference": "not-a-uuid"},
        {"input_fingerprint": "invalid"},
        {"evaluated_at": datetime(2026, 10, 24)},
    ],
)
def test_invalid_fields_and_creation_statuses_are_rejected(lookup_request, changes):
    with pytest.raises(ValidationError):
        result_for(lookup_request, **changes)


def test_evaluation_time_normalizes_to_utc(lookup_request):
    result = result_for(lookup_request, evaluated_at="2026-10-24T13:02:01+03:00")
    assert result.evaluated_at == EVALUATED_AT
    assert result.evaluated_at.tzinfo == UTC


@pytest.mark.parametrize(
    "field", ["credentials", "raw_response", "retry_limit", "creation_result", "search_filters"]
)
def test_lookup_request_excludes_payloads_results_retries_and_search(lookup_request, field):
    with pytest.raises(ValidationError):
        CompanyOrderLookupRequest.model_validate(lookup_request.model_dump() | {field: "excluded"})


@pytest.mark.parametrize(
    "field", ["credentials", "raw_response", "retryable", "candidates", "issues", "submission"]
)
def test_lookup_result_excludes_raw_data_retry_advice_and_other_order_details(
    lookup_request, field
):
    with pytest.raises(ValidationError):
        CompanyOrderLookupResult.model_validate(
            result_for(lookup_request, "access_denied").model_dump() | {field: "excluded"}
        )


def test_request_result_and_original_nested_records_are_immutable(lookup_request):
    result = result_for(lookup_request)
    for record, field, value in (
        (lookup_request, "account_context", lookup_request.creation_request.account_context),
        (lookup_request.account_context, "actor_id", "other"),
        (lookup_request.creation_request, "submission_reference", uuid4()),
        (lookup_request.creation_request.order, "parcel_count", 2),
        (result, "status", "inconclusive"),
    ):
        with pytest.raises(ValidationError, match="frozen"):
            setattr(record, field, value)


def test_found_can_supply_existing_case_without_changing_prior_unknown_result(lookup_request):
    creation = lookup_request.creation_request
    prior = CompanyOrderCreationResult(
        input_fingerprint=creation.fingerprint(),
        submission=OrderSubmission(
            status="unknown",
            submission_reference=creation.submission_reference,
            submitted_order=creation.order,
            submitted_geo_resolution=creation.geo_resolution,
            country_context=creation.country_context,
            recorded_at=CONFIRMED_AT + timedelta(seconds=1),
        ),
    )
    result = result_for(lookup_request)
    accepted = OrderSubmission.model_validate(
        prior.submission.model_dump() | {"status": "accepted", "recorded_at": result.evaluated_at}
    )
    case = OrderCaseFile(
        order=creation.order,
        country_context=creation.country_context,
        geo_resolution=creation.geo_resolution,
        confirmation=creation.confirmation,
        submission=accepted,
        company_order_number=result.company_order_number,
        created_at=START,
        updated_at=EVALUATED_AT,
    )
    assert case.submission_status == "accepted"
    assert case.submission.submission_reference == creation.submission_reference
    assert case.submission.submitted_order.model_dump_json() == creation.order.model_dump_json()
    assert prior.submission.status == "unknown"
    assert prior.matches_request(creation)
    assert case.needs_operations_review
    assert OrderCaseFile.model_validate_json(case.model_dump_json()) == case


def test_async_port_accepts_request_without_creation_result_and_performs_no_creation(
    lookup_request,
):
    class SyntheticLookup:
        def __init__(self):
            self.calls = []

        async def lookup_order(self, request):
            self.calls.append(request.model_dump_json())
            return result_for(
                request, "inconclusive", reason="Synthetic incomplete lookup evidence"
            )

        async def create_order(self, request):
            raise AssertionError("lookup must not call creation")

    adapter = SyntheticLookup()
    port: CompanyOrderLookupPort = adapter
    before = lookup_request.model_dump_json()
    result = asyncio.run(port.lookup_order(lookup_request))
    assert adapter.calls == [before]
    assert result.status == "inconclusive"
    assert result.matches_request(lookup_request)
    assert lookup_request.model_dump_json() == before
