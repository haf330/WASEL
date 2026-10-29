"""One bounded investigation; separate company evidence from creation history."""

import hashlib
from typing import Literal, Self

from pydantic import Field, model_validator

from wasel_core.domain.accounts import AccountContext, AccountContextRequest, AccountContextResult
from wasel_core.domain.lookup import CompanyOrderLookupRequest, CompanyOrderLookupResult
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp
from wasel_core.domain.submission import SubmissionExecution


class ReconciliationRefused(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class SavedFoundApplication(Record):
    """Receipt for one local transition; the original lookup conflict stays history."""

    result_fingerprint: Fingerprint
    account_context: AccountContext
    applied_at: Timestamp
    expected_revision: int = Field(strict=True, gt=0)
    applied_revision: int = Field(strict=True, gt=0)

    @staticmethod
    def fingerprint_for(result: CompanyOrderLookupResult) -> str:
        return hashlib.sha256(result.model_dump_json().encode()).hexdigest()

    @model_validator(mode="after")
    def check_receipt(self) -> Self:
        if self.applied_revision != self.expected_revision + 1:
            raise ValueError("application must increment its expected revision")
        if self.applied_at < self.account_context.checked_at:
            raise ValueError("application cannot precede established authority")
        return self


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
    saved_found_application: SavedFoundApplication | None = None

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
        receipt = self.saved_found_application
        if receipt is not None and (
            not found
            or self.case_application != "revision_conflict"
            or receipt.result_fingerprint != SavedFoundApplication.fingerprint_for(self.result)
            or receipt.account_context.merchant_id != self.key.merchant_id
            or receipt.applied_at < self.result.evaluated_at
            or receipt.expected_revision < self.case_revision
        ):
            raise ValueError("application receipt must bind the saved found conflict")
        return self


class SavedFoundApplicationOutcome(Record):
    execution: ReconciliationExecution
    status: Literal[
        "applied", "already_applied", "revision_conflict", "incompatible", "unconfirmed"
    ]
    persistence: Literal["confirmed", "unconfirmed"] = "confirmed"
    case_revision: int | None = Field(default=None, strict=True, gt=0)
    warning: Text | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.execution.result is None or self.execution.result.status != "found":
            raise ValueError("application outcomes require saved found evidence")
        if (self.status == "unconfirmed") != (self.persistence == "unconfirmed"):
            raise ValueError("unconfirmed writes cannot claim application")
        if self.status in ("revision_conflict", "incompatible", "unconfirmed") and not self.warning:
            raise ValueError("unresolved application requires a warning")
        if self.status in ("applied", "already_applied") and self.case_revision is None:
            raise ValueError("confirmed application requires current case revision")
        if self.status == "applied" and self.execution.saved_found_application is None:
            raise ValueError("new application requires durable provenance")
        return self

    @property
    def company_order_number(self) -> str:
        return self.execution.result.company_order_number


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
        if self.persistence != "confirmed":
            return "unconfirmed"
        return (
            "applied"
            if self.execution.saved_found_application is not None
            else self.execution.case_application
        )

    @property
    def uncertainty_remaining(self) -> bool:
        return (
            self.persistence != "confirmed"
            or self.status not in ("found", "not_created")
            or self.case_application == "revision_conflict"
        )
