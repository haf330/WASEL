"""Complete WhatsApp review snapshots and trusted structured approval events."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from wasel_core.domain.cases import OrderConfirmation
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.messaging import MessageRecipient, MessageSendResult, TextMessage
from wasel_core.domain.order_checking import OrderCheckRequest, OrderCheckResult
from wasel_core.domain.order_summary import is_order_summary
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class ReviewKey(Record):
    merchant_id: Text
    draft_id: UUID


class SummaryReply(Record):
    """Trusted integration assertion, never free-text interpretation or read proof.

    Explicit correlation to the exact stored summary establishes presentation
    and approval together. Actor authentication and intent classification are
    integration responsibilities; a delivery/read receipt is not an approval.
    A correction request, even accompanied by approval words, is not approval.
    """

    message_reference: UUID
    message_fingerprint: Fingerprint
    recipient: MessageRecipient
    conversation_id: UUID
    actor_id: Text
    occurred_at: Timestamp
    evidence_reference: Text
    decision: Literal["confirm", "correction_requested"]


class OrderReview(Record):
    """Persisted latest complete review; absence of checks is a durable gate.

    Revision is storage concurrency metadata, not a business confirmation
    version. No caller-provided report can replace an invalidated report via
    the workflow: rechecking executes OrderChecker before installing findings.
    """

    request: OrderCheckRequest
    recipient: MessageRecipient
    conversation_id: UUID
    revision: Annotated[int, Field(strict=True, gt=0)] = 1
    checks: OrderCheckResult | None
    invalidation_reason: Text | None = None
    summary: TextMessage | None = None
    summary_prepared_at: Timestamp | None = None
    send_result: MessageSendResult | None = None
    reply: SummaryReply | None = None
    confirmation: OrderConfirmation | None = None

    @property
    def key(self) -> ReviewKey:
        return ReviewKey(
            merchant_id=self.request.order.merchant_id, draft_id=self.request.order.draft_id
        )

    @model_validator(mode="after")
    def check_snapshot(self) -> Self:
        if (
            self.request.order.source_channel != SourceChannel.WHATSAPP
            or self.recipient.channel != SourceChannel.WHATSAPP
        ):
            raise ValueError("this review is WhatsApp-only; website confirmation is company-owned")
        if (self.checks is None) != (self.invalidation_reason is not None):
            raise ValueError("missing checks require an explicit invalidation reason only")
        if self.checks is not None and not self.checks.matches_request(self.request):
            raise ValueError("review checks must match all current inputs")
        if (self.summary is None) != (self.summary_prepared_at is None):
            raise ValueError("summary and preparation time must be supplied together")
        if self.summary is None:
            if any(x is not None for x in (self.send_result, self.reply, self.confirmation)):
                raise ValueError("summary evidence requires a summary")
        else:
            if (
                not is_order_summary(self.summary.text, self.request.order)
                or self.summary.recipient != self.recipient
                or self.summary.conversation_id != self.conversation_id
            ):
                raise ValueError("summary must match the review recipient/conversation")
            if self.send_result is not None and (
                not self.send_result.matches_request(self.summary)
                or self.send_result.recorded_at < self.summary_prepared_at
            ):
                raise ValueError("send result must match summary and chronology")
            if self.reply is not None and not self.accepts_reply(self.reply):
                raise ValueError("reply must match summary, actor and chronology")
        if (self.confirmation is None) != (self.reply is None):
            raise ValueError("confirmation requires its correlated approving reply")
        if self.confirmation is not None:
            if (
                self.reply.decision != "confirm"
                or self.confirmation.confirmed_by != self.request.account_context.actor_id
                or not self.confirmation.matches_order(self.request.order)
                or self.confirmation.confirmed_at != self.reply.occurred_at
                or self.confirmation.evidence_reference != self.reply.evidence_reference
            ):
                raise ValueError(
                    "confirmation must preserve correlated actor/content/event evidence"
                )
        return self

    def accepts_reply(self, reply: SummaryReply) -> bool:
        return self.summary is not None and (
            reply.message_reference == self.summary.message_reference
            and reply.message_fingerprint == self.summary.fingerprint()
            and reply.recipient == self.recipient
            and reply.conversation_id == self.conversation_id
            and reply.actor_id == self.request.account_context.actor_id
            and reply.occurred_at >= self.summary_prepared_at
        )

    @property
    def confirmation_usable(self) -> bool:
        return (
            self.checks is not None
            and not self.checks.blocks_submission
            and self.confirmation is not None
        )
