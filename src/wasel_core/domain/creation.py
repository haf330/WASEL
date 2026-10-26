"""Confirmed company-creation contracts; no creation or recovery executes here."""

import hashlib
import json
from typing import Annotated, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.cases import OrderConfirmation, OrderSubmission
from wasel_core.domain.enums import (
    CompanyOrderRejectionKind,
    CompanyValidationSeverity,
    SubmissionStatus,
)
from wasel_core.domain.geo import CountryCode, GeoResolution
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.validation import CompanyValidationIssue


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


_Text = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]
_Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class CompanyOrderCreationRequest(_Record):
    """Exact confirmed inputs from trusted workflow code, never credentials.

    The workflow enforces completed checks; no prior validation report is an
    input. Consistency does not prove identity, permission, or confirmation.
    Keep this snapshot and its reference unchanged for verified safe retries.
    Adapters must also preserve the exact translated company parameters.
    """

    order: CanonicalOrderDraft
    account_context: AccountContext
    confirmation: OrderConfirmation
    submission_reference: UUID
    country_context: CountryCode | None
    geo_resolution: GeoResolution | None = None

    @model_validator(mode="after")
    def check_inputs(self) -> Self:
        context = self.account_context
        if self.order.merchant_id != context.merchant_id:
            raise ValueError("order merchant must match account context")
        if self.order.created_by != context.actor_id:
            raise ValueError("order actor must match account context")
        if self.order.entry_mode != context.entry_mode:
            raise ValueError("order entry mode must match account context")
        if self.confirmation.confirmed_by != context.actor_id:
            raise ValueError("confirmer must match the acting account")
        if not self.confirmation.matches_order(self.order):
            raise ValueError("confirmation must match order business details")
        if self.geo_resolution is not None and not self.geo_resolution.matches_order(
            self.order, country_code=self.country_context
        ):
            raise ValueError("geography must match order and country context")
        return self

    def fingerprint(self) -> str:
        """Bind all stored inputs, preserving exact decimal strings.

        This detects changed inputs, not authorization, external truth, or API
        idempotency. It is not the company's duplicate-prevention mechanism.
        """
        payload = {"version": 1, "request": self.model_dump(mode="json")}
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class CompanyOrderCreationResult(_Record):
    """One reported outcome, not a case mutation or proof of an external event.

    Reuse OrderSubmission for exact core inputs, request reference, outcome time,
    and safe reason. Only accepted/rejected/failed/unknown are return outcomes.
    An unclassified definitive rejection has no rejection_kind or issues; do
    not invent an input or access classification from an unmapped response.
    """

    submission: OrderSubmission
    input_fingerprint: _Fingerprint
    company_order_number: _Text | None = None
    rejection_kind: CompanyOrderRejectionKind | None = None
    issues: tuple[CompanyValidationIssue, ...] = ()

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        status = self.submission.status
        if status not in (
            SubmissionStatus.ACCEPTED,
            SubmissionStatus.REJECTED,
            SubmissionStatus.FAILED,
            SubmissionStatus.UNKNOWN,
        ):
            raise ValueError("creation must return accepted, rejected, failed, or unknown")
        if (status == SubmissionStatus.ACCEPTED) != (self.company_order_number is not None):
            raise ValueError("only accepted requires company_order_number")
        if status != SubmissionStatus.REJECTED:
            if self.rejection_kind is not None or self.issues:
                raise ValueError("only rejected can contain rejection kind or input issues")
        elif self.rejection_kind == CompanyOrderRejectionKind.INVALID_INPUT:
            if not self.issues or any(
                issue.severity != CompanyValidationSeverity.ERROR for issue in self.issues
            ):
                raise ValueError("invalid_input rejection requires blocking error issues only")
        elif self.issues:
            raise ValueError("only invalid_input rejection can contain order findings")
        return self

    def matches_request(self, request: CompanyOrderCreationRequest) -> bool:
        """Check reference, exact snapshots, request fingerprint and event ordering.

        JSON comparison preserves decimal representation, unlike Decimal value
        equality. Matching cannot prove company creation, authority or retry safety.
        """
        submission = self.submission
        return (
            self.input_fingerprint == request.fingerprint()
            and submission.submission_reference == request.submission_reference
            and submission.submitted_order.model_dump(mode="json")
            == request.order.model_dump(mode="json")
            and (
                submission.submitted_geo_resolution.model_dump(mode="json")
                if submission.submitted_geo_resolution is not None
                else None
            )
            == (
                request.geo_resolution.model_dump(mode="json")
                if request.geo_resolution is not None
                else None
            )
            and submission.country_context == request.country_context
            and submission.recorded_at >= request.confirmation.confirmed_at
        )
