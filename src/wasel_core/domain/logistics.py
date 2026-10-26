"""Read-only lifecycle/custody contracts; supplied observations are not proven facts."""

from enum import StrEnum
from typing import Self

from pydantic import model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class LogisticsReadStatus(StrEnum):
    FOUND = "found"
    NO_INFORMATION = "no_information"
    ACCESS_DENIED = "access_denied"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_COMPANY_DATA = "invalid_company_data"


class CompanyOrderReadRequest(Record):
    company_order_number: Text
    account_context: AccountContext


class CompanyOrderStatus(Record):
    original_status: Text
    interpretation: Text = "unknown"
    observed_at: Timestamp
    source_reference: Text


class ParcelHolder(Record):
    kind: str
    reference: Text | None = None
    display_name: Text | None = None

    @model_validator(mode="after")
    def check_holder(self) -> Self:
        if self.kind not in ("person", "branch", "unknown"):
            raise ValueError("holder kind must be person, branch or unknown")
        if self.kind == "unknown" and (self.reference is not None or self.display_name is not None):
            raise ValueError("unknown holder cannot invent identity")
        if self.kind != "unknown" and self.reference is None:
            raise ValueError("known holder requires its company reference")
        return self


class ParcelCustody(Record):
    holder: ParcelHolder
    observed_at: Timestamp
    source_reference: Text
    parcel_reference: Text | None = None


class _ReadResult(Record):
    company_order_number: Text
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: LogisticsReadStatus
    reason: Text | None = None

    def matches_request(self, request: CompanyOrderReadRequest) -> bool:
        return (
            self.company_order_number == request.company_order_number
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.account_context.checked_at
        )

    def check_payload(self, present: bool) -> None:
        if self.status == LogisticsReadStatus.FOUND:
            if not present or self.reason is not None:
                raise ValueError("found requires observations and no failure reason")
        elif present or self.reason is None:
            raise ValueError("other outcomes require a reason without observations")


class CompanyOrderStatusResult(_ReadResult):
    order_status: CompanyOrderStatus | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        self.check_payload(self.order_status is not None)
        return self


class CompanyParcelCustodyResult(_ReadResult):
    observations: tuple[ParcelCustody, ...] = ()

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        self.check_payload(bool(self.observations))
        refs = [item.parcel_reference for item in self.observations]
        if len(refs) != len(set(refs)) or (len(refs) > 1 and None in refs):
            raise ValueError(
                "multiple custody observations require distinct company parcel references"
            )
        return self
