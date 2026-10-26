"""Deployment-supplied shared settings; no per-merchant rule engine."""

from pydantic import StrictBool

from wasel_core.domain.accounts import AccountOrderDefaults
from wasel_core.domain.geographic_resolution import CompanyGeoSnapshot
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.records import Record, Text


class StatusMapping(Record):
    original_status: Text
    interpretation: Text


class CompanyPolicy(Record):
    company_reference: Text
    source_reference: Text
    simulated: StrictBool
    defaults: AccountOrderDefaults
    geography: CompanyGeoSnapshot | None = None
    operations_recipients: tuple[MessageRecipient, ...] = ()
    status_mappings: tuple[StatusMapping, ...] = ()

    def interpret_status(self, original_status: str) -> str:
        for mapping in self.status_mappings:
            if mapping.original_status == original_status:
                return mapping.interpretation
        return "unknown"
