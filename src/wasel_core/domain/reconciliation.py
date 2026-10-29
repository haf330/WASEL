"""One bounded investigation; separate company evidence from creation history."""

from typing import Literal, Self

from pydantic import Field, model_validator

from wasel_core.domain.accounts import AccountContextRequest, AccountContextResult
from wasel_core.domain.lookup import CompanyOrderLookupRequest, CompanyOrderLookupResult
from wasel_core.domain.records import Record, Text, Timestamp
from wasel_core.domain.submission import SubmissionExecution


class ReconciliationRefused(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class ReconciliationExecution(Record):
    """A single durable claim, never a lease or permission to replay.

    Temporary restriction: separate safe recovery must later settle resumption
    of interrupted/denied/inconclusive investigations. No creation authority.
    Original creation evidence is retained unchanged, even after lookup found.
    """

    submission: SubmissionExecution
    account_request: AccountContextRequest
    claimed_at: Timestamp
    case_revision: int = Field(strict=True, gt=0)
    account_result: AccountContextResult | None = None
    account_recorded_at: Timestamp | None = None
    lookup_request: CompanyOrderLookupRequest | None = None
    lookup_prepared_at: Timestamp | None = None
    result: CompanyOrderLookupResult | None = None
    interrupted_at: Timestamp | None = None
    case_application: Literal["not_applied", "applied", "revision_conflict"] = "not_applied"
    applied_revision: int | None = Field(default=None, strict=True, gt=0)

    @property
    def key(self):
        return self.submission.key

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        original = self.submission
        if original.result is None or original.result.submission.status != "unknown":
            raise ValueError("only a saved unknown creation is eligible")
        if self.claimed_at < original.result.submission.recorded_at:
            raise ValueError("reconciliation cannot precede creation outcome")
        if self.account_request.merchant_id != self.key.merchant_id:
            raise ValueError("lookup must select the exact saved merchant")
        if (self.account_result is None) != (self.account_recorded_at is None):
            raise ValueError("account evidence requires its recording time")
        lower = self.claimed_at
        if self.account_result is not None:
            if self.account_recorded_at < lower:
                raise ValueError("account evidence precedes claim")
            lower = self.account_recorded_at
            context = self.account_result.context
            if context is not None and (
                context.merchant_id != self.key.merchant_id
                or not self.claimed_at <= context.checked_at <= lower
            ):
                raise ValueError("unusable lookup-operation context")
            if (self.account_result.status == "ready") != (self.lookup_request is not None):
                raise ValueError("ready context requires the frozen lookup request")
        elif self.lookup_request is not None:
            raise ValueError("lookup requires established account evidence")
        if (self.lookup_request is None) != (self.lookup_prepared_at is None):
            raise ValueError("lookup request requires preparation time")
        if self.lookup_request is not None:
            request = self.lookup_request
            if (
                request.creation_request.model_dump(mode="json")
                != original.journal.request.model_dump(mode="json")
                or request.account_context != self.account_result.context
                or self.lookup_prepared_at < lower
            ):
                raise ValueError("lookup must preserve exact original and new context")
            lower = self.lookup_prepared_at
        if self.result is not None:
            if (
                self.lookup_request is None
                or not self.result.matches_request(self.lookup_request)
                or self.result.evaluated_at < lower
                or self.interrupted_at is not None
            ):
                raise ValueError("unusable lookup result or chronology")
        if self.interrupted_at is not None and self.interrupted_at < lower:
            raise ValueError("interruption precedes execution evidence")
        found = self.result is not None and self.result.status == "found"
        if (self.case_application != "not_applied") != found:
            raise ValueError("only found records case application or conflict")
        if (self.applied_revision is not None) != (self.case_application == "applied"):
            raise ValueError("only applied case requires its resulting revision")
        if self.applied_revision is not None and self.applied_revision != self.case_revision + 1:
            raise ValueError("case application must increment the claimed revision")
        return self


class ReconciliationOutcome(Record):
    """An observation survives failed/uncertain storage without granting replay."""

    execution: ReconciliationExecution
    persistence: Literal["confirmed", "unconfirmed"] = "confirmed"
    observed_account_result: AccountContextResult | None = None
    observed_result: CompanyOrderLookupResult | None = None
    warning: Text | None = None

    @model_validator(mode="after")
    def check_observation(self) -> Self:
        if self.persistence == "confirmed" and (
            self.observed_result is not None or self.observed_account_result is not None
        ):
            raise ValueError("confirmed outcomes use durable evidence")
        if self.persistence == "unconfirmed" and self.warning is None:
            raise ValueError("unconfirmed persistence requires a warning")
        if self.observed_result is not None and (
            self.execution.lookup_request is None
            or not self.observed_result.matches_request(self.execution.lookup_request)
            or self.observed_result.evaluated_at < self.execution.lookup_prepared_at
        ):
            raise ValueError("observed lookup must match exact saved request and chronology")
        return self

    @property
    def result(self):
        return self.observed_result or self.execution.result

    @property
    def status(self) -> str:
        if self.result is not None:
            return self.result.status.value
        account = self.observed_account_result or self.execution.account_result
        return (
            account.status.value
            if account is not None and account.status != "ready"
            else "unfinished"
        )

    @property
    def company_order_number(self) -> str | None:
        return self.result.company_order_number if self.result is not None else None

    @property
    def case_application(self) -> str:
        return self.execution.case_application if self.persistence == "confirmed" else "unconfirmed"

    @property
    def uncertainty_remaining(self) -> bool:
        return (
            self.persistence != "confirmed"
            or self.status not in ("found", "not_created")
            or self.execution.case_application == "revision_conflict"
        )
