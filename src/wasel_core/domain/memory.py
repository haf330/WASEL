"""History records; no conversation, dispatch or recovery workflow executes here."""

import json
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import Field, field_validator, model_validator

from wasel_core.domain.creation import CompanyOrderCreationRequest, CompanyOrderCreationResult
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.records import Record, Text, Timestamp, utc_now


class Conversation(Record):
    conversation_id: UUID = Field(default_factory=uuid4)
    merchant_id: Text
    actor_reference: Text
    channel: SourceChannel
    operation: Text
    opened_at: Timestamp = Field(default_factory=utc_now)
    closed_at: Timestamp | None = None

    @model_validator(mode="after")
    def check_times(self) -> Self:
        if self.closed_at is not None and self.closed_at < self.opened_at:
            raise ValueError("conversation cannot close before opening")
        return self


class MessageIdentity(Record):
    channel: SourceChannel
    integration_reference: Text
    sender_reference: Text
    message_id: Text


class ConversationMessage(Record):
    conversation_id: UUID
    merchant_id: Text
    identity: MessageIdentity
    direction: Literal["incoming", "outgoing"]
    text: Text
    reply_to_message_id: Text | None = None
    file_references: tuple[Text, ...] = ()
    recorded_at: Timestamp


class AuditEntry(Record):
    event_id: UUID = Field(default_factory=uuid4)
    merchant_id: Text
    actor_reference: Text
    action: Text
    subject_reference: Text
    outcome: Text
    recorded_at: Timestamp = Field(default_factory=utc_now)

    @field_validator("action", "outcome")
    @classmethod
    def require_codes(cls, value: str) -> str:
        if not all(char.isascii() and (char.isalnum() or char in "_.:-") for char in value):
            raise ValueError("audit action/outcome use codes, never message bodies or raw payloads")
        return value


class SubmissionJournal(Record):
    request: CompanyOrderCreationRequest
    adapter_reference: Text
    translated_parameters_json: Text
    recorded_at: Timestamp

    @field_validator("translated_parameters_json")
    @classmethod
    def require_json_object(cls, value: str) -> str:
        if not isinstance(json.loads(value), dict):
            raise ValueError("translated parameters must be a JSON object without credentials")
        return value

    @model_validator(mode="after")
    def check_time(self) -> Self:
        if self.recorded_at < self.request.confirmation.confirmed_at:
            raise ValueError("journal cannot precede confirmation")
        return self


class SubmissionAttempt(Record):
    event_id: UUID = Field(default_factory=uuid4)
    attempt_id: UUID
    submission_reference: UUID
    kind: Literal["prepared", "dispatch_started", "result", "interrupted"]
    recorded_at: Timestamp
    result: CompanyOrderCreationResult | None = None

    @model_validator(mode="after")
    def check_result(self) -> Self:
        if (self.kind == "result") != (self.result is not None):
            raise ValueError("only a result event requires a creation result")
        if self.result is not None:
            if self.result.submission.submission_reference != self.submission_reference:
                raise ValueError("attempt result reference mismatch")
            if self.result.submission.recorded_at > self.recorded_at:
                raise ValueError("result cannot be recorded before outcome time")
        return self
