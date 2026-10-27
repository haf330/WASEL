"""Google evidence translation, hard country checks and bounded multi-step lookups.

Forward text: Places Autocomplete (includedRegionCodes) followed by Place Details.
Links: documented explicit coordinate queries or Maps Tools unique-place resolution.
A coordinate lookup is tied to that exact supplied point; foreign/unknown-country
observations never become ordinary matching findings in a known-country report.
No caller URL is fetched directly, and no Maps HTML is scraped.
"""

import asyncio
import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import parse_qs, quote, urlsplit

from pydantic import ValidationError

from wasel_core.domain.geographic_evidence import (
    GeoEvidenceFinding,
    GeoEvidenceRequest,
    GeoEvidenceResult,
)
from wasel_core.geography.execution import (
    DependencyFailure,
    GeographicLimits,
    LimitReached,
    active_evaluation,
)
from wasel_runtime.geography.http import JsonHTTP

GOOGLE_HOSTS = frozenset({"www.google.com", "google.com", "maps.google.com", "maps.app.goo.gl"})
PAIR = re.compile(r"^(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)$")
PLACE_ID = re.compile(r"^[A-Za-z0-9_-]{1,500}$")


def link_target(link: str) -> tuple[tuple[float, float] | None, bool]:
    """Only documented destination query coordinates; never viewport/@ positions."""
    try:
        parts = urlsplit(link)
        port = parts.port
    except ValueError:
        raise DependencyFailure("unsupported_map_link") from None
    if (
        parts.scheme != "https"
        or parts.hostname not in GOOGLE_HOSTS
        or parts.username
        or parts.password
        or port not in (None, 443)
    ):
        raise DependencyFailure("unsupported_map_link")
    query = parse_qs(parts.query)
    values = query.get("query", []) if parts.path.rstrip("/") == "/maps/search" else []
    # Legacy ?q=coordinate is an explicit query, unlike a map centre; live status is unverified.
    if parts.hostname == "maps.google.com" and parts.path == "/":
        values = query.get("q", [])
    if len(values) == 1 and (match := PAIR.fullmatch(values[0])):
        lat, lng = map(float, match.groups())
        if not -90 <= lat <= 90 or not -180 <= lng <= 180:
            raise DependencyFailure("unsupported_map_coordinates")
        return (lat, lng), False
    official = parts.hostname == "maps.app.goo.gl" or parts.path.startswith("/maps/place/")
    if not official:
        raise DependencyFailure("unsupported_map_link")
    return None, True


class GoogleEvidenceProvider:
    def __init__(
        self,
        http: JsonHTTP,
        api_key: str,
        *,
        request_upper_usd: Decimal,
        limits: GeographicLimits | None = None,
    ) -> None:
        self.http = http
        self.api_key = api_key
        self.request_upper_usd = request_upper_usd
        self.limits = limits or GeographicLimits()

    async def lookup_evidence(self, request: GeoEvidenceRequest) -> GeoEvidenceResult:
        context = active_evaluation.get()
        if context is None:
            raise ValueError("Google lookup requires an active evaluation/usage context")
        findings: list[GeoEvidenceFinding] = []
        last_error = None
        progress = {}
        for retry in range(context.limits.evidence_retries + 1):
            context.evidence_attempts += 1
            attempt = self._attempt(context, request, findings)
            attempt.progress = progress
            try:
                async with asyncio.timeout(context.remaining(context.limits.evidence_seconds)):
                    await attempt.run()
                return self._report(request, findings, None)
            except (DependencyFailure, TimeoutError) as error:
                last_error = (
                    error
                    if isinstance(error, DependencyFailure)
                    else DependencyFailure("evidence_timeout", temporary=True)
                )
                if not last_error.temporary or retry == context.limits.evidence_retries:
                    break
                context.record("evidence_retry", code=last_error.code)
        return self._report(request, findings, last_error)

    def _attempt(self, context, request, findings):
        return _GoogleAttempt(self, context, request, findings)

    @staticmethod
    def _report(request, findings, error):
        if findings and error is not None:
            status = "incomplete"
        elif error is None:
            status = "completed"
        elif error.temporary:
            status = "temporarily_unavailable"
        elif error.code.startswith(("unsupported_", "map_country_")):
            status = "unsupported_input"
        else:
            status = "invalid_provider_data"
        report = GeoEvidenceResult(
            provider="google",
            input_fingerprint=request.fingerprint(),
            retrieved_at=datetime.now(UTC),
            status=status,
            findings=tuple(findings),
            reason=error.code if error else None,
        )
        if not report.matches_request(request):
            raise DependencyFailure("invalid_google_report_binding")
        return report


