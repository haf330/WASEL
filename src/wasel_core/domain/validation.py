"""Company order-checking records; no company rules or external calls."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.enums import CompanyValidationSeverity, CompanyValidationStatus
from wasel_core.domain.geo import CountryCode, GeoResolution
from wasel_core.domain.models import CanonicalOrderDraft


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


_Text = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]
_Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class CompanyOrderValidationRequest(_Record):
    """Complete inputs from a trusted workflow, without credentials.

    Reuse operation-start account context. Explicit country context may be
    unknown; do not substitute a default here. Geography is optional, including
    unresolved/failed results, but supplied results must match the order.
    Consistency checks do not establish identity or current company access.
    """

    order: CanonicalOrderDraft
    account_context: AccountContext
    country_context: CountryCode | None
    geo_resolution: GeoResolution | None = None

    @model_validator(mode="after")
    def check_inputs(self) -> Self:
        context = self.account_context
        if self.order.merchant_id != context.merchant_id:
            raise ValueError("order merchant must match account context")
        if self.order.created_by != context.actor_id:
            raise ValueError("order actor must match account context")
        if self.order.entry_mode != context.entry_mode:
            raise ValueError("order entry mode must match account context")
        if self.geo_resolution is not None and not self.geo_resolution.matches_order(
            self.order, country_code=self.country_context
        ):
            raise ValueError("geography must match order and country context")
        return self

    def fingerprint(self) -> str:
        """Bind all exact stored inputs, including account and geographic snapshots.

        Conservative matching: even timestamp-only changes require a new result.
        This is content matching, not proof of authorization or rule freshness.
        """
        payload = {"version": 1, "request": self.model_dump(mode="json")}
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class CompanyValidationIssue(_Record):
    """Adapter-mapped problem with a safe explanation, never replacement values.

    Fields use canonical order names, country_context, or geo_resolution.<name>.
    Empty fields means an order-wide problem or no reliable field mapping.
    Codes are adapter-defined text, not a hardcoded company rule catalogue.
    """

    code: _Text
    message: _Text
    severity: CompanyValidationSeverity
    fields: tuple[_Text, ...] = ()

    @field_validator("fields")
    @classmethod
    def require_known_fields(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        allowed = (
            set(CanonicalOrderDraft.model_fields)
            | {"country_context"}
            | {f"geo_resolution.{name}" for name in GeoResolution.model_fields}
        )
        if any(name not in allowed for name in value):
            raise ValueError("affected fields must use canonical order or geographic field names")
        return value


class UnavailableCompanyCheck(_Record):
    """A check that could not run; its requirement comes from verified company rules."""

    code: _Text
    message: _Text
    required: StrictBool


class CompanyOrderValidationResult(_Record):
    """Immutable report beside the order, not company acceptance or a case update.

    Completed describes execution, not validity: errors still block. Incomplete
    requires named unavailable checks, preserving findings from completed checks.
    Whole-operation failures need a safe reason. Known partial findings may be
    retained on technical failure, but denied access must not disclose findings.
    Text validation cannot prove safe content or the truth/completeness of checks.
    """

    draft_id: UUID
    input_fingerprint: _Fingerprint
    evaluated_at: AwareDatetime
    status: CompanyValidationStatus
    issues: tuple[CompanyValidationIssue, ...] = ()
    unavailable_checks: tuple[UnavailableCompanyCheck, ...] = ()
    reason: _Text | None = None

    @field_validator("evaluated_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == CompanyValidationStatus.COMPLETED:
            if self.unavailable_checks or self.reason is not None:
                raise ValueError("completed cannot contain unavailable checks or a failure reason")
        elif self.status == CompanyValidationStatus.INCOMPLETE:
            if not self.unavailable_checks or self.reason is not None:
                raise ValueError("incomplete requires unavailable checks and no failure reason")
        else:
            if self.reason is None or self.unavailable_checks:
                raise ValueError("failure requires a reason; use incomplete for unavailable checks")
            if self.status == CompanyValidationStatus.ACCESS_DENIED and self.issues:
                raise ValueError("access denied cannot disclose order findings")
        return self

    @property
    def blocks_submission(self) -> bool:
        """Company-check gate only; does not authorize confirmation or creation."""
        return (
            self.status
            not in (CompanyValidationStatus.COMPLETED, CompanyValidationStatus.INCOMPLETE)
            or any(issue.severity == CompanyValidationSeverity.ERROR for issue in self.issues)
            or any(check.required for check in self.unavailable_checks)
        )

    def matches_request(self, request: CompanyOrderValidationRequest) -> bool:
        return (
            self.draft_id == request.order.draft_id
            and self.input_fingerprint == request.fingerprint()
        )
