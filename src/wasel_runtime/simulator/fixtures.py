"""Validated synthetic catalogs; add scenarios as data, capabilities as separate modules."""

import json
from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, model_validator

from wasel_core.domain.accounts import AccountOrderDefaults
from wasel_core.domain.enums import EntryMode
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.records import Record, Text


class MerchantPickupFixture(Record):
    """Invented pickup address and branch; not a company merchant record."""

    pickup_address: Text
    pickup_branch_id: Text


class MerchantFixture(Record):
    merchant_id: Text
    display_name: Text
    defaults: AccountOrderDefaults = AccountOrderDefaults()
    pickup: MerchantPickupFixture | None = None
    coordination_contact: MessageRecipient | None = None


class AccountFixture(Record):
    actor_reference: Text
    actor_id: Text
    entry_mode: EntryMode
    merchant_ids: tuple[Text, ...]
    enabled: StrictBool = True


class AccountCatalog(Record):
    merchants: tuple[MerchantFixture, ...]
    accounts: tuple[AccountFixture, ...]

    @model_validator(mode="after")
    def check_references(self) -> Self:
        merchants = [m.merchant_id for m in self.merchants]
        actors = [a.actor_id for a in self.accounts]
        refs = [a.actor_reference for a in self.accounts]
        for values in (merchants, actors, refs):
            if len(values) != len(set(values)):
                raise ValueError("duplicate fixture identity")
        for account in self.accounts:
            if len(account.merchant_ids) != len(set(account.merchant_ids)):
                raise ValueError("duplicate merchant access")
            if not set(account.merchant_ids).issubset(merchants):
                raise ValueError("fixture account refers to an unknown merchant")
        return self


class Scenario(Record):
    name: Text
    description: Text
    duplicate_protection: StrictBool
    creation: Literal["accepted", "lost_reply", "rejected", "failed"] = "accepted"
    # Order changes (AM1-AM9); synthetic outcomes, not company rules.
    change: Literal["changed", "lost_reply", "rejected", "failed"] = "changed"
    availability: Literal["available", "unavailable", "invalid_data"] = "available"
    validation: Literal["valid", "errors", "partial"] = "valid"
    visibility_delay_seconds: Annotated[int, Field(strict=True, ge=0, le=86400)] = 0


class ScenarioCatalog(Record):
    default: Text
    scenarios: tuple[Scenario, ...]

    @model_validator(mode="after")
    def check_names(self) -> Self:
        names = [s.name for s in self.scenarios]
        if len(names) != len(set(names)) or self.default not in names:
            raise ValueError("scenario names must be unique and include the default")
        return self

    def get(self, name: str | None) -> Scenario:
        for scenario in self.scenarios:
            if scenario.name == (name or self.default):
                return scenario
        raise ValueError("unknown simulator scenario")


def load_catalogs(settings) -> tuple[AccountCatalog, ScenarioCatalog]:
    return (
        AccountCatalog.model_validate(
            json.loads(settings.accounts_file.read_text(encoding="utf-8"))
        ),
        ScenarioCatalog.model_validate(
            json.loads(settings.scenarios_file.read_text(encoding="utf-8"))
        ),
    )
