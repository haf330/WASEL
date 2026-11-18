"""Validated pre-confirmation order data; construction has no external effects."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Self
from uuid import UUID, uuid4

import phonenumbers
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StrictBool,
    ValidationInfo,
    field_validator,
    model_validator,
)

from wasel_core.domain.enums import Currency, EntryMode, ParcelService, SourceChannel

NonEmptyText = Annotated[str, Field(min_length=1)]


class CanonicalOrderDraft(BaseModel):
    """A complete intake snapshot awaiting confirmation and company submission.

    Authentication supplies merchant_id, created_by, and entry_mode. This model
    records that context; it does not authenticate or authorize the caller.
    Local phones require context={"phone_region": "LB"}, for example. A known
    currency default may be supplied as context={"default_currency": "USD"}.
    Bare ASCII country-prefixed digits also require a known region; conflicting
    valid national/international interpretations require an explicit prefix.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)

    draft_id: UUID = Field(default_factory=uuid4)
    merchant_id: NonEmptyText
    created_by: NonEmptyText
    entry_mode: EntryMode
    source_channel: SourceChannel
    customer_name: NonEmptyText
    customer_phone: NonEmptyText
    alternative_phone: NonEmptyText | None = None
    original_address: NonEmptyText
    clarified_address: NonEmptyText | None = None
    map_link: HttpUrl | None = None
    order_price: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    currency: Currency | None = None
    parcel_count: Annotated[int, Field(strict=True, gt=0)] = 1
    parcel_description: NonEmptyText | None = None
    weight_kg: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)] | None = None
    # None preserves pre-classification JSON/fingerprints; it means unclassified,
    # never normal. Explicit unknown is retained as an evidenced business value.
    parcel_service: ParcelService | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    fragile: StrictBool | None = None
    preferred_delivery_date: date | None = None
    preferred_time_window: NonEmptyText | None = None
    # TM2 (owner, 2026-11-18): the merchant's own delivery instructions for staff, optional.
    # Left out of dumps when absent so earlier JSON and fingerprints stay unchanged.
    special_instructions: NonEmptyText | None = Field(
        default=None, max_length=1000, exclude_if=lambda value: value is None
    )
    source_references: tuple[NonEmptyText, ...] = ()
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("merchant_id", "created_by", "customer_name", mode="before")
    @classmethod
    def trim_identity_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("customer_name")
    @classmethod
    def reject_numeric_name(cls, value: str) -> str:
        if all(char.isdigit() or char.isspace() for char in value):
            raise ValueError("customer name cannot contain only digits")
        return value

    @field_validator(
        "original_address",
        "clarified_address",
        "parcel_description",
        "preferred_time_window",
        "special_instructions",
    )
    @classmethod
    def reject_blank_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("text must not be blank")
        return value

    @field_validator("source_references")
    @classmethod
    def reject_blank_references(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not reference.strip() for reference in value):
            raise ValueError("source references must not be blank")
        return value

    @field_validator("customer_phone", "alternative_phone")
    @classmethod
    def normalize_phone(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not re.fullmatch(r"\+?[\d\s().-]+", value):
            raise ValueError("provide one phone number using digits and phone punctuation")
        if value.startswith("00"):
            value = "+" + value[2:]
        region = (info.context or {}).get("phone_region")
        if not value.startswith("+") and region is None:
            raise ValueError("national phone numbers require a known phone_region")
        if region is not None and region not in phonenumbers.SUPPORTED_REGIONS:
            raise ValueError("phone_region must be a supported uppercase country code")
        try:
            number = phonenumbers.parse(value, region)
        except phonenumbers.NumberParseException as error:
            raise ValueError("phone number cannot be parsed") from error
        if value.isascii() and value.isdecimal():
            try:
                international = phonenumbers.parse("+" + value, None)
            except phonenumbers.NumberParseException:
                international = None
            # Only add a strict country-prefixed interpretation: no inserted,
            # removed or repaired digits, and no preference between valid numbers.
            if (
                international is not None
                and phonenumbers.is_valid_number(international)
                and phonenumbers.format_number(international, phonenumbers.PhoneNumberFormat.E164)
                == "+" + value
            ):
                if (
                    phonenumbers.is_valid_number(number)
                    and phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
                    != "+" + value
                ):
                    raise ValueError(
                        "phone number is ambiguous; use an explicit international prefix"
                    )
                number = international
        if not phonenumbers.is_valid_number(number):
            raise ValueError("phone number does not match a valid numbering pattern")
        return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)

    @field_validator("order_price", "weight_kg", mode="before")
    @classmethod
    def require_exact_amount(cls, value: object) -> object:
        if isinstance(value, (float, bool)):
            raise ValueError("use a decimal string, Decimal, or integer to preserve exact values")
        return value

    @field_validator("currency", mode="before")
    @classmethod
    def resolve_currency(cls, value: object, info: ValidationInfo) -> object:
        return value if value is not None else (info.context or {}).get("default_currency")

    @field_validator("created_at", "updated_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def check_consistency(self) -> Self:
        if self.order_price != 0 and self.currency is None:
            raise ValueError("nonzero order price requires explicit or known default currency")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        return self
