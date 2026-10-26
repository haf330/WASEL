"""Single-recipient plain-text requests and reported outcomes, never delivery proof."""

from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import model_validator

from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class MessageStatus(StrEnum):
    ACCEPTED = "accepted"
    DELIVERED = "delivered"
    FAILED = "failed"
    UNKNOWN = "unknown"


class MessageRecipient(Record):
    channel: SourceChannel
    recipient_reference: Text


class TextMessage(Record):
    message_reference: UUID
    recipient: MessageRecipient
    text: Text
    conversation_id: UUID | None = None


class MessageSendResult(Record):
    message_reference: UUID
    input_fingerprint: Fingerprint
    status: MessageStatus
    recorded_at: Timestamp
    provider_reference: Text | None = None
    reason: Text | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status in (MessageStatus.ACCEPTED, MessageStatus.DELIVERED):
            if self.provider_reference is None or self.reason is not None:
                raise ValueError("successful report requires provider reference and no reason")
        elif self.reason is None:
            raise ValueError("failed/unknown report requires a safe reason")
        return self

    def matches_request(self, request: TextMessage) -> bool:
        return (
            self.message_reference == request.message_reference
            and self.input_fingerprint == request.fingerprint()
        )


class MessageDeliveryUpdate(Record):
    message_reference: UUID
    provider_reference: Text
    status: MessageStatus
    occurred_at: Timestamp
    evidence_reference: Text
