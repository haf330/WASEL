"""Account-context records; constructing them performs no identity or access check."""

from datetime import UTC, datetime
from typing import Annotated, Self

import phonenumbers
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from wasel_core.domain.enums import (
    AccountContextStatus,
    Currency,
    DefaultSource,
    EntryMode,
    SourceChannel,
)
from wasel_core.domain.geo import CountryCode


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


_Text = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class AccountContextRequest(_Record):
    """Reference from a trusted channel integration, never credentials/model output.

    actor_reference identifies a sender or company-authenticated account in the
    source channel's namespace. Its mapping belongs to the company integration.
    Website/warehouse callers supply their company-selected merchant; WhatsApp
    may omit it until selection. Supplying an ID does not establish permission.
    """

    actor_reference: _Text
    source_channel: SourceChannel
    merchant_id: _Text | None = None

    @model_validator(mode="after")
    def require_website_selection(self) -> Self:
        if self.source_channel != SourceChannel.WHATSAPP and self.merchant_id is None:
            raise ValueError("website/warehouse context requires the company-selected merchant")
        return self


class AccountOrderDefaults(_Record):
    """Resolved settings with provenance; None means genuinely absent/unknown.

    The adapter prefers merchant settings, then deployment configuration, and
    records the source of each supplied value. Invalid settings or failed
    retrieval must produce a failure, never an empty successful defaults record.
    No currency or country fallback is hardcoded here. Explicit order input
    takes precedence over defaults in the later intake workflow.
    """

    currency: Currency | None = None
    currency_source: DefaultSource | None = None
    phone_region: CountryCode | None = None
    phone_region_source: DefaultSource | None = None
    delivery_country: CountryCode | None = None
    delivery_country_source: DefaultSource | None = None

    @field_validator("phone_region")
    @classmethod
    def require_supported_phone_region(cls, value: str | None) -> str | None:
        if value is not None and value not in phonenumbers.SUPPORTED_REGIONS:
            raise ValueError("phone_region must be supported by phone numbering metadata")
        return value

    @model_validator(mode="after")
    def require_default_sources(self) -> Self:
        for name in ("currency", "phone_region", "delivery_country"):
            if (getattr(self, name) is None) != (getattr(self, f"{name}_source") is None):
                raise ValueError(f"{name} and {name}_source must be supplied together")
        return self


class MerchantChoice(_Record):
    """An authorized choice supplied by the company; final menu layout is future work."""

    merchant_id: _Text
    display_name: _Text


class AccountContext(_Record):
    """Immutable operation-start snapshot supplied by a trusted integration.

    Staff keep their own actor identity and use the selected merchant's defaults.
    checked_at is the actual time context was established, not a validity expiry
    or proof of access. The company action must still enforce current authority.
    delivery_country checks syntax only; company coverage remains company-owned.
    """

    actor_id: _Text
    merchant_id: _Text
    merchant_name: _Text
    entry_mode: EntryMode
    defaults: AccountOrderDefaults
    checked_at: AwareDatetime

    @field_validator("checked_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class AccountContextResult(_Record):
    """Ready context, merchant choices, or a failure with a safe explanation.

    Failure reasons must be safe for workflow use: no raw company responses or
    credentials. Validation checks shape, not whether text is secret-free or
    company facts are true. Unrecognized WhatsApp senders receive no agent reply;
    this record does not itself send messages or implement that workflow.
    """

    status: AccountContextStatus
    context: AccountContext | None = None
    merchants: tuple[MerchantChoice, ...] = ()
    reason: _Text | None = None

    @model_validator(mode="after")
    def check_result(self) -> Self:
        if self.status == AccountContextStatus.READY:
            if self.context is None or self.merchants or self.reason is not None:
                raise ValueError("ready requires context only")
        elif self.status == AccountContextStatus.MERCHANT_SELECTION_REQUIRED:
            if self.context is not None or self.reason is not None or len(self.merchants) < 2:
                raise ValueError("merchant selection requires at least two choices only")
            identifiers = [merchant.merchant_id for merchant in self.merchants]
            if len(set(identifiers)) != len(identifiers):
                raise ValueError("merchant choices must have unique identifiers")
        elif self.context is not None or self.merchants or self.reason is None:
            raise ValueError("failure requires a reason and no context or merchant choices")
        return self
