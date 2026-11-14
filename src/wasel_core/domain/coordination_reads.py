"""Read-only delay events and clock inputs. Company capabilities remain unverified (T009)."""

from datetime import datetime
from typing import Self

from pydantic import Field, model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.logistics import LogisticsReadStatus, OrderStep
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class DelayEvent(Record):
    """A company's Delayed step, not a merchant claim or proof of physical custody."""

    event_reference: Text
    sequence: int = Field(strict=True, gt=0)
    company_order_number: Text
    merchant_id: Text
    step: OrderStep
    source_reference: Text

    @model_validator(mode="after")
    def check_step(self) -> Self:
        if self.step.status != "Delayed":
            raise ValueError("a delay event requires a Delayed step")
        return self


class DelayEventsRequest(Record):
    account_context: AccountContext
    after_sequence: int = Field(default=0, strict=True, ge=0)


class DelayEventsResult(Record):
    """Found with no events means none were reported after the cursor."""

    merchant_id: Text
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: LogisticsReadStatus
    reason: Text | None = None
    events: tuple[DelayEvent, ...] = ()

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == LogisticsReadStatus.FOUND:
            if self.reason is not None:
                raise ValueError("found requires no failure reason")
        elif self.events or self.reason is None:
            raise ValueError("other outcomes require a reason without events")
        sequences = [event.sequence for event in self.events]
        if sequences != sorted(set(sequences)):
            raise ValueError("events must be in increasing sequence")
        if len({event.event_reference for event in self.events}) != len(self.events):
            raise ValueError("delay event references must be unique")
        if any(event.merchant_id != self.merchant_id for event in self.events):
            raise ValueError("events must belong to the requested merchant")
        return self

    def matches_request(self, request: DelayEventsRequest) -> bool:
        return (
            self.merchant_id == request.account_context.merchant_id
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.account_context.checked_at
            and all(event.sequence > request.after_sequence for event in self.events)
        )


class ActiveCoordinationOrder(Record):
    """An active order's clock inputs; missing data stays missing, without guessed dates."""

    company_order_number: Text
    merchant_id: Text
    first_registered_at: Timestamp | None = None
    delivery_branch_id: Text | None = None
    current_step: OrderStep | None = None
    source_reference: Text

    @model_validator(mode="after")
    def check_registration(self) -> Self:
        if self.first_registered_at is not None and (
            self.current_step is None or self.first_registered_at > self.current_step.occurred_at
        ):
            raise ValueError("registration requires a current step at or after it")
        return self

    @property
    def current_branch_id(self) -> str | None:
        return self.current_step.branch_id if self.current_step else None

    @property
    def last_step_at(self) -> datetime | None:
        return self.current_step.occurred_at if self.current_step else None


class ActiveCoordinationOrdersRequest(Record):
    account_context: AccountContext


class ActiveCoordinationOrdersResult(Record):
    merchant_id: Text
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: LogisticsReadStatus
    reason: Text | None = None
    orders: tuple[ActiveCoordinationOrder, ...] = ()

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == LogisticsReadStatus.FOUND:
            if self.reason is not None:
                raise ValueError("found requires no failure reason")
        elif self.orders or self.reason is None:
            raise ValueError("other outcomes require a reason without orders")
        if any(order.merchant_id != self.merchant_id for order in self.orders):
            raise ValueError("orders must belong to the requested merchant")
        if len({order.company_order_number for order in self.orders}) != len(self.orders):
            raise ValueError("active orders must be unique")
        return self

    def matches_request(self, request: ActiveCoordinationOrdersRequest) -> bool:
        return (
            self.merchant_id == request.account_context.merchant_id
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.account_context.checked_at
        )
