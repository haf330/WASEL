"""Confirmation-time business evidence, without model or provider payloads."""

from typing import Self
from uuid import UUID

from pydantic import JsonValue, model_validator

from wasel_core.domain.cases import OrderConfirmation
from wasel_core.domain.messaging import MessageSendResult, TextMessage
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.order_review import ReviewKey, SummaryReply
from wasel_core.domain.order_summary import order_summary_for_order
from wasel_core.domain.records import Record, Text, Timestamp


class HistorySource(Record):
    message_id: Text
    text: Text
    received_at: Timestamp | None


class HistoryQuote(Record):
    message_id: Text
    excerpt: Text


class HistoryChange(Record):
    revision: int
    field: Text
    before: JsonValue
    after: JsonValue
    evidence: tuple[HistoryQuote, ...]
    applied_at: Timestamp | None


class HistorySummary(Record):
    order: CanonicalOrderDraft
    message: TextMessage
    prepared_at: Timestamp
    send_result: MessageSendResult | None

    @model_validator(mode="after")
    def check_summary(self) -> Self:
        if self.message.text != order_summary_for_order(self.order):
            raise ValueError("history summary must preserve exact business content")
        if self.send_result and (
            not self.send_result.matches_request(self.message)
            or self.send_result.recorded_at < self.prepared_at
        ):
            raise ValueError("history send evidence does not match summary")
        return self


class ConfirmedOrderHistory(Record):
    key: ReviewKey
    conversation_id: UUID
    actor_id: Text
    changes: tuple[HistoryChange, ...]
    sources: tuple[HistorySource, ...]
    summaries: tuple[HistorySummary, ...]
    confirmation: OrderConfirmation
    reply: SummaryReply
    approval_message_id: Text
    complete: bool

    @property
    def reference(self) -> str:
        # Confirmation identity survives retries; a later approval gets its own archive.
        import hashlib

        return hashlib.sha256(self.confirmation.model_dump_json().encode()).hexdigest()

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        sources = {source.message_id: source for source in self.sources}
        if len(sources) != len(self.sources) or not self.summaries:
            raise ValueError("unique sources and a confirmed summary are required")
        references = set()
        for summary in self.summaries:
            if (
                summary.order.draft_id != self.key.draft_id
                or summary.order.merchant_id != self.key.merchant_id
                or summary.message.conversation_id != self.conversation_id
                or summary.message.message_reference in references
            ):
                raise ValueError("summary history identity mismatch")
            references.add(summary.message.message_reference)
        latest = self.summaries[-1]
        reply = self.reply
        source = sources.get(self.approval_message_id)
        if (
            source is None
            or source.received_at != reply.occurred_at
            or reply.decision != "confirm"
            or reply.actor_id != self.actor_id
            or reply.conversation_id != self.conversation_id
            or reply.recipient != latest.message.recipient
            or reply.message_reference != latest.message.message_reference
            or reply.message_fingerprint != latest.message.fingerprint()
            or reply.occurred_at < latest.prepared_at
            or reply.evidence_reference != f"merchant-message:{self.approval_message_id}"
            or not self.confirmation.matches_order(latest.order)
            or self.confirmation.confirmed_by != self.actor_id
            or self.confirmation.confirmed_at != reply.occurred_at
            or self.confirmation.evidence_reference != reply.evidence_reference
        ):
            raise ValueError("history confirmation evidence mismatch")
        for change in self.changes:
            for quote in change.evidence:
                if (
                    quote.message_id not in sources
                    or quote.excerpt not in sources[quote.message_id].text
                ):
                    raise ValueError("history change quote must match a retained source")
        return self