class _GoogleAttempt:
    """Local request-count/deadline state; never shared between concurrent lookups."""

    def __init__(self, owner, context, request, findings):
        self.owner = owner
        self.context = context
        self.request = request
        self.findings = findings
        self.progress = {}
        self.requests = 0
        self.started = time.monotonic()

    async def call(self, method, url, *, body=None, params=None, mask=None):
        if self.requests >= self.context.limits.evidence_http_requests:
            raise LimitReached("evidence_http_limit")
        remaining = min(
            self.context.remaining(),
            self.context.limits.evidence_seconds - (time.monotonic() - self.started),
        )
        if remaining <= 0:
            raise DependencyFailure("evidence_timeout", temporary=True)
        self.requests += 1
        headers = {"X-Goog-Api-Key": self.owner.api_key}
        if url.endswith("/mcp"):
            headers["Accept"] = "application/json, text/event-stream"
        if mask:
            headers["X-Goog-FieldMask"] = mask
        return await self.owner.http.request(
            method,
            url,
            context=self.context,
            timeout=remaining,
            upper_usd=self.owner.request_upper_usd,
            headers=headers,
            body=body,
            params=params,
        )

    async def run(self):
        if self.request.query is not None:
            body = {
                "input": self.request.query,
                "includeQueryPredictions": False,
                "includePureServiceAreaBusinesses": False,
            }
            if self.request.country_context:
                body["includedRegionCodes"] = [self.request.country_context.lower()]
            response = self.progress.get("autocomplete")
            if response is None:
                response = await self.call(
                    "POST", "https://places.googleapis.com/v1/places:autocomplete", body=body
                )
                self.progress["autocomplete"] = response
            if "error" in response or (response and "suggestions" not in response):
                raise DependencyFailure("invalid_google_suggestions")
            suggestions = response.get("suggestions", [])
            if not isinstance(suggestions, list):
                raise DependencyFailure("invalid_google_suggestions")
            predictions = []
            for suggestion in suggestions:
                if not isinstance(suggestion, dict) or not isinstance(
                    suggestion.get("placePrediction"), dict
                ):
                    raise DependencyFailure("invalid_google_prediction")
                place_id = suggestion["placePrediction"].get("placeId")
                if not isinstance(place_id, str) or not PLACE_ID.fullmatch(place_id):
                    raise DependencyFailure("invalid_google_place_id")
                if place_id not in predictions:
                    predictions.append(place_id)
            for place_id in predictions[: self.request.result_limit]:
                if any(f.reference == "google:place:" + place_id for f in self.findings):
                    continue
                await self.details(place_id)
            return
        coordinates, official = link_target(str(self.request.map_link))
        if official:
            response = self.progress.get("url_resolution")
            if response is None:
                response = await self.call(
                    "POST",
                    "https://mapstools.googleapis.com/v1:resolveMapsUrls",
                    body={"urls": [str(self.request.map_link)]},
                )
                self.progress["url_resolution"] = response
            errors = response.get("failedRequests", {})
            if errors:
                item = errors.get("0") if isinstance(errors, dict) else None
                if not isinstance(item, dict):
                    raise DependencyFailure("invalid_google_url_failure")
                code = item.get("code")
                if code == 13:
                    raise DependencyFailure("temporarily_unavailable", temporary=True)
                raise DependencyFailure("unsupported_unique_place_link")
            entities = response.get("entities")
            if not isinstance(entities, list) or len(entities) != 1:
                raise DependencyFailure("invalid_google_url_resolution")
            # Official Entity.place is a resource name: places/PLACE_ID.
            entity = entities[0]
            resource = entity.get("place") if isinstance(entity, dict) else None
            place_id = (
                resource.removeprefix("places/")
                if (isinstance(resource, str) and resource.startswith("places/"))
                else None
            )
            if not isinstance(place_id, str) or not PLACE_ID.fullmatch(place_id):
                raise DependencyFailure("invalid_google_url_entity")
            await self.details(place_id)
            return
        response = self.progress.get("reverse")
        if response is None:
            response = await self.call(
                "GET",
                "https://maps.googleapis.com/maps/api/geocode/json",
                params={"latlng": f"{coordinates[0]},{coordinates[1]}", "key": self.owner.api_key},
            )
            self.progress["reverse"] = response
        status = response.get("status")
        if status in ("UNKNOWN_ERROR", "OVER_QUERY_LIMIT"):
            raise DependencyFailure("temporarily_unavailable", temporary=True)
        if status == "ZERO_RESULTS":
            return
        if status != "OK" or not isinstance(response.get("results"), list):
            raise DependencyFailure("invalid_google_reverse_response")
        for result in response["results"][: self.request.result_limit]:
            if isinstance(result, dict) and any(
                f.reference == "google:place:" + str(result.get("place_id")) for f in self.findings
            ):
                continue
            await self.add_finding(result, legacy=True, coordinates=coordinates)

    async def details(self, place_id):
        value = self.progress.get("details:" + place_id)
        if value is None:
            value = await self.call(
                "GET",
                "https://places.googleapis.com/v1/places/" + quote(place_id, safe=""),
                mask="id,displayName,formattedAddress,addressComponents,location,googleMapsUri",
            )
            self.progress["details:" + place_id] = value
        if value.get("id") != place_id:
            raise DependencyFailure("invalid_google_place_binding")
        await self.add_finding(value)

    async def add_finding(self, value, *, legacy=False, coordinates=None):
        if not isinstance(value, dict):
            raise DependencyFailure("invalid_google_place")
        components = value.get("address_components" if legacy else "addressComponents")
        if not isinstance(components, list):
            raise DependencyFailure("missing_google_country_evidence")
        country = None
        locality = None
        for component in components:
            if not isinstance(component, dict) or not isinstance(component.get("types"), list):
                raise DependencyFailure("invalid_google_components")
            if "country" in component["types"]:
                country = component.get("short_name" if legacy else "shortText")
            if "locality" in component["types"]:
                locality = component.get("long_name" if legacy else "longText")
        if self.request.country_context and country != self.request.country_context:
            # Never label a foreign point domestic or silently search for a replacement.
            raise DependencyFailure("map_country_conflict_or_unverified")
        place_id = value.get("place_id" if legacy else "id")
        if not isinstance(place_id, str) or not PLACE_ID.fullmatch(place_id):
            raise DependencyFailure("invalid_google_place_id")
        address = value.get("formatted_address" if legacy else "formattedAddress")
        display = value.get("displayName", {})
        geometry = value.get("geometry", {})
        if not isinstance(display, dict) or not isinstance(geometry, dict):
            raise DependencyFailure("invalid_google_place_shape")
        name = display.get("text") if not legacy else None
        location = geometry.get("location") if legacy else value.get("location")
        if location is not None and not isinstance(location, dict):
            raise DependencyFailure("invalid_google_location_shape")
        if coordinates is None and isinstance(location, dict):
            coordinates = (
                location.get("lat" if legacy else "latitude"),
                location.get("lng" if legacy else "longitude"),
            )
        try:
            finding = GeoEvidenceFinding(
                reference="google:place:" + place_id,
                label=name or address,
                address_text=address,
                locality=locality,
                country_code=country,
                map_link="https://www.google.com/maps/search/?api=1&query="
                + quote(address or place_id)
                + "&query_place_id="
                + quote(place_id),
                latitude=coordinates[0] if coordinates else None,
                longitude=coordinates[1] if coordinates else None,
            )
        except ValidationError:
            raise DependencyFailure("invalid_google_finding") from None
        if finding.reference not in {f.reference for f in self.findings}:
            self.findings.append(finding)
