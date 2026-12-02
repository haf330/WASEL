"""Read-only lifecycle/custody contracts; supplied observations are not proven facts."""

from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class LogisticsReadStatus(StrEnum):
    FOUND = "found"
    NO_INFORMATION = "no_information"
    ACCESS_DENIED = "access_denied"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_COMPANY_DATA = "invalid_company_data"


class CompanyOrderReadRequest(Record):
    company_order_number: Text
    account_context: AccountContext


class CompanyOrderStatus(Record):
    original_status: Text
    interpretation: Text = "unknown"
    observed_at: Timestamp
    source_reference: Text


class ParcelHolder(Record):
    """Who the company lists as holding the parcel; not proof of where it physically is.

    A virtual holder is a company placeholder such as a warehouse, transfer line or
    cancel transfer, not a person who can be contacted.
    """

    kind: str
    reference: Text | None = None
    display_name: Text | None = None

    @model_validator(mode="after")
    def check_holder(self) -> Self:
        if self.kind not in ("person", "branch", "virtual", "unknown"):
            raise ValueError("holder kind must be person, branch, virtual or unknown")
        if self.kind == "unknown" and (self.reference is not None or self.display_name is not None):
            raise ValueError("unknown holder cannot invent identity")
        if self.kind != "unknown" and self.reference is None:
            raise ValueError("known holder requires its company reference")
        return self


class ParcelCustody(Record):
    holder: ParcelHolder
    observed_at: Timestamp
    source_reference: Text
    parcel_reference: Text | None = None


class OrderStep(Record):
    """One company timeline entry, kept as recorded; status words are not interpreted.

    The order's state is status, detail and holder together. Reasons can disagree
    between steps, and no step is evidence that a statement in it is true.
    """

    sequence: int = Field(strict=True, gt=0)
    status: Text
    detail: Text | None = None
    holder: ParcelHolder
    assigner: Text | None = None
    occurred_at: Timestamp
    reason: Text | None = None
    branch_id: Text | None = None


def detail_label(detail: str | None) -> str:
    """Read the company's detail label without the optional free-text note."""
    return (detail or "").partition(" | Note:")[0].strip()


class HolderContact(Record):
    reference: Text
    recipient: MessageRecipient


class CompanyOrderHistory(Record):
    """The company's step history for one order, oldest step first."""

    company_order_number: Text
    merchant_id: Text
    delivery_branch_id: Text | None = None
    # How to reach the people named as holders in the steps, when the company knows (T009).
    holder_contacts: tuple[HolderContact, ...] = ()
    merchant_contact: MessageRecipient | None = None
    steps: tuple[OrderStep, ...] = Field(min_length=1)
    delay_count: int = Field(strict=True, ge=0)
    request_cancel_count: int = Field(strict=True, ge=0)
    observed_at: Timestamp
    source_reference: Text

    @model_validator(mode="after")
    def check_steps(self) -> Self:
        for earlier, later in zip(self.steps, self.steps[1:], strict=False):
            if later.sequence <= earlier.sequence:
                raise ValueError("order steps must be in increasing sequence")
            if later.occurred_at < earlier.occurred_at:
                raise ValueError("a later order step cannot precede an earlier one")
        return self

    @property
    def current_step(self) -> OrderStep:
        return self.steps[-1]

    def holder_contact(self, step_sequence: int | None = None) -> MessageRecipient | None:
        """How to reach the person holding at that step, or the latest person who held it.

        The holder at the chosen step may be a branch or virtual, which has no contact, and the
        latest person may no longer hold the parcel, or be someone other than a delivery driver.
        """
        people = [step for step in self.steps if step.holder.kind == "person"]
        if step_sequence is None:
            chosen = people[-1] if people else None
        else:
            chosen = next((step for step in people if step.sequence == step_sequence), None)
        if chosen is None:
            return None
        for contact in self.holder_contacts:
            if contact.reference == chosen.holder.reference:
                return contact.recipient
        return None


class OrderDetails(Record):
    """What a company record says about one order. A record can be wrong; it is not proof."""

    customer_name: Text
    customer_phone: Text
    alternative_phone: Text | None = None
    address: Text
    parcel_description: Text | None = None
    order_price: Text | None = None
    # Owner, 2026-11-25: an amount is shown with its currency ("30 USD"). Whether Talabetak's
    # record carries one is unverified; without it the details check says it is not given.
    currency: Text | None = None
    # Intake review finding 3, 2026-12-02: the merchant's handling instructions (for example
    # "Do not allow opening", an exchange) as submitted, so an opening or exchange dispute can be
    # checked against them. Which Talabetak field holds them is unverified. Left out of dumps
    # when absent so earlier records and fingerprints stay unchanged.
    special_instructions: Text | None = Field(default=None, exclude_if=lambda value: value is None)


class CompanyOrderDetails(Record):
    """The order as the company holds it now, and as the merchant first submitted it.

    The two can differ, which is itself evidence of where a wrong value came from. An order
    with no saved submission has `originally_submitted` empty.
    """

    company_order_number: Text
    merchant_id: Text
    current: OrderDetails
    originally_submitted: OrderDetails | None = None
    observed_at: Timestamp
    source_reference: Text


class _ReadResult(Record):
    company_order_number: Text
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: LogisticsReadStatus
    reason: Text | None = None

    def matches_request(self, request: CompanyOrderReadRequest) -> bool:
        return (
            self.company_order_number == request.company_order_number
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.account_context.checked_at
        )

    def check_payload(self, present: bool) -> None:
        if self.status == LogisticsReadStatus.FOUND:
            if not present or self.reason is not None:
                raise ValueError("found requires observations and no failure reason")
        elif present or self.reason is None:
            raise ValueError("other outcomes require a reason without observations")


class CompanyOrderStatusResult(_ReadResult):
    order_status: CompanyOrderStatus | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        self.check_payload(self.order_status is not None)
        return self


class CompanyParcelCustodyResult(_ReadResult):
    observations: tuple[ParcelCustody, ...] = ()

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        self.check_payload(bool(self.observations))
        refs = [item.parcel_reference for item in self.observations]
        if len(refs) != len(set(refs)) or (len(refs) > 1 and None in refs):
            raise ValueError(
                "multiple custody observations require distinct company parcel references"
            )
        return self


class CompanyOrderHistoryResult(_ReadResult):
    """Another merchant's order reads as no information, the same as a missing order."""

    history: CompanyOrderHistory | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        self.check_payload(self.history is not None)
        if (
            self.history is not None
            and self.history.company_order_number != self.company_order_number
        ):
            raise ValueError("history must be for the requested order")
        return self

    def matches_request(self, request: CompanyOrderReadRequest) -> bool:
        return super().matches_request(request) and (
            self.history is None or self.history.merchant_id == request.account_context.merchant_id
        )


class CompanyOrderDetailsResult(_ReadResult):
    """Another merchant's order reads as no information, the same as a missing order."""

    details: CompanyOrderDetails | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        self.check_payload(self.details is not None)
        if (
            self.details is not None
            and self.details.company_order_number != self.company_order_number
        ):
            raise ValueError("details must be for the requested order")
        return self

    def matches_request(self, request: CompanyOrderReadRequest) -> bool:
        return super().matches_request(request) and (
            self.details is None or self.details.merchant_id == request.account_context.merchant_id
        )
