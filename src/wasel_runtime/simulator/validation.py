"""Deliberately invented validation outcomes, never replicated Talabetak rules."""

from wasel_core.domain.validation import (
    CompanyOrderValidationResult,
    CompanyValidationIssue,
    UnavailableCompanyCheck,
)


def synthetic_issue():
    return CompanyValidationIssue(
        code="synthetic_parcel_rule",
        message="Synthetic test parcel restriction",
        severity="error",
        fields=("parcel_count",),
    )


class SimulatedValidation:
    def __init__(self, accounts, state):
        self.accounts = accounts
        self.state = state

    def validate(self, request, scenario):
        fields = dict(
            draft_id=request.order.draft_id,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.state.now(),
        )
        if not self.accounts.allows(request.account_context):
            return CompanyOrderValidationResult(
                **fields, status="access_denied", reason="Synthetic access denied"
            )
        if scenario.availability != "available":
            status = (
                "temporarily_unavailable"
                if scenario.availability == "unavailable"
                else "invalid_company_data"
            )
            return CompanyOrderValidationResult(
                **fields, status=status, reason="Synthetic validation failure"
            )
        if scenario.validation == "partial":
            return CompanyOrderValidationResult(
                **fields,
                status="incomplete",
                issues=(synthetic_issue(),),
                unavailable_checks=(
                    UnavailableCompanyCheck(
                        code="synthetic_unavailable",
                        message="Synthetic required check unavailable",
                        required=True,
                    ),
                ),
            )
        return CompanyOrderValidationResult(
            **fields,
            status="completed",
            issues=(synthetic_issue(),) if scenario.validation == "errors" else (),
        )
