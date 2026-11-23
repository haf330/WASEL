"""Changing an order already sent to the company: contracts only, no workflow.

Owner decisions AM1-AM9 (2026-11-23) are WASEL's assumptions against the simulated
company, not company rules: no real Talabetak change operation, status cut-off or
parcel rule is known (T003). A change is allowed only while the company shows the
order as New Order (AM1); at least one parcel stays (AM4); the six details a merchant
gives for a new order may change (AM6); an unclear send is looked up before any retry
(AM7). Only orders whose full details the company returns can be changed (AM9).
"""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import Field, model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.enums import CompanyOrderRejectionKind, Currency
from wasel_core.domain.logistics import LogisticsReadStatus
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp
from wasel_core.domain.validation import CompanyValidationIssue

Price = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
ParcelCount = Annotated[int, Field(strict=True, gt=0)]


class OrderChange(Record):
    """New values for the details being changed; a field left unset stays as it is."""

    customer_name: Text | None = None
    customer_phone: Text | None = None
    address: Text | None = None
    order_price: Price | None = None
    currency: Currency | None = None
    parcel_count: ParcelCount | None = None
    parcel_description: Text | None = None

    @model_validator(mode="after")
    def check_some_change(self) -> Self:
        if not self.model_dump(exclude_none=True):
            raise ValueError("a change requires at least one new value")
        return self


class ChangeableOrder(Record):
    """The six details of one order as the company currently holds them (AM6)."""

    customer_name: Text
    customer_phone: Text
    address: Text
    order_price: Price
    currency: Currency | None = None
    parcel_count: ParcelCount = 1
    parcel_description: Text | None = None

    def changed_by(self, change: OrderChange) -> "ChangeableOrder":
        return ChangeableOrder.model_validate(
            self.model_dump() | change.model_dump(exclude_none=True)
        )


class OpenOrder(Record):
    """One unfinished order of the merchant, with the company's own status words.

    `details` is None when the company does not return all six details (for example
    an order entered on the company website); such orders cannot be changed (AM9).
    """

    company_order_number: Text
    original_status: Text
    details: ChangeableOrder | None = None
    observed_at: Timestamp


class OpenOrdersRequest(Record):
    """Trusted operation-start context; the company enforces current access."""

    account_context: AccountContext


class OpenOrdersResult(Record):
    """Found with no orders means the company reported none, not a failure."""

    merchant_id: Text
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: LogisticsReadStatus
    reason: Text | None = None
    orders: tuple[OpenOrder, ...] = ()

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == LogisticsReadStatus.FOUND:
            if self.reason is not None:
                raise ValueError("found requires no failure reason")
        elif self.orders or self.reason is None:
            raise ValueError("other outcomes require a reason without orders")
        numbers = [order.company_order_number for order in self.orders]
        if len(numbers) != len(set(numbers)):
            raise ValueError("open orders require distinct company order numbers")
        return self

    def matches_request(self, request: OpenOrdersRequest) -> bool:
        return (
            self.merchant_id == request.account_context.merchant_id
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.account_context.checked_at
        )


class CompanyOrderChangeRequest(Record):
    """One merchant-confirmed change, sent once under its own reference.

    Trusted workflow code shows the full updated summary and takes a fresh confirmation
    before building this. Keep the request and reference unchanged for any retry, and
    look the change up first when an earlier send's outcome is unknown (AM7).
    """

    company_order_number: Text
    account_context: AccountContext
    change: OrderChange
    change_reference: UUID
    confirmed_by: Text
    confirmed_at: Timestamp

    @model_validator(mode="after")
    def check_confirmer(self) -> Self:
        if self.confirmed_by != self.account_context.actor_id:
            raise ValueError("confirmer must match the acting account")
        return self


class OrderChangeStatus(StrEnum):
    CHANGED = "changed"
    REJECTED = "rejected"  # definitive refusal; nothing changed
    NOT_ALLOWED = "not_allowed"  # the order's status no longer allows a change (AM1)
    FAILED = "failed"  # a technical failure definitely prevented the change
    UNKNOWN = "unknown"  # whether the change was applied cannot be established


class CompanyOrderChangeResult(Record):
    change_reference: UUID
    company_order_number: Text
    input_fingerprint: Fingerprint
    status: OrderChangeStatus
    recorded_at: Timestamp
    order: ChangeableOrder | None = None
    rejection_kind: CompanyOrderRejectionKind | None = None
    issues: tuple[CompanyValidationIssue, ...] = ()
    original_status: Text | None = None
    reason: Text | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        changed = self.status == OrderChangeStatus.CHANGED
        if changed != (self.order is not None):
            raise ValueError("only a changed outcome carries the changed order")
        if changed != (self.reason is None):
            raise ValueError("every outcome except changed requires a reason")
        if (self.status == OrderChangeStatus.NOT_ALLOWED) != (self.original_status is not None):
            raise ValueError("only a not-allowed outcome carries the company status")
        if self.status != OrderChangeStatus.REJECTED and (self.rejection_kind or self.issues):
            raise ValueError("only a rejection carries a rejection kind or issues")
        if self.issues and self.rejection_kind != CompanyOrderRejectionKind.INVALID_INPUT:
            raise ValueError("issues belong only to an invalid-input rejection")
        return self

    def matches_request(self, request: CompanyOrderChangeRequest) -> bool:
        return (
            self.change_reference == request.change_reference
            and self.company_order_number == request.company_order_number
            and self.input_fingerprint == request.fingerprint()
        )


class OrderChangeLookupStatus(StrEnum):
    APPLIED = "applied"
    NOT_APPLIED = "not_applied"  # the company recorded a final outcome without the change
    INCONCLUSIVE = "inconclusive"
    ACCESS_DENIED = "access_denied"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_COMPANY_DATA = "invalid_company_data"


class CompanyOrderChangeLookupRequest(Record):
    """Read only: establish whether this exact change was applied; never send it."""

    change_request: CompanyOrderChangeRequest
    account_context: AccountContext

    @model_validator(mode="after")
    def check_merchant(self) -> Self:
        if self.account_context.merchant_id != self.change_request.account_context.merchant_id:
            raise ValueError("lookup must use the change's merchant")
        return self


class CompanyOrderChangeLookupResult(Record):
    change_reference: UUID
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: OrderChangeLookupStatus
    reason: Text | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if (self.status == OrderChangeLookupStatus.APPLIED) != (self.reason is None):
            raise ValueError("every outcome except applied requires a reason")
        return self

    def matches_request(self, request: CompanyOrderChangeLookupRequest) -> bool:
        return (
            self.change_reference == request.change_request.change_reference
            and self.input_fingerprint == request.fingerprint()
        )
