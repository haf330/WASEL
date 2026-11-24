"""Explicit local intake/reference/provider composition; imports start no network calls."""

import json
import sqlite3
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

import httpx
from pydantic import Field, StrictBool

from wasel_core.domain.records import Record, Text
from wasel_core.geography.address_assessor import AddressAssessmentTurn, AddressAssessor
from wasel_core.geography.company_search import CompanySearch
from wasel_core.geography.execution import configuration_fingerprint
from wasel_core.geography.tool_loop import LoopAction, ToolLoopResolver
from wasel_runtime.geography.grounding import GroundedGoogleEvidenceProvider
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import RouteChain
from wasel_runtime.geography.places import GooglePlaceSearch
from wasel_runtime.geography.settings import credentials, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.routing_reference import RoutingPolicy, RoutingReference


class IntakeGeographySettings(Record):
    routing_data: Path
    geography_settings: Path
    geographic_candidate: Annotated[int, Field(strict=True, ge=0, le=2)] = 1
    company_reference_processing_approved: StrictBool
    approval_source: Text
    customer_data: Literal["invented_only"] = "invented_only"
    policy: RoutingPolicy

    @classmethod
    def load(cls, path: Path):
        values = tomllib.loads(path.read_text(encoding="utf-8"))
        for key in ("routing_data", "geography_settings"):
            if key in values:
                values[key] = path.resolve().parent / values[key]
        settings = cls.model_validate(values)
        if not settings.company_reference_processing_approved:
            raise ValueError("Company-reference external processing is not approved")
        return settings


class IntakeGeography:
    def __init__(
        self,
        settings: IntakeGeographySettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        google_places_enabled: bool = True,
    ):
        settings = IntakeGeographySettings.model_validate_json(settings.model_dump_json())
        if not settings.company_reference_processing_approved:
            raise ValueError("Company-reference external processing is not approved")
        self.settings = settings
        self.transport = transport
        self.google_places_enabled = google_places_enabled
        self.reference = RoutingReference.load(settings.routing_data, settings.policy)
        self.company_search = CompanySearch(self.reference.search_areas())
        self.geography_settings = load_geo_settings(settings.geography_settings)
        self.geography_settings.require_live_ready()
        if settings.geographic_candidate >= len(self.geography_settings.candidates):
            raise ValueError("Selected geographic model is unavailable in settings")
        self.endpoint = self.geography_settings.candidates[settings.geographic_candidate]
        # Owner, 2026-11-24: the selected model first, then the later candidates as fallbacks.
        self.routes = self.geography_settings.candidates[settings.geographic_candidate :]
        self.ledger = UsageLedger(
            self.geography_settings.usage_ledger, self.geography_settings.total_usage_usd
        )

    def view(self):
        return {
            "mode": "live_geography_simulated_company",
            "reference_version": self.reference.version,
            "reference_areas": len(self.reference.groups),
            "candidate_limit": self.settings.policy.candidate_limit,
            "service_selection": "explicit_parcel_service",
            "legacy_weight_threshold_used": False,
            "sole_route_all_categories": True,
            "geographic_resolver": "tool_loop",
            "geographic_model": self.endpoint.model,
            "geographic_provider": self.endpoint.provider,
            "reserved_usd": str(self.ledger.reserved_usd),
            "ceiling_usd": str(self.geography_settings.total_usage_usd or "none"),
            "coverage_complete": False,
        }

    async def resolve(
        self,
        request,
        *,
        before_model: Callable[[], None] | None = None,
        diagnostics: Callable[[dict], None] | None = None,
        attribution: Callable[[dict], None] | None = None,
    ):
        """Result only. It may cite an area found beyond the request's candidate
        snapshot; callers that validate it need resolve_with_context."""
        if request.company_geography != self.reference.snapshot_for(request.order):
            raise ValueError("Routing context does not match the configured reference and order")
        return await self._run(
            request, before_model=before_model, diagnostics=diagnostics, attribution=attribution
        )

    async def resolve_with_context(self, request, **callbacks):
        if request.company_geography != self.reference.snapshot_for(request.order):
            raise ValueError("Routing context does not match the configured reference and order")
        return await self._run(request, _with_context=True, **callbacks)

    async def _run(
        self,
        request,
        *,
        before_model=None,
        diagnostics=None,
        attribution=None,
        _address_only=False,
        _with_context=False,
        trace=None,
    ):
        openrouter_key, google_key = credentials()

        def before_http(method, url):
            # Count every actual model HTTP start, including transport retries,
            # under the parent conversation's limit before reserving dispatch cost.
            if before_model is not None and url == "https://openrouter.ai/api/v1/chat/completions":
                before_model()

        def report(value):
            try:
                reserved = str(self.ledger.reserved_usd)
            except (OSError, sqlite3.Error):
                raise OSError("usage_diagnostic_unavailable") from None
            value = value | {
                "requested_model": self.endpoint.model,
                "requested_provider": self.endpoint.provider,
                "config_fingerprint": configuration_fingerprint(
                    self.geography_settings.model_dump(mode="json")
                ),
                "reference_version": None if _address_only else self.reference.version,
                "reserved_campaign_usd": reserved,
            }
            path = self.geography_settings.diagnostics_file
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(value, ensure_ascii=False) + "\n")
            if diagnostics is not None:
                diagnostics(value)

        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            http = JsonHTTP(client, before_request=before_http)
            if _address_only:
                return await AddressAssessor(
                    RouteChain(
                        http,
                        openrouter_key,
                        self.routes,
                        schema=AddressAssessmentTurn.model_json_schema(),
                    ),
                    GroundedGoogleEvidenceProvider(
                        http,
                        google_key,
                        locating_information=True,
                        request_upper_usd=self.geography_settings.google_request_upper_usd,
                        limits=self.geography_settings.limits,
                    ),
                    limits=self.geography_settings.limits,
                    allowance=self.ledger,
                    diagnostics=report,
                    attribution=attribution,
                ).assess_address(request)
            resolver = ToolLoopResolver(
                RouteChain(
                    http, openrouter_key, self.routes, schema=LoopAction.model_json_schema()
                ),
                GooglePlaceSearch(
                    http,
                    google_key,
                    request_upper_usd=self.geography_settings.google_request_upper_usd,
                )
                if self.google_places_enabled
                else None,
                self.company_search,
                self.reference.area_definition,
                limits=self.geography_settings.limits,
                allowance=self.ledger,
                diagnostics=report,
                attribution=attribution,
                trace=trace,
            )
            if _with_context:
                return await resolver.resolve_with_context(request)
            return await resolver.resolve_geography(request)

    async def assess_address(self, request, **callbacks):
        from wasel_core.domain.address_assessment import AddressAssessmentRequest

        request = AddressAssessmentRequest.model_validate_json(request.model_dump_json())
        return await self._run(request, _address_only=True, **callbacks)
