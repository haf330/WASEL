"""Lookup records for one saved creation request; no reconciliation executes."""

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
    field_validator,
    model_validator,
)

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.creation import CompanyOrderCreationRequest
from wasel_core.domain.enums import CompanyOrderLookupStatus


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


_Text = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]
_Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class CompanyOrderLookupRequest(_Record):
    """Original creation snapshot plus the lookup operation's trusted context.

    Never refresh fields inside the original request. Reuse operation-start
    context when continuing that operation; later operations supply their own.
    Only the merchant must agree with the original request here. The company
    determines the lookup actor's current permission, not these consistency checks.
    No creation result is required: an interrupted attempt may have none.
    """

    creation_request: CompanyOrderCreationRequest
    account_context: AccountContext

    @model_validator(mode="after")
    def check_merchant(self) -> Self:
        if self.account_context.merchant_id != self.creation_request.order.merchant_id:
            raise ValueError("lookup merchant must match the original creation request")
        return self

    def fingerprint(self) -> str:
        """Bind all exact lookup inputs, not company identity or external truth."""
        payload = {"version": 1, "request": self.model_dump(mode="json")}
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class CompanyOrderLookupResult(_Record):
    """Reported company evidence, separate from creation and submission state.

    Found requires the official number for this specific creation request.
    Not_created requires a safe reason explaining definitive company evidence;
    a negative search alone is inconclusive. All other outcomes also require a
    safe reason and cannot include an order number. Validation cannot establish
    the truth of evidence or that reason text is safe. No outcome alone authorizes retry.
    """

    submission_reference: UUID
    input_fingerprint: _Fingerprint
    evaluated_at: AwareDatetime
    status: CompanyOrderLookupStatus
    company_order_number: _Text | None = None
    reason: _Text | None = None

    @field_validator("evaluated_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == CompanyOrderLookupStatus.FOUND:
            if self.company_order_number is None or self.reason is not None:
                raise ValueError("found requires company_order_number only, without a reason")
        elif self.company_order_number is not None or self.reason is None:
            raise ValueError("non-found outcome requires a reason and no company order number")
        return self

    def matches_request(self, request: CompanyOrderLookupRequest) -> bool:
        """Check request reference, exact inputs and possible evaluation ordering.

        Decimal strings retain exact representation. This cannot prove a company
        match, noncreation, authorization, actual dispatch, or duplicate prevention.
        """
        return (
            self.submission_reference == request.creation_request.submission_reference
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.creation_request.confirmation.confirmed_at
            and self.evaluated_at >= request.account_context.checked_at
        )
