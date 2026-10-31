"""One complete order, with channel-specific company-check ownership."""

from pydantic import ValidationError

from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.order_checking import OrderCheckRequest, OrderCheckResult
from wasel_core.domain.records import utc_now
from wasel_core.domain.validation import CompanyOrderValidationResult
from wasel_core.ports.geographic_resolution import GeographicResolutionPort
from wasel_core.ports.validation import CompanyOrderValidationPort


class OrderChecker:
    """No retries, edits, I/O configuration, persistence or confirmation.

    Adapters report expected dependency failures through their existing records.
    Cancellation and exceptions from executing ports propagate. Only unusable
    returned records are translated into safe, current-input-bound failures.
    """

    def __init__(
        self,
        geography: GeographicResolutionPort,
        company_validation: CompanyOrderValidationPort | None = None,
        *,
        defer_geography: bool = False,
    ):
        self.defer_geography = defer_geography
        self.geography = geography
        self.company_validation = company_validation

    async def check_order(self, request: OrderCheckRequest) -> OrderCheckResult:
        # Revalidate even caller snapshots constructed with model_copy/update.
        request = OrderCheckRequest.model_validate_json(request.model_dump_json(warnings=False))
        if request.company_checks_owner == "wasel" and self.company_validation is None:
            raise ValueError("WhatsApp checking requires a company-validation adapter")

        geographic_request = request.geographic_request()
        if self.defer_geography:
            raw_geography = GeoResolution(
                draft_id=request.order.draft_id,
                input_fingerprint=GeoResolution.fingerprint_for(
                    request.order, country_code=request.country_context
                ),
                evaluated_at=utc_now(),
                status="unresolved",
                reasons=("missing_mapping",),
                mapping_version=request.company_geography.mapping_version
                if request.company_geography
                else None,
            )
        elif hasattr(self.geography, "resolve_with_context"):
            # Search-based resolvers return the snapshot holding the area they chose;
            # result and company checks then validate against that exact snapshot.
            raw_geography, snapshot = await self.geography.resolve_with_context(geographic_request)
            request = OrderCheckRequest.model_validate_json(
                request.model_copy(update={"company_geography": snapshot}).model_dump_json(
                    warnings=False
                )
            )
            geographic_request = request.geographic_request()
        else:
            raw_geography = await self.geography.resolve_geography(geographic_request)
        try:
            geography = GeoResolution.model_validate(
                raw_geography.model_dump(warnings=False)
                if isinstance(raw_geography, GeoResolution)
                else raw_geography
            )
            if not geographic_request.accepts_result(geography):
                raise ValueError("geography does not match supplied inputs")
        except (ValidationError, ValueError):
            # Do not relabel wrong-request findings as belonging to this order.
            geography = GeoResolution(
                draft_id=request.order.draft_id,
                input_fingerprint=GeoResolution.fingerprint_for(
                    request.order, country_code=request.country_context
                ),
                evaluated_at=utc_now(),
                status="failed",
                reasons=("lookup_error",),
                mapping_version=(
                    request.company_geography.mapping_version if request.company_geography else None
                ),
            )

        company_report = None
        if request.company_checks_owner == "wasel":
            company_request = request.company_request(geography)
            raw_company = await self.company_validation.validate_order(company_request)
            try:
                company_report = CompanyOrderValidationResult.model_validate(
                    raw_company.model_dump(warnings=False)
                    if isinstance(raw_company, CompanyOrderValidationResult)
                    else raw_company
                )
                if not company_report.matches_request(company_request):
                    raise ValueError("company report does not match supplied inputs")
            except (ValidationError, ValueError):
                company_report = CompanyOrderValidationResult(
                    draft_id=request.order.draft_id,
                    input_fingerprint=company_request.fingerprint(),
                    evaluated_at=utc_now(),
                    status="invalid_company_data",
                    reason="Company validation returned an unusable or mismatched report",
                )

        return OrderCheckResult(
            request=request, geo_resolution=geography, company_validation=company_report
        )
