"""Company-validation contract tests; synthetic findings, no real company rules."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.domain import (
    AccountContext,
    AccountOrderDefaults,
    CanonicalOrderDraft,
    CompanyOrderValidationRequest,
    CompanyOrderValidationResult,
    CompanyValidationIssue,
    GeoResolution,
    UnavailableCompanyCheck,
)
from wasel_core.ports import CompanyOrderValidationPort

CHECKED_AT = datetime(2026, 10, 23, 10, tzinfo=UTC)


@pytest.fixture
def validation_request():
    return CompanyOrderValidationRequest(
        order=CanonicalOrderDraft(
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
        ),
        account_context=AccountContext(
            actor_id="staff-42",
            merchant_id="001",
            merchant_name="Example shop",
            entry_mode="data_entry",
            defaults=AccountOrderDefaults(),
            checked_at=CHECKED_AT,
        ),
        country_context="LB",
    )


def report_for(validation_request, **changes):
    return CompanyOrderValidationResult.model_validate(
        {
            "draft_id": validation_request.order.draft_id,
            "input_fingerprint": validation_request.fingerprint(),
            "evaluated_at": CHECKED_AT,
            "status": "completed",
        }
        | changes
    )


def issue(severity="error", **changes):
    return CompanyValidationIssue.model_validate(
        {
            "code": "synthetic_price_rule",
            "message": "Example company price problem",
            "severity": severity,
            "fields": ["order_price", "currency"],
        }
        | changes
    )


def unavailable(required=True):
    return UnavailableCompanyCheck(
        code="synthetic_company_check", message="Example check could not run", required=required
    )


def test_complete_request_and_report_round_trip_without_modifying_inputs(validation_request):
    before = validation_request.model_dump_json()
    report = report_for(validation_request)
    assert report.matches_request(validation_request)
    assert not report.blocks_submission
    restored = CompanyOrderValidationRequest.model_validate_json(before)
    assert restored == validation_request
    assert report.matches_request(restored)
    assert CompanyOrderValidationResult.model_validate_json(report.model_dump_json()) == report
    assert validation_request.model_dump_json() == before
    assert str(restored.order.order_price) == "20.1234500"


@pytest.mark.parametrize("field", ["order", "account_context", "country_context"])
def test_request_requires_complete_order_trusted_context_and_explicit_country(
    validation_request, field
):
    data = validation_request.model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        CompanyOrderValidationRequest.model_validate(data)


def test_incomplete_order_is_not_a_validation_request(validation_request):
    data = validation_request.model_dump()
    del data["order"]["customer_phone"]
    with pytest.raises(ValidationError):
        CompanyOrderValidationRequest.model_validate(data)


@pytest.mark.parametrize(
    "changes", [{"merchant_id": "002"}, {"actor_id": "other-actor"}, {"entry_mode": "merchant"}]
)
def test_request_rejects_mismatched_account_identity(validation_request, changes):
    context = AccountContext.model_validate(
        validation_request.account_context.model_dump() | changes
    )
    with pytest.raises(ValidationError, match="must match account context"):
        CompanyOrderValidationRequest.model_validate(
            validation_request.model_dump() | {"account_context": context}
        )


def test_unknown_country_is_explicit_and_has_no_hardcoded_default(validation_request):
    unknown = CompanyOrderValidationRequest.model_validate(
        validation_request.model_dump() | {"country_context": None}
    )
    assert unknown.country_context is None
    assert unknown.account_context.defaults.delivery_country is None
    with pytest.raises(ValidationError):
        CompanyOrderValidationRequest.model_validate(
            validation_request.model_dump() | {"country_context": "lb"}
        )


@pytest.mark.parametrize(
    ("status", "details"),
    [
        ("resolved", {"locality": "Hamra", "branch_id": "001", "route_id": "example-route"}),
        ("unresolved", {"locality": "Hamra", "reasons": ["missing_mapping"]}),
        ("failed", {"reasons": ["provider_unavailable"]}),
    ],
)
def test_matching_geography_is_optional_and_uncertainty_alone_is_nonblocking(
    validation_request, status, details
):
    geo = GeoResolution(
        draft_id=validation_request.order.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(
            validation_request.order, country_code="LB"
        ),
        status=status,
        evaluated_at=CHECKED_AT,
        **details,
    )
    with_geo = CompanyOrderValidationRequest.model_validate(
        validation_request.model_dump() | {"geo_resolution": geo}
    )
    assert with_geo.geo_resolution == geo
    assert not report_for(with_geo).blocks_submission
    assert not report_for(validation_request).matches_request(with_geo)


@pytest.mark.parametrize("changes", [{"draft_id": uuid4()}, {"country_context": "GB"}])
def test_request_rejects_geography_for_different_inputs(validation_request, changes):
    geo = GeoResolution(
        draft_id=changes.get("draft_id", validation_request.order.draft_id),
        input_fingerprint=GeoResolution.fingerprint_for(
            validation_request.order, country_code="LB"
        ),
        status="failed",
        reasons=["lookup_error"],
        evaluated_at=CHECKED_AT,
    )
    data = validation_request.model_dump() | {"geo_resolution": geo}
    if "country_context" in changes:
        data["country_context"] = changes["country_context"]
    with pytest.raises(ValidationError, match="geography must match"):
        CompanyOrderValidationRequest.model_validate(data)


@pytest.mark.parametrize(
    ("findings", "blocks"),
    [
        ((), False),
        ((issue("warning"),), False),
        ((issue(),), True),
        ((issue(), issue("warning")), True),
    ],
)
def test_completed_checks_do_not_mean_valid_order(validation_request, findings, blocks):
    report = report_for(validation_request, issues=findings)
    assert report.status == "completed"
    assert report.issues == findings
    assert report.blocks_submission is blocks


@pytest.mark.parametrize("required", [True, False])
def test_incomplete_checks_preserve_findings_and_distinguish_required_checks(
    validation_request, required
):
    warning = issue("warning")
    report = report_for(
        validation_request,
        status="incomplete",
        issues=[warning],
        unavailable_checks=[unavailable(required)],
    )
    assert report.issues == (warning,)
    assert report.unavailable_checks[0].required is required
    assert report.blocks_submission is required
    assert report.matches_request(validation_request)
    assert CompanyOrderValidationResult.model_validate_json(report.model_dump_json()) == report


def test_detected_error_still_blocks_when_only_optional_check_is_unavailable(validation_request):
    report = report_for(
        validation_request,
        status="incomplete",
        issues=[issue()],
        unavailable_checks=[unavailable(False)],
    )
    assert report.blocks_submission


@pytest.mark.parametrize(
    "status", ["temporarily_unavailable", "invalid_company_data", "access_denied"]
)
def test_whole_operation_failures_are_not_order_errors_and_block(validation_request, status):
    report = report_for(validation_request, status=status, reason="Safe example failure")
    assert report.issues == ()
    assert report.blocks_submission
    assert report.reason == "Safe example failure"


@pytest.mark.parametrize("status", ["temporarily_unavailable", "invalid_company_data"])
def test_technical_failures_can_retain_reliable_partial_findings(validation_request, status):
    findings = (issue(), issue("warning"))
    report = report_for(
        validation_request, status=status, reason="Remaining validation failed", issues=findings
    )
    assert report.issues == findings
    assert report.blocks_submission


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "completed", "unavailable_checks": [unavailable()]},
        {"status": "completed", "reason": "failure"},
        {"status": "incomplete"},
        {"status": "incomplete", "unavailable_checks": [unavailable()], "reason": "failure"},
        {"status": "access_denied", "reason": "denied", "issues": [issue()]},
        {"status": "temporarily_unavailable"},
        {"status": "invalid_company_data", "reason": " "},
        {
            "status": "temporarily_unavailable",
            "reason": "failure",
            "unavailable_checks": [unavailable()],
        },
        {"status": "accepted"},
    ],
)
def test_contradictory_reports_are_rejected(validation_request, changes):
    with pytest.raises(ValidationError):
        report_for(validation_request, **changes)


@pytest.mark.parametrize("field", ["draft_id", "input_fingerprint", "evaluated_at", "status"])
def test_report_requires_reference_inputs_actual_time_and_execution_status(
    validation_request, field
):
    data = report_for(validation_request).model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        CompanyOrderValidationResult.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"code": " "},
        {"message": " "},
        {"severity": "unavailable"},
        {"fields": ["external_price"]},
        {"fields": [" "]},
        {"suggested_value": "30"},
    ],
)
def test_issues_reject_bad_text_severity_fields_and_replacement_values(changes):
    with pytest.raises(ValidationError):
        issue(**changes)


def test_order_wide_and_geographic_issues_have_supported_field_locations():
    assert issue(fields=[]).fields == ()
    assert issue(fields=["geo_resolution.branch_id", "country_context"]).fields == (
        "geo_resolution.branch_id",
        "country_context",
    )


@pytest.mark.parametrize("required", [None, "yes", 1])
def test_unavailable_check_needs_explicit_boolean_requirement(required):
    with pytest.raises(ValidationError):
        unavailable(required)
    with pytest.raises(ValidationError):
        UnavailableCompanyCheck(code="check", message="could not run")


def test_report_time_is_actual_aware_time_normalized_to_utc(validation_request):
    report = report_for(validation_request, evaluated_at="2026-10-23T13:00:00+03:00")
    assert report.evaluated_at == CHECKED_AT
    assert report.evaluated_at.tzinfo == UTC
    with pytest.raises(ValidationError):
        report_for(validation_request, evaluated_at=CHECKED_AT.replace(tzinfo=None))


@pytest.mark.parametrize(
    ("section", "changes"),
    [
        ("order", {"order_price": "21"}),
        ("order", {"source_channel": "portal"}),
        ("order", {"source_references": ["another-message"]}),
        ("order", {"updated_at": "2026-10-23T11:00:00Z"}),
        ("account_context", {"checked_at": "2026-10-23T11:00:00Z"}),
        ("account_context", {"defaults": {"currency": "LBP", "currency_source": "merchant"}}),
    ],
)
def test_changed_inputs_invalidate_report_including_metadata_and_account_snapshot(
    validation_request, section, changes
):
    data = validation_request.model_dump()
    data[section].update(changes)
    edited = CompanyOrderValidationRequest.model_validate(data)
    assert not report_for(validation_request).matches_request(edited)


def test_country_and_draft_identity_changes_invalidate_reports(validation_request):
    other_country = CompanyOrderValidationRequest.model_validate(
        validation_request.model_dump() | {"country_context": None}
    )
    assert not report_for(validation_request).matches_request(other_country)
    assert not report_for(validation_request, draft_id=uuid4()).matches_request(validation_request)
    assert not report_for(validation_request, input_fingerprint="0" * 64).matches_request(
        validation_request
    )
    with pytest.raises(ValidationError):
        report_for(validation_request, input_fingerprint="not-a-fingerprint")


def test_records_and_nested_inputs_are_immutable(validation_request):
    report = report_for(
        validation_request,
        status="incomplete",
        issues=[issue()],
        unavailable_checks=[unavailable()],
    )
    for record, field, value in (
        (validation_request, "country_context", "GB"),
        (validation_request.order, "order_price", "10"),
        (validation_request.account_context, "merchant_id", "002"),
        (report, "status", "completed"),
        (report.issues[0], "severity", "warning"),
        (report.unavailable_checks[0], "required", False),
    ):
        with pytest.raises(ValidationError, match="frozen"):
            setattr(record, field, value)


@pytest.mark.parametrize(
    "field", ["credentials", "raw_response", "company_order_number", "retry_count"]
)
def test_records_exclude_unapproved_adapter_and_creation_fields(validation_request, field):
    with pytest.raises(ValidationError):
        CompanyOrderValidationRequest.model_validate(
            validation_request.model_dump() | {field: "excluded"}
        )
    with pytest.raises(ValidationError):
        report_for(validation_request, **{field: "excluded"})


def test_async_port_with_synthetic_adapter_preserves_inputs_and_reports_multiple_problems(
    validation_request,
):
    class SyntheticValidation:
        async def validate_order(self, validation_request):
            return report_for(
                validation_request,
                status="incomplete",
                issues=[issue(), issue("warning", code="synthetic_warning", fields=[])],
                unavailable_checks=[unavailable()],
            )

    adapter: CompanyOrderValidationPort = SyntheticValidation()
    before = validation_request.model_dump_json()
    report = asyncio.run(adapter.validate_order(validation_request))
    assert len(report.issues) == 2
    assert report.blocks_submission
    assert report.matches_request(validation_request)
    assert validation_request.model_dump_json() == before
