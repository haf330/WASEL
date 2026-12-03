"""Explicit live-provider settings; credentials are resolved separately, never serialized."""

import os
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, StrictBool, model_validator

from wasel_core.domain.records import Record, Text
from wasel_core.geography.execution import GeographicLimits

Money = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class ModelEndpoint(Record):
    model: Text
    provider: Text
    # Optional verified response display label when it differs from the routing slug.
    response_provider: Text | None = None
    input_usd_per_million: Money
    output_usd_per_million: Money
    max_output_tokens: Annotated[int, Field(strict=True, gt=0, le=16384)] = 2048
    max_input_bytes: Annotated[int, Field(strict=True, gt=0, le=200000)] = 60000
    token_parameter: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    # Owner direction 2026-11-17: privacy does not restrict route choice. A route may be
    # used without OpenRouter's zero-data-retention and data-collection limits when false.
    zero_data_retention: StrictBool = True


class GeoSettings(Record):
    limits: GeographicLimits = GeographicLimits()
    candidates: Annotated[tuple[ModelEndpoint, ...], Field(min_length=1, max_length=3)]
    usage_ledger: Path
    diagnostics_file: Path
    # Optional spending limit; None records reservations without refusing calls.
    total_usage_usd: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)] | None = None
    # Conservative per-request upper bounds, not assertions about actual SKU invoices.
    google_request_upper_usd: Money
    pricing_checked_at: AwareDatetime | None = None
    provider_terms_checked: StrictBool = False
    dataset: str = "synthetic"

    @model_validator(mode="after")
    def validate_settings(self) -> Self:
        if self.dataset != "synthetic":
            raise ValueError("real customer data remains unavailable pending T001/retention")
        if len({(c.model, c.provider) for c in self.candidates}) != len(self.candidates):
            raise ValueError("candidate model/provider pairs must be distinct")
        if self.usage_ledger.resolve() == self.diagnostics_file.resolve():
            raise ValueError("usage ledger and diagnostics must be separate")
        return self

    def require_live_ready(self, *, needs_google: bool = True) -> None:
        """`needs_google=False` for model-only callers (the judges), which never call Google."""
        if self.pricing_checked_at is None:
            raise ValueError("pricing_not_verified")
        if not self.provider_terms_checked:
            raise ValueError("provider_settings_and_content_handling_not_verified")
        if needs_google:
            credentials()


def load_geo_settings(path: Path) -> GeoSettings:
    values = tomllib.loads(path.read_text(encoding="utf-8"))
    for field in ("usage_ledger", "diagnostics_file"):
        if field in values:
            values[field] = path.resolve().parent / values[field]
    return GeoSettings.model_validate(values)


def load_credentials_file(path: Path) -> None:
    """Read only two recognized keys from a local ignored file; never execute shell."""
    allowed = {"OPENROUTER_API_KEY", "GOOGLE_MAPS_API_KEY"}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if separator and name.strip() in allowed:
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def credentials() -> tuple[str, str]:
    names = ("OPENROUTER_API_KEY", "GOOGLE_MAPS_API_KEY")
    if any(not os.environ.get(name) for name in names):
        raise ValueError("missing_credentials: OPENROUTER_API_KEY and GOOGLE_MAPS_API_KEY required")
    return tuple(os.environ[name] for name in names)
