"""Immutable order case records; no persistence, authorization, or API calls."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from wasel_core.domain.enums import SubmissionStatus
from wasel_core.domain.geo import CountryCode, GeoResolution
from wasel_core.domain.models import CanonicalOrderDraft


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


_Text = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]
_Timestamp = Annotated[AwareDatetime, AfterValidator(_utc)]
_Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]

# Deliberate business-content allowlist. Metadata is not user-approved content.
_business_fields = frozenset(
    {
        "customer_name",
        "customer_phone",
        "alternative_phone",
        "original_address",
        "clarified_address",
        "map_link",
        "order_price",
        "currency",
        "parcel_count",
        "parcel_description",
        "weight_kg",
        "parcel_service",
        "fragile",
        "preferred_delivery_date",
        "preferred_time_window",
        "special_instructions",
    }
)


class OrderConfirmation(BaseModel):
    """Evidence that an actor approved specific business content.

    Actor identity and evidence are supplied by a trusted caller. Matching a
    fingerprint does not authenticate an actor or establish merchant ownership.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)

    confirmed_by: _Text
    confirmed_at: _Timestamp
    order_fingerprint: _Fingerprint
    evidence_reference: _Text

    @staticmethod
    def fingerprint_for(order: CanonicalOrderDraft) -> str:
        """Bind exact business details to this draft and owning merchant.

        Excludes timestamps, source references/channel, creator/entry metadata,
        and all geography. Decimal strings retain their stored precision.
        This detects changed content, not authorization or company acceptance.
        """
        payload = {
            "version": 1,
            "draft_id": str(order.draft_id),
            "merchant_id": order.merchant_id,
            "details": order.model_dump(mode="json", include=_business_fields),
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def matches_order(self, order: CanonicalOrderDraft) -> bool:
        return self.order_fingerprint == self.fingerprint_for(order)


class OrderSubmission(BaseModel):
    """Current state of one WASEL-initiated creation request.

    A reference identifies this request, not a new order or each network retry.
    Submitted snapshots preserve core inputs independently of later conclusions.
    Future adapters must also preserve the exact translated company parameters;
    this record deliberately excludes credentials and raw company payloads.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)

    status: SubmissionStatus = SubmissionStatus.NOT_ATTEMPTED
    submission_reference: UUID | None = None
    submitted_order: CanonicalOrderDraft | None = None
    submitted_geo_resolution: GeoResolution | None = None
    country_context: CountryCode | None = None
    recorded_at: _Timestamp | None = None
    reason: _Text | None = None

    @model_validator(mode="after")
    def check_submission(self) -> Self:
        if self.status == SubmissionStatus.NOT_ATTEMPTED:
            if any(
                value is not None
                for value in (
                    self.submission_reference,
                    self.submitted_order,
                    self.submitted_geo_resolution,
                    self.country_context,
                    self.recorded_at,
                    self.reason,
                )
            ):
                raise ValueError("not_attempted cannot contain a submission reference or details")
            return self

        if (
            self.submission_reference is None
            or self.submitted_order is None
            or self.recorded_at is None
        ):
            raise ValueError(
                "attempted submission requires reference, submitted_order, recorded_at"
            )
        if self.status in (SubmissionStatus.REJECTED, SubmissionStatus.FAILED):
            if self.reason is None:
                raise ValueError("rejected and failed require a reason")
        elif self.status != SubmissionStatus.UNKNOWN and self.reason is not None:
            raise ValueError("only rejected, failed, or unknown can contain a reason")
        if self.submitted_geo_resolution is not None and not (
            self.submitted_geo_resolution.matches_order(
                self.submitted_order, country_code=self.country_context
            )
        ):
            raise ValueError("submitted geography must match submitted order and country context")
        return self


class OrderCaseFile(BaseModel):
    """One immutable case for a complete order, regardless of entry channel.

    The draft UUID is the case identity; no separate case ID is generated.
    Company-owned creation can supply an official number without inventing
    WASEL confirmation or submission history. No result means not evaluated;
    missing/uncertain geography needs future operations review, not a block.

    Validators check one snapshot, not transition history, authenticated roles,
    company rules, retry safety, or whether an external event actually occurred.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)

    order: CanonicalOrderDraft
    country_context: CountryCode | None
    geo_resolution: GeoResolution | None = None
    confirmation: OrderConfirmation | None = None
    submission: OrderSubmission | None = None
    company_order_number: _Text | None = None
    created_at: _Timestamp = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: _Timestamp = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def draft_id(self) -> UUID:
        return self.order.draft_id

    @property
    def needs_operations_review(self) -> bool:
        return self.geo_resolution is None or self.geo_resolution.needs_operations_review

    @property
    def submission_status(self) -> SubmissionStatus:
        return self.submission.status if self.submission else SubmissionStatus.NOT_ATTEMPTED

    @model_validator(mode="after")
    def check_case(self) -> Self:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        if self.geo_resolution is not None and not self.geo_resolution.matches_order(
            self.order, country_code=self.country_context
        ):
            raise ValueError("geography must match order and country context")
        if self.confirmation is not None:
            if not self.confirmation.matches_order(self.order):
                raise ValueError("confirmation must match current order business details")
            if self.confirmation.confirmed_at > self.updated_at:
                raise ValueError("confirmation time cannot follow case updated_at")

        submission = self.submission
        if submission is None or submission.status == SubmissionStatus.NOT_ATTEMPTED:
            return self

        # Active submission fields have already been validated by OrderSubmission.
        if self.confirmation is None:
            raise ValueError("WASEL submission requires confirmation")
        if not self.confirmation.matches_order(submission.submitted_order):
            raise ValueError("submitted order must match the confirmed order")
        if submission.recorded_at < self.confirmation.confirmed_at:
            raise ValueError("submission time cannot precede confirmation")
        if submission.recorded_at > self.updated_at:
            raise ValueError("submission time cannot follow case updated_at")
        if submission.status == SubmissionStatus.ACCEPTED:
            if self.company_order_number is None:
                raise ValueError("accepted submission requires company_order_number")
        elif self.company_order_number is not None:
            raise ValueError("company order number requires accepted WASEL submission")
        return self
