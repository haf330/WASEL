"""Complete-order checking snapshots; no collection, authority or creation."""

from typing import Literal, Self

from pydantic import model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.geo import CountryCode, GeoResolution
from wasel_core.domain.geographic_resolution import CompanyGeoSnapshot, GeoResolutionRequest
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.records import Record
from wasel_core.domain.validation import CompanyOrderValidationRequest, CompanyOrderValidationResult


class OrderCheckRequest(Record):
    """Established inputs from a trusted caller; None means genuinely absent data.

    Trust, default selection and company-snapshot applicability/loading belong
    upstream. The inherited fingerprint binds every stored input, including
    exact decimal strings, metadata, account context and company definitions.
    """

    order: CanonicalOrderDraft
    account_context: AccountContext
    country_context: CountryCode | None
    company_geography: CompanyGeoSnapshot | None = None

    @model_validator(mode="after")
    def check_context(self) -> Self:
        self.company_request(None)
        return self

    @property
    def company_checks_owner(self) -> Literal["wasel", "company"]:
        return "wasel" if self.order.source_channel == SourceChannel.WHATSAPP else "company"

    def geographic_request(self) -> GeoResolutionRequest:
        return GeoResolutionRequest(
            order=self.order,
            country_context=self.country_context,
            company_geography=self.company_geography,
        )

    def company_request(self, geography: GeoResolution | None) -> CompanyOrderValidationRequest:
        return CompanyOrderValidationRequest(
            order=self.order,
            account_context=self.account_context,
            country_context=self.country_context,
            geo_resolution=geography,
        )


class OrderCheckResult(Record):
    """Findings beside exact inputs, never permission or proof of company checking.

    Company-owned checking has no WASEL company report. All flags are derived;
    no overall 'passed' status conflates geographic review and validation.
    Use matches_request before consuming this snapshot after any input change.
    """

    request: OrderCheckRequest
    geo_resolution: GeoResolution
    company_validation: CompanyOrderValidationResult | None = None

    @model_validator(mode="after")
    def check_findings(self) -> Self:
        if not self.matches_request(self.request):
            raise ValueError("checking findings must match exact inputs and channel ownership")
        return self

    def matches_request(self, request: OrderCheckRequest) -> bool:
        if self.request.fingerprint() != request.fingerprint():
            return False
        if not request.geographic_request().accepts_result(self.geo_resolution):
            return False
        if request.company_checks_owner == "company":
            return self.company_validation is None
        return self.company_validation is not None and self.company_validation.matches_request(
            request.company_request(self.geo_resolution)
        )

    def matches_current_inputs(self, request: OrderCheckRequest) -> bool:
        """matches_request, also accepting the caller's snapshot extended by areas a
        search-based resolver appended while checking. Nothing else may differ."""
        supplied, checked = request.company_geography, self.request.company_geography
        if (
            supplied is not None
            and checked is not None
            and checked.model_copy(update={"areas": checked.areas[: len(supplied.areas)]})
            == supplied
        ):
            request = request.model_copy(update={"company_geography": checked})
        return self.matches_request(request)

    @property
    def blocks_submission(self) -> bool:
        """WASEL checking gate only; company-owned checks are not attested here."""
        return self.company_validation is not None and self.company_validation.blocks_submission

    @property
    def needs_operations_review(self) -> bool:
        return self.geo_resolution.needs_operations_review
