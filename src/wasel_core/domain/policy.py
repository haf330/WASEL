"""Deployment-supplied shared settings; no per-merchant rule engine."""

from typing import Self

from pydantic import StrictBool, model_validator

from wasel_core.domain.accounts import AccountOrderDefaults
from wasel_core.domain.geographic_resolution import CompanyGeoSnapshot
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.records import Record, Text


class StatusMapping(Record):
    original_status: Text
    interpretation: Text


class BranchRecipient(Record):
    """Deployment-chosen pickup recipient (branch manager or customer service)."""

    branch_id: Text
    recipient: MessageRecipient


class CompanyPolicy(Record):
    company_reference: Text
    source_reference: Text
    simulated: StrictBool
    defaults: AccountOrderDefaults
    geography: CompanyGeoSnapshot | None = None
    operations_recipients: tuple[MessageRecipient, ...] = ()
    status_mappings: tuple[StatusMapping, ...] = ()
    pickup_recipients: tuple[BranchRecipient, ...] = ()
    pickup_fallback_recipient: MessageRecipient | None = None

    @model_validator(mode="after")
    def check_pickup_recipients(self) -> Self:
        branches = [item.branch_id for item in self.pickup_recipients]
        if len(branches) != len(set(branches)):
            raise ValueError("duplicate pickup branch recipients")
        return self

    def pickup_recipient_for(self, branch_id: str) -> MessageRecipient | None:
        """Branch mapping first, then the fallback; None means hold, never guess."""
        for item in self.pickup_recipients:
            if item.branch_id == branch_id:
                return item.recipient
        return self.pickup_fallback_recipient

    def interpret_status(self, original_status: str) -> str:
        for mapping in self.status_mappings:
            if mapping.original_status == original_status:
                return mapping.interpretation
        return "unknown"
