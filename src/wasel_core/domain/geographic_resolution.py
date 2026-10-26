"""Geographic operation inputs and deterministic checks; no reasoning executes."""

from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, model_validator

from wasel_core.domain.enums import GeoResolutionReason, GeoResolutionStatus
from wasel_core.domain.geo import CountryCode, GeoResolution
from wasel_core.domain.models import CanonicalOrderDraft


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


_Text = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]
_routing_fields = ("branch_id", "route_id", "zone_id")


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class CompanyGeoAssignment(_Record):
    """One supplied permitted combination, including genuinely partial data.

    Missing identifiers remain unknown, not wildcards. This record does not
    establish company authority, coverage, or that an assignment is current.
    """

    branch_id: _Text | None = None
    route_id: _Text | None = None
    zone_id: _Text | None = None

    @model_validator(mode="after")
    def require_assignment_information(self) -> Self:
        if all(getattr(self, field) is None for field in _routing_fields):
            raise ValueError("an assignment requires at least one supplied identifier")
        return self

    def supports(self, result: GeoResolution) -> bool:
        """Check supplied result identifiers against this single combination.

        The result may omit supported fields; it cannot fill unknown assignment
        fields or combine identifiers from different permitted combinations.
        This does not establish that the destination belongs to the area.
        """
        return all(
            getattr(result, field) is None or getattr(result, field) == getattr(self, field)
            for field in _routing_fields
        )


class CompanyGeoArea(_Record):
    """A source-referenced company area, not a standardized locality catalogue.

    reference points to the supplied definition; it is not an invented company
    area ID. Names may repeat. Descriptions/aliases inform joint reasoning and
    need not equal the resolved locality. No mapping is inferred from names.
    Empty assignments means this definition supplies no routing assignment.
    """

    reference: _Text
    name: _Text
    description: _Text | None = None
    aliases: tuple[_Text, ...] = ()
    assignments: tuple[CompanyGeoAssignment, ...] = ()


class CompanyGeoSnapshot(_Record):
    """Immutable company information selected by the trusted integration.

    scope_description explains the applicable scope, not a machine-enforced
    policy. The integration must establish applicability to this order, including
    any merchant/origin/service/date dependencies. coverage_complete describes
    that scope only, never worldwide coverage or proof of company truth.
    References and optional version identify supplied sources, not freshness.
    An available snapshot may have no areas or assignments. Failed retrieval
    must not be disguised as an empty or absent successful snapshot.
    """

    source_references: Annotated[tuple[_Text, ...], Field(min_length=1)]
    scope_description: _Text
    coverage_complete: StrictBool
    mapping_version: _Text | None = None
    areas: tuple[CompanyGeoArea, ...] = ()

    @model_validator(mode="after")
    def require_distinct_area_references(self) -> Self:
        references = [area.reference for area in self.areas]
        if len(set(references)) != len(references):
            raise ValueError("company area references must be unique within the snapshot")
        return self


class GeoResolutionRequest(_Record):
    """One complete order and explicit country context, with optional mappings.

    Trusted callers resolve merchant/company country defaults before calling;
    None means context remains unknown. No confirmation or company-validation
    report is required. company_geography=None means genuinely absent mappings,
    not retrieval failure. Report loading failures before invoking the operation;
    malformed inputs fail validation without invalidating the merchant's order.
    """

    order: CanonicalOrderDraft
    country_context: CountryCode | None
    company_geography: CompanyGeoSnapshot | None = None

    def accepts_result(self, result: GeoResolution) -> bool:
        """Check address binding and supplied company constraints, not truth.

        Call before applying a result. Company assignments must occur together
        in a referenced area entry. A declared complete snapshot plus a source
        reference is necessary for outside_coverage, not sufficient evidence of
        exclusion. Locality interpretation and evidence sufficiency are reasoning
        responsibilities. External evidence references are not authenticated here.

        Existing fingerprints do not bind the snapshot. Even a passing result
        cannot prove which definitions produced it or their freshness. Reevaluate
        after changed mapping/applicability/evidence inputs; this is no cache key.
        """
        if not result.matches_order(self.order, country_code=self.country_context):
            return False
        snapshot = self.company_geography
        if result.mapping_version != (snapshot.mapping_version if snapshot else None):
            return False
        if (
            result.status == GeoResolutionStatus.RESOLVED
            and self.country_context is not None
            and result.country_code not in (None, self.country_context)
        ):
            return False
        if GeoResolutionReason.OUTSIDE_COVERAGE in result.reasons and (
            snapshot is None
            or not snapshot.coverage_complete
            or not set(snapshot.source_references).intersection(result.evidence_references)
        ):
            return False
        if any(getattr(result, field) is not None for field in _routing_fields):
            if snapshot is None or not any(
                area.reference in result.evidence_references
                and any(assignment.supports(result) for assignment in area.assignments)
                for area in snapshot.areas
            ):
                return False
        return result.status != GeoResolutionStatus.RESOLVED or bool(result.evidence_references)
