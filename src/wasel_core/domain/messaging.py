"""Single-recipient plain-text requests and reported outcomes, never delivery proof."""

from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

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


class MessageChoice(Record):
    """One tappable option (M117). The id goes back with the tap; only title/description show."""

    choice_id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=24)
    description: str | None = Field(default=None, max_length=72)


class TextMessage(Record):
    message_reference: UUID
    recipient: MessageRecipient
    text: Text
    conversation_id: UUID | None = None
    # One-tap options (M117), at most 10. A channel without them sends the text alone, which
    # must stand on its own. Left out of the serialized form when empty, so fingerprints and
    # saved messages from before stay unchanged.
    choices: tuple[MessageChoice, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def _distinct_choices(self) -> Self:
        ids = [choice.choice_id for choice in self.choices]
        titles = [choice.title for choice in self.choices]
        if len(set(ids)) != len(ids) or len(set(titles)) != len(titles):
            raise ValueError("choice ids and titles must be unique")
        return self

    @model_serializer(mode="wrap")
    def _omit_empty_choices(self, handler):
        data = handler(self)
        if not self.choices:
            data.pop("choices", None)
        return data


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
