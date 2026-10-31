"""Explicit local intake/reference/provider composition; imports start no network calls."""

import asyncio
import json
import sqlite3
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

import httpx
from pydantic import Field, StrictBool

from wasel_core.domain.geographic_evidence import GeoEvidenceRequest, GeoEvidenceResult
from wasel_core.domain.records import Record, Text, utc_now
from wasel_core.geography.address_assessor import AddressAssessmentTurn, AddressAssessor
from wasel_core.geography.execution import DependencyFailure, EvaluationContext, active_evaluation
from wasel_core.geography.resolver import GeographicResolver, configuration_fingerprint
from wasel_runtime.geography.grounding import GroundedGoogleEvidenceProvider
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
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
    ):
        settings = IntakeGeographySettings.model_validate_json(settings.model_dump_json())
        if not settings.company_reference_processing_approved:
            raise ValueError("Company-reference external processing is not approved")
        self.settings = settings
        self.transport = transport
        self.reference = RoutingReference.load(settings.routing_data, settings.policy)
        self.geography_settings = load_geo_settings(settings.geography_settings)
        self.geography_settings.require_live_ready()
        if settings.geographic_candidate >= len(self.geography_settings.candidates):
            raise ValueError("Selected geographic model is unavailable in settings")
        self.endpoint = self.geography_settings.candidates[settings.geographic_candidate]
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
            "geographic_model": self.endpoint.model,
            "geographic_provider": self.endpoint.provider,
            "reserved_usd": str(self.ledger.reserved_usd),
            "ceiling_usd": str(self.geography_settings.total_usage_usd),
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
            engine = AddressAssessor if _address_only else GeographicResolver
            resolver = engine(
                OpenRouterModel(
                    http,
                    openrouter_key,
                    self.endpoint,
                    schema=AddressAssessmentTurn.model_json_schema() if _address_only else None,
                ),
                GroundedGoogleEvidenceProvider(
                    http,
                    google_key,
                    locating_information=_address_only or _with_context,
                    natural_text_query=_with_context,
                    request_upper_usd=self.geography_settings.google_request_upper_usd,
                    limits=self.geography_settings.limits,
                ),
                limits=self.geography_settings.limits,
                allowance=self.ledger,
                diagnostics=report,
                attribution=attribution,
                **({"trace": trace} if not _address_only else {}),
            )
            if _address_only:
                return await resolver.assess_address(request)
            if _with_context:

                def search(current, findings):
                    text = " ".join(
                        value
                        for finding in findings
                        for value in (finding.label, finding.address_text, finding.locality)
                        if value
                    )
                    found = self.reference.snapshot_for(current.order, evidence_text=text)
                    existing = {area.reference: area for area in current.company_geography.areas}
                    for area in found.areas:
                        if area.reference in existing or len(existing) < 32:
                            existing.setdefault(area.reference, area)
                    return found.model_copy(update={"areas": tuple(existing.values())})

                def search_clues(current, clues):
                    existing = {area.reference: area for area in current.company_geography.areas}
                    matches = []
                    for clue in clues:
                        search_text = ", ".join((clue.text, *clue.search_variants))
                        references = self.reference.references_for(current.order, search_text)
                        found = self.reference.snapshot_for(
                            current.order, evidence_text=search_text
                        )
                        for area in found.areas:
                            if area.reference in references and (
                                area.reference in existing or len(existing) < 32
                            ):
                                existing.setdefault(area.reference, area)
                        matches.append(tuple(ref for ref in references if ref in existing))
                    snapshot = current.company_geography.model_copy(
                        update={"areas": tuple(existing.values())}
                    )
                    return snapshot, matches

                return await resolver.resolve_with_context(
                    request, search, clue_search=search_clues
                )
            return await resolver.resolve_geography(request)

    async def assess_address(self, request, **callbacks):
        from wasel_core.domain.address_assessment import AddressAssessmentRequest

        request = AddressAssessmentRequest.model_validate_json(request.model_dump_json())
        return await self._run(request, _address_only=True, **callbacks)

    async def lookup_evidence(self, request, *, diagnostics=None, attribution=None):
        """Read-only Google evidence; conversational reasoning stays with the caller model."""
        request = GeoEvidenceRequest.model_validate_json(request.model_dump_json())
        if request.result_limit > self.geography_settings.limits.findings:
            raise ValueError("Requested findings exceed configured evidence limit")
        _, google_key = credentials()
        context = EvaluationContext(self.geography_settings.limits, self.ledger)
        token = active_evaluation.set(context)
        try:
            async with asyncio.timeout(context.remaining()):
                context.start_lookup()
                async with httpx.AsyncClient(
                    trust_env=False, follow_redirects=False, transport=self.transport
                ) as client:
                    result = await GroundedGoogleEvidenceProvider(
                        JsonHTTP(client),
                        google_key,
                        locating_information=True,
                        request_upper_usd=self.geography_settings.google_request_upper_usd,
                        limits=self.geography_settings.limits,
                    ).lookup_evidence(request)
                if not result.matches_request(request):
                    raise DependencyFailure("invalid_evidence_binding")
        except (DependencyFailure, TimeoutError) as error:
            code = error.code if isinstance(error, DependencyFailure) else "evaluation_timeout"
            context.record("failure", code=code)
            result = GeoEvidenceResult(
                provider="Google Maps",
                input_fingerprint=request.fingerprint(),
                retrieved_at=utc_now(),
                status="temporarily_unavailable",
                reason=code,
            )
        finally:
            active_evaluation.reset(token)
        record = {
            "operation": "address_lookup",
            "evaluation_reference": context.reference,
            "status": result.status.value,
            "elapsed_seconds": time.monotonic() - context.started,
            "model_attempts": 0,
            "evidence_lookups": context.evidence_lookups,
            "evidence_http_requests": context.evidence_http_requests,
            "events": context.events,
            "config_fingerprint": configuration_fingerprint(
                self.geography_settings.model_dump(mode="json")
            ),
            "reserved_campaign_usd": str(self.ledger.reserved_usd),
        }
        path = self.geography_settings.diagnostics_file
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record) + "\n")
        if diagnostics:
            diagnostics(record)
        if attribution:
            attribution({"sources": list(context.source_attributions.values())})
        return result
