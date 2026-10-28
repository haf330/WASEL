"""One initial creation claim, frozen evidence and honest local durability results."""

from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from wasel_core.domain.creation import CompanyOrderCreationResult
from wasel_core.domain.memory import SubmissionJournal
from wasel_core.domain.order_review import OrderReview, ReviewKey
from wasel_core.domain.records import Record, Text, Timestamp


class SubmissionRefused(ValueError):
    """Expected pre-dispatch gate; code contains no customer or adapter data."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class SubmissionExecution(Record):
    """Durable claim, not proof that a network call began or has stopped.

    No lease expires and no other caller can take over dispatch. A missing
    result requires reconciliation after the original execution has ended.
    """

    review: OrderReview
    journal: SubmissionJournal
    attempt_id: UUID
    case_revision: int = Field(strict=True, gt=0)
    result: CompanyOrderCreationResult | None = None
    interrupted_at: Timestamp | None = None

    @property
    def key(self) -> ReviewKey:
        return self.review.key

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        review, request = self.review, self.journal.request
        if not review.confirmation_usable:
            raise ValueError("execution requires usable checked confirmation")
        if (
            request.order.model_dump(mode="json") != review.request.order.model_dump(mode="json")
            or request.account_context != review.request.account_context
            or request.country_context != review.request.country_context
            or request.confirmation != review.confirmation
            or request.geo_resolution != review.checks.geo_resolution
        ):
            raise ValueError("creation inputs must preserve exact reviewed inputs")
        if self.result is not None:
            if (
                not self.result.matches_request(request)
                or self.result.submission.recorded_at < self.journal.recorded_at
                or self.interrupted_at is not None
            ):
                raise ValueError("unusable execution result")
        if self.interrupted_at is not None and self.interrupted_at < self.journal.recorded_at:
            raise ValueError("interruption cannot precede claim")
        return self


class SubmissionOutcome(Record):
    """Observed company outcome and local durability are separate facts.

    An unfinished claim can still be active; reconciliation_required does not
    authorize lookup while it runs. Lookup execution is outside this slice.
    """

    execution: SubmissionExecution
    persistence: Literal["confirmed", "unconfirmed"] = "confirmed"
    observed_result: CompanyOrderCreationResult | None = None
    warning: Text | None = None

    @model_validator(mode="after")
    def check_observation(self) -> Self:
        if self.persistence == "confirmed":
            if self.observed_result is not None or self.warning is not None:
                raise ValueError("confirmed persistence uses the saved execution result")
        elif self.warning is None:
            raise ValueError("unconfirmed persistence requires an explicit warning")
        if self.observed_result is not None and (
            not self.observed_result.matches_request(self.execution.journal.request)
            or self.observed_result.submission.recorded_at < self.execution.journal.recorded_at
        ):
            raise ValueError("observed result must match the frozen request")
        return self

    @property
    def result(self) -> CompanyOrderCreationResult | None:
        return self.observed_result or self.execution.result

    @property
    def reconciliation_required(self) -> bool:
        return (
            self.persistence == "unconfirmed"
            or self.result is None
            or self.result.submission.status == "unknown"
        )

    @property
    def status(self) -> str:
        return self.result.submission.status.value if self.result is not None else "unfinished"
