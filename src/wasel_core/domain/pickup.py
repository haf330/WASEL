"""Pickup coordination records; company observations are not delivery guarantees.

Owner decisions (2026-11-01): pickup orders and the merchant's pickup address and
branch come only from company records, never from WASEL cases. No real company
operation supplying them is known (T008); the simulator is the only source.
"""

from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.logistics import LogisticsReadStatus
from wasel_core.domain.messaging import (
    MessageRecipient,
    MessageSendResult,
    MessageStatus,
    TextMessage,
)
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class PickupReadRequest(Record):
    """Trusted operation-start context; the company enforces current access."""

    account_context: AccountContext


class MerchantPickupProfile(Record):
    merchant_id: Text
    pickup_address: Text
    pickup_branch_id: Text
    observed_at: Timestamp
    source_reference: Text


class AwaitingPickupOrder(Record):
    """One company order the company reports as awaiting pickup."""

    company_order_number: Text
    original_status: Text
    observed_at: Timestamp


class _PickupReadResult(Record):
    merchant_id: Text
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: LogisticsReadStatus
    reason: Text | None = None

    def matches_request(self, request: PickupReadRequest) -> bool:
        return (
            self.merchant_id == request.account_context.merchant_id
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.account_context.checked_at
        )

    def check_status(self, has_payload: bool) -> None:
        if self.status == LogisticsReadStatus.FOUND:
            if self.reason is not None:
                raise ValueError("found requires no failure reason")
        elif has_payload or self.reason is None:
            raise ValueError("other outcomes require a reason without observations")


class MerchantPickupProfileResult(_PickupReadResult):
    profile: MerchantPickupProfile | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        self.check_status(self.profile is not None)
        if self.status == LogisticsReadStatus.FOUND:
            if self.profile is None:
                raise ValueError("found requires a pickup profile")
            if self.profile.merchant_id != self.merchant_id:
                raise ValueError("profile must belong to the requested merchant")
        return self


class AwaitingPickupOrdersResult(_PickupReadResult):
    """Found with no orders means the company reported none, not a failure."""

    orders: tuple[AwaitingPickupOrder, ...] = ()

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        self.check_status(bool(self.orders))
        numbers = [order.company_order_number for order in self.orders]
        if len(numbers) != len(set(numbers)):
            raise ValueError("awaiting orders require distinct company order numbers")
        return self


class PickupRequestState(StrEnum):
    HELD = "held"
    CLAIMED = "claimed"
    SENT = "sent"
    FAILED = "failed"
    UNKNOWN = "unknown"


class PickupHoldReason(StrEnum):
    PROFILE_UNAVAILABLE = "profile_unavailable"
    ORDERS_UNAVAILABLE = "orders_unavailable"
    NO_AWAITING_ORDERS = "no_awaiting_orders"
    NO_RECIPIENT = "no_recipient"


class PickupNoteKind(StrEnum):
    EXTRA_PACKAGES = "extra_packages"
    READY_TIME = "ready_time"
    DIFFERENT_LOCATION = "different_location"
    OTHER = "other"
    VEHICLE = "vehicle"  # TM4: car or motorcycle, as the merchant chose


class MerchantNote(Record):
    """A merchant statement passed on as said; never checked against company records."""

    kind: PickupNoteKind
    text: Text = Field(max_length=300)


class PickupRequest(Record):
    """WASEL's record of one pickup request and its single notification.

    Only a merchant-confirmed request is claimed (owner P8, 2026-11-01); an
    unconfirmed one is never saved. A claimed record is saved before sending,
    so an interrupted, failed or unknown send is never repeated automatically.
    The record does not decide which orders count; the company's
    awaiting-pickup read does.
    """

    pickup_reference: UUID
    merchant_id: Text
    requested_by: Text
    created_at: Timestamp
    state: PickupRequestState
    hold_reason: PickupHoldReason | None = None
    detail: Text | None = None
    profile: MerchantPickupProfile | None = None
    orders: tuple[AwaitingPickupOrder, ...] = ()
    recipient: MessageRecipient | None = None
    # The merchant message that confirmed, and notes taken from the conversation (P8/P9).
    confirmation: Text | None = None
    notes: tuple[MerchantNote, ...] = ()
    message: TextMessage | None = None
    send_result: MessageSendResult | None = None

    @model_validator(mode="after")
    def check_state(self) -> Self:
        if self.profile is not None and self.profile.merchant_id != self.merchant_id:
            raise ValueError("profile must belong to the request merchant")
        numbers = [order.company_order_number for order in self.orders]
        if len(numbers) != len(set(numbers)):
            raise ValueError("pickup orders require distinct company order numbers")
        if self.state == PickupRequestState.HELD:
            if self.hold_reason is None or self.detail is None:
                raise ValueError("held request requires a hold reason and detail")
            if self.message is not None or self.send_result is not None:
                raise ValueError("held request cannot contain a notification")
            if self.confirmation is not None or self.notes:
                raise ValueError("held request has no merchant confirmation or notes")
            return self
        if self.hold_reason is not None:
            raise ValueError("only held requests have a hold reason")
        if self.profile is None or not self.orders or self.recipient is None:
            raise ValueError("notification requires profile, orders and recipient")
        if self.confirmation is None:
            raise ValueError("notification requires the merchant's confirmation")
        if self.message is None or self.message.recipient != self.recipient:
            raise ValueError("notification must be addressed to the chosen recipient")
        if self.state == PickupRequestState.CLAIMED:
            if self.send_result is not None:
                raise ValueError("claimed request has no send result yet")
            return self
        if self.state == PickupRequestState.UNKNOWN and self.send_result is None:
            if self.detail is None:
                raise ValueError("unknown send without a result requires detail")
            return self
        if self.send_result is None or not self.send_result.matches_request(self.message):
            raise ValueError("send outcome must match the claimed notification")
        expected = {
            PickupRequestState.SENT: (MessageStatus.ACCEPTED, MessageStatus.DELIVERED),
            PickupRequestState.FAILED: (MessageStatus.FAILED,),
            PickupRequestState.UNKNOWN: (MessageStatus.UNKNOWN,),
        }[self.state]
        if self.send_result.status not in expected:
            raise ValueError("request state must agree with the send outcome")
        return self
