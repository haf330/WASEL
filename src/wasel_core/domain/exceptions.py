"""Delivery-problem snapshots only; no persistence, interviews or resolution authority."""

from typing import Self
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from wasel_core.domain.records import Record, Text, Timestamp, utc_now


class AttributedStatement(Record):
    actor_reference: Text
    text: Text
    source_reference: Text
    recorded_at: Timestamp


class CompanyObservation(Record):
    description: Text
    source_reference: Text
    observed_at: Timestamp


class ExceptionCase(Record):
    exception_id: UUID = Field(default_factory=uuid4)
    merchant_id: Text
    company_order_number: Text
    problem: Text
    created_at: Timestamp = Field(default_factory=utc_now)
    statements: tuple[AttributedStatement, ...] = ()
    company_observations: tuple[CompanyObservation, ...] = ()
    closed_by: Text | None = None
    closed_at: Timestamp | None = None
    closure_reason: Text | None = None

    @model_validator(mode="after")
    def check_closure(self) -> Self:
        values = (self.closed_by, self.closed_at, self.closure_reason)
        if any(value is not None for value in values) and not all(
            value is not None for value in values
        ):
            raise ValueError("closure requires actor, time and reason together")
        if self.closed_at is not None and self.closed_at < self.created_at:
            raise ValueError("closure cannot precede case creation")
        return self
