"""Geographic result contracts; no address reasoning or external calls."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from wasel_core.domain.enums import GeoResolutionReason, GeoResolutionStatus
from wasel_core.domain.models import CanonicalOrderDraft, NonEmptyText

# Validate syntax only. Deployment policy determines supported countries.
CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
_country_code_adapter = TypeAdapter(CountryCode | None)
_technical_reasons = frozenset(
    {GeoResolutionReason.PROVIDER_UNAVAILABLE, GeoResolutionReason.LOOKUP_ERROR}
)


class GeoResolution(BaseModel):
    """One immutable evaluation beside an order draft.

    No result means not evaluated. A resolved result needs locality, branch,
    and route; unresolved and failed results retain supported partial data.
    Locality is a named area, not a coordinate or exact delivery point.

    Callers supply the actual evaluation time and validate company mappings.
    Constructing this object does not verify the supplied conclusions or
    authorize submission. Neither uncertainty nor technical failure blocks
    the order contract. Future workflows deliver review flags to operations.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)

    draft_id: UUID
    input_fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    status: GeoResolutionStatus
    evaluated_at: AwareDatetime
    locality: NonEmptyText | None = None
    country_code: CountryCode | None = None
    branch_id: NonEmptyText | None = None
    route_id: NonEmptyText | None = None
    zone_id: NonEmptyText | None = None
    reasons: tuple[GeoResolutionReason, ...] = ()
    evidence_references: tuple[NonEmptyText, ...] = ()
    mapping_version: NonEmptyText | None = None

    @field_validator("locality", "branch_id", "route_id", "zone_id", "mapping_version")
    @classmethod
    def reject_blank_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("text must not be blank")
        return value

    @field_validator("evidence_references")
    @classmethod
    def reject_blank_references(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not reference.strip() for reference in value):
            raise ValueError("evidence references must not be blank")
        return value

    @field_validator("evaluated_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == GeoResolutionStatus.RESOLVED:
            if self.locality is None or self.branch_id is None or self.route_id is None:
                raise ValueError("resolved requires locality, branch_id, and route_id")
            if self.reasons:
                raise ValueError("resolved cannot contain unresolved or failure reasons")
        else:
            if not self.reasons:
                raise ValueError("unresolved and failed require at least one reason")
            if self.status == GeoResolutionStatus.FAILED and not any(
                reason in _technical_reasons for reason in self.reasons
            ):
                raise ValueError("failed requires a technical failure reason")
            if self.status == GeoResolutionStatus.UNRESOLVED and all(
                reason in _technical_reasons for reason in self.reasons
            ):
                raise ValueError("technical failure alone must use failed status")
        return self

    @property
    def needs_operations_review(self) -> bool:
        """Derived flag, never a separately stored decision or submission block."""
        return self.status != GeoResolutionStatus.RESOLVED

    @staticmethod
    def fingerprint_for(order: CanonicalOrderDraft, *, country_code: str | None) -> str:
        """Hash exact address inputs, country context and supplied parcel service.

        Includes both address texts and the map URL as represented by the
        order contract. Does not normalize spelling, whitespace, or script.
        Country context has no core default. No coordinates are extracted.
        Omitted service preserves legacy fingerprints; explicit unknown is bound.
        The versioned encoding is stable across JSON round trips.
        """
        country_code = _country_code_adapter.validate_python(country_code)
        payload = json.dumps(
            {
                "version": 1,
                "original_address": order.original_address,
                "clarified_address": order.clarified_address,
                "map_link": str(order.map_link) if order.map_link is not None else None,
                "country_code": country_code,
                **({"parcel_service": order.parcel_service.value} if order.parcel_service else {}),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def matches_order(self, order: CanonicalOrderDraft, *, country_code: str | None) -> bool:
        """Check draft identity and inputs, not mapping freshness or correctness.

        Pass the current delivery-country context, not an inferred country
        copied from this result. Future callers separately compare mapping
        versions and invalidate any other changed routing-policy inputs.
        """
        return self.draft_id == order.draft_id and self.input_fingerprint == self.fingerprint_for(
            order, country_code=country_code
        )
