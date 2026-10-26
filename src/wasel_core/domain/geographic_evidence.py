"""Geographic evidence records, separate from destination/routing conclusions."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

from wasel_core.domain.enums import GeoEvidenceStatus
from wasel_core.domain.geo import CountryCode


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


_Text = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]
_Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class GeoEvidenceRequest(_Record):
    """Search necessary address/landmark text OR inspect one supplied map link.

    When both sources exist the resolver considers both through separate requests.
    Country context restricts lookup; None means genuinely unknown after caller
    defaults. The positive limit caps intermediate findings, not final destinations.
    No order, customer identity, financial details or credentials belong here.
    Text/link are preserved as stored; HttpUrl validates syntax, not safe fetching.
    """

    query: _Text | None = None
    map_link: HttpUrl | None = None
    country_context: CountryCode | None
    result_limit: Annotated[int, Field(strict=True, gt=0)]

    @model_validator(mode="after")
    def require_one_input(self) -> Self:
        if (self.query is None) == (self.map_link is None):
            raise ValueError("supply exactly one of query or map_link")
        return self

    def fingerprint(self) -> str:
        """Bind exact stored inputs, including country and limit; not source truth."""
        payload = {"version": 1, "request": self.model_dump(mode="json")}
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class GeoEvidenceFinding(_Record):
    """One source-referenced observation/match, not an accepted destination.

    Reference identifies retrievable supporting evidence in the adapter's source
    namespace. Label/address/locality are translated observations, not company
    areas. Coordinates are optional internal evidence and never order fields.
    Country must be supported by evidence, not inferred from the requested scope.
    Do not include raw provider payloads, secrets or unrelated personal information.
    """

    reference: _Text
    label: _Text
    address_text: _Text | None = None
    locality: _Text | None = None
    country_code: CountryCode | None = None
    map_link: HttpUrl | None = None
    latitude: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)] | None = None
    longitude: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def require_coordinate_pair(self) -> Self:
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be supplied together")
        return self


class GeoEvidenceResult(_Record):
    """One logical provider lookup report, with reliable partial findings retained.

    Completed may be empty; it never means exhaustive geographic/company coverage.
    Incomplete requires retained findings and a safe explanation of missing work.
    Other failures require a reason and no findings. References/time/fingerprint
    check consistency, not source authority, geographic truth, safety or freshness.
    A structurally valid record must also pass matches_request before consumption.
    """

    provider: _Text
    input_fingerprint: _Fingerprint
    retrieved_at: AwareDatetime
    status: GeoEvidenceStatus
    findings: tuple[GeoEvidenceFinding, ...] = ()
    reason: _Text | None = None

    @field_validator("retrieved_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == GeoEvidenceStatus.COMPLETED:
            if self.reason is not None:
                raise ValueError("completed cannot contain a failure reason")
        elif self.reason is None:
            raise ValueError("non-completed outcome requires a safe reason")
        if self.status == GeoEvidenceStatus.INCOMPLETE:
            if not self.findings:
                raise ValueError("incomplete requires reliable partial findings")
        elif self.status != GeoEvidenceStatus.COMPLETED and self.findings:
            raise ValueError("partial findings must use incomplete status")
        references = [finding.reference for finding in self.findings]
        if len(references) != len(set(references)):
            raise ValueError("finding references must be distinct within a report")
        return self

    def matches_request(self, request: GeoEvidenceRequest) -> bool:
        """Check full input binding, finding limit and explicit country restriction.

        A known-country request cannot accept foreign or country-unknown findings.
        A provider unable to establish scope must report unsupported/invalid data,
        never silently broaden or label findings from the requested country alone.
        These checks cannot establish actual country membership or source support.
        """
        return (
            self.input_fingerprint == request.fingerprint()
            and len(self.findings) <= request.result_limit
            and (
                request.country_context is None
                or all(f.country_code == request.country_context for f in self.findings)
            )
        )
