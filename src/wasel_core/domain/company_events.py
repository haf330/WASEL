"""Company updates read page by page from a saved position (SV50, decisions CC1–CC3).

Access-independent: any company connection (an API, a database reader, files) produces these
records. The shapes follow WASEL's proposed contract (C5); no Talabetak feed is verified.
"""

from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.coordination import CancellationRejection
from wasel_core.domain.logistics import LogisticsReadStatus
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class CompanyEventKind(StrEnum):
    CANCELLATION_REJECTED = "cancellation.rejected"
    ORDER_DELAYED = "order.delayed"
    ORDER_CHANGED = "order.changed"
    # A kind WASEL does not handle; kept for the record, never guessed at.
    OTHER = "other"


class CompanyEvent(Record):
    """One company update. `event_id` is the company's own stable identity; repeats of it
    are ignored. `step_sequence` is the order step the update is about, when given."""

    event_id: Text
    kind: CompanyEventKind
    original_type: Text
    sequence: int = Field(strict=True, gt=0)
    company_order_number: Text
    merchant_id: Text
    occurred_at: Timestamp
    source_reference: Text
    step_sequence: int | None = Field(default=None, strict=True, gt=0)
    # A rejection carries its full record, contact already resolved by the connection.
    rejection: CancellationRejection | None = None

    @model_validator(mode="after")
    def check_kind(self) -> Self:
        if (self.kind == CompanyEventKind.CANCELLATION_REJECTED) != (self.rejection is not None):
            raise ValueError("a rejection event carries exactly its rejection record")
        if self.kind == CompanyEventKind.ORDER_DELAYED and self.step_sequence is None:
            raise ValueError("a delay event names its step")
        return self


# SV51 (CC6): ask for the company's current position instead of reading from its oldest
# kept update. A page for it has no events, only where to continue.
LATEST = "LATEST"
# After an expired position: read from the oldest update the company still keeps (CC3/CC7).
OLDEST_KEPT = "START"


class CompanyEventsRequest(Record):
    """`cursor` is the saved position, LATEST for the company's current position, or
    OLDEST_KEPT for the oldest update it still keeps."""

    account_context: AccountContext
    cursor: Text = LATEST
    limit: int = Field(default=100, strict=True, gt=0, le=500)


class CompanyEventsPage(Record):
    """One page. Found with no events means nothing new, not a failure. `next_cursor` is where
    to continue, even when `has_more` is false. `cursor_expired` means the company no longer
    keeps events from the requested position (CC3)."""

    merchant_id: Text
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: LogisticsReadStatus
    reason: Text | None = None
    events: tuple[CompanyEvent, ...] = ()
    next_cursor: Text | None = None
    has_more: bool = False
    cursor_expired: bool = False

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == LogisticsReadStatus.FOUND:
            if self.reason is not None or self.cursor_expired:
                raise ValueError("found requires no failure reason")
            if self.next_cursor is None:
                raise ValueError("a found page says where to continue")
        elif self.events or self.reason is None or self.has_more:
            raise ValueError("other outcomes require a reason without events")
        if self.cursor_expired and self.status != LogisticsReadStatus.NO_INFORMATION:
            raise ValueError("an expired position reads as no information")
        if len({event.event_id for event in self.events}) != len(self.events):
            raise ValueError("event identities must be unique within a page")
        if any(event.merchant_id != self.merchant_id for event in self.events):
            raise ValueError("events must belong to the requested merchant")
        return self

    def matches_request(self, request: CompanyEventsRequest) -> bool:
        return (
            self.merchant_id == request.account_context.merchant_id
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.account_context.checked_at
        )


class FeedPoll(Record):
    """What one reading pass did, for the health view and alerts (step 2)."""

    merchant_id: Text
    status: LogisticsReadStatus
    reason: Text | None = None
    pages: int = Field(default=0, ge=0)
    events: int = Field(default=0, ge=0)
    handled: int = Field(default=0, ge=0)
    repeated: int = Field(default=0, ge=0)
    # SV51: missed updates too old to open a case (CC7); a fresh start from now (CC6).
    too_old: int = Field(default=0, ge=0)
    started_from_now: bool = False
    expired: bool = False
    more_waiting: bool = False
