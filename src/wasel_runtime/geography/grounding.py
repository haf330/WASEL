"""LLM-facing Google evidence: country verification plus dedicated Grounding Lite output.

Ordinary Places/Geocoding observations remain internal validation data. Only an
unchanged grounded summary with verified and attributed source IDs is returned.
No source content or attribution is cached across evaluations or put in diagnostics.
"""

import json
from urllib.parse import urlsplit

from pydantic import ValidationError

from wasel_core.domain.geographic_evidence import GeoEvidenceFinding
from wasel_core.geography.execution import DependencyFailure
from wasel_runtime.geography.google import (
    GOOGLE_HOSTS,
    PLACE_ID,
    GoogleEvidenceProvider,
    _GoogleAttempt,
)


class GroundedGoogleEvidenceProvider(GoogleEvidenceProvider):
    def __init__(self, *args, locating_information=False, natural_text_query=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.locating_information = locating_information
        self.natural_text_query = natural_text_query

    def _attempt(self, context, request, findings):
        return _GroundedAttempt(self, context, request, findings)


def _source_url(value):
    if not isinstance(value, str):
        raise DependencyFailure("missing_google_source_link")
    try:
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or parts.hostname not in GOOGLE_HOSTS
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
        ):
            raise ValueError
    except ValueError:
        raise DependencyFailure("invalid_google_source_link") from None
    return value


class _GroundedAttempt(_GoogleAttempt):
    async def run(self):
        if self.owner.natural_text_query and self.request.query is not None:
            query = self.request.query
            if self.owner.locating_information:
                query = (
                    "Identify the geographic location of these address clues. Where are any "
                    "named landmarks, and which locality, district and city are they in or "
                    "near? State only relationships supported by map evidence. " + query
                )
            await self.ground(query, place_id=None, original_country=None)
        else:
            await super().run()

    async def add_finding(self, value, *, legacy=False, coordinates=None):
        before = len(self.findings)
        await super().add_finding(value, legacy=legacy, coordinates=coordinates)
        if len(self.findings) == before:
            return
        verified = self.findings.pop()
        place_id = verified.reference.removeprefix("google:place:")
        # The exact source identity is mandatory. A summary about a different or
        # additional place cannot become evidence about this verified destination.
        query = (
            verified.label + "; address " + (verified.address_text or "") + "; place ID " + place_id
        )
        if self.owner.locating_information:
            query = (
                "Where is this exact place? Include its street, district and city "
                "when supported by Maps evidence. " + query
            )
        await self.ground(
            query,
            place_id=place_id,
            original_country=verified.country_code,
            legacy=legacy,
            coordinates=coordinates,
        )

    async def ground(self, query, *, place_id, original_country, legacy=False, coordinates=None):
        arguments = {"text_query": query}
        if self.request.country_context:
            # Formatting only. Hard restriction comes from verified API evidence.
            arguments["region_code"] = self.request.country_context
        progress_key = "grounding:" + (place_id or "natural-text")
        response = self.progress.get(progress_key)
        if response is None:
            response = await self.call(
                "POST",
                "https://mapstools.googleapis.com/mcp",
                body={
                    "jsonrpc": "2.0",
                    "id": self.context.reference,
                    "method": "tools/call",
                    "params": {"name": "search_places", "arguments": arguments},
                },
            )
        if response.get("id") != self.context.reference or response.get("jsonrpc") != "2.0":
            raise DependencyFailure("invalid_grounding_rpc_binding")
        if "error" in response:
            error = response["error"]
            code = error.get("code") if isinstance(error, dict) else None
            raise DependencyFailure("grounding_rpc_failure", temporary=code == -32603)
        self.progress[progress_key] = response
        result = response.get("result")
        if not isinstance(result, dict) or result.get("isError"):
            raise DependencyFailure("invalid_grounding_tool_result")
        payload = result.get("structuredContent")
        if payload is None:
            content = result.get("content")
            if (
                not isinstance(content, list)
                or len(content) != 1
                or not isinstance(content[0], dict)
            ):
                raise DependencyFailure("invalid_grounding_content")
            try:
                payload = json.loads(content[0]["text"])
            except (KeyError, TypeError, ValueError):
                raise DependencyFailure("invalid_grounding_content") from None
        if not isinstance(payload, dict):
            raise DependencyFailure("invalid_grounding_payload")
        places, summary = payload.get("places"), payload.get("summary")
        trace = getattr(self.context, "trace_google", None)
        if trace is not None:
            trace(
                {
                    "kind": "google_grounding_response",
                    "has_summary": isinstance(summary, str) and bool(summary.strip()),
                    "place_count": len(places) if isinstance(places, list) else None,
                    "response_keys": sorted(payload),
                    "query_contains_place_id": place_id is not None,
                    "query_requests_location_details": (self.owner.locating_information),
                }
            )
        if (
            not isinstance(places, list)
            or not places
            or not isinstance(summary, str)
            or not summary.strip()
        ):
            raise DependencyFailure("ambiguous_or_invalid_grounding")
        source_ids = []
        for source in places:
            if not isinstance(source, dict):
                raise DependencyFailure("invalid_grounding_source")
            source_id = source.get("id")
            if (
                not isinstance(source_id, str)
                or not PLACE_ID.fullmatch(source_id)
                or source.get("place") != "places/" + source_id
            ):
                raise DependencyFailure("grounding_place_mismatch")
            source_ids.append(source_id)
        if len(set(source_ids)) != len(source_ids):
            raise DependencyFailure("duplicate_grounding_source")
        if self.request.map_link is not None and not legacy and place_id not in source_ids:
            # A unique-place link names its target; nearby places cannot replace it.
            raise DependencyFailure("grounding_place_mismatch")
        references = {f.reference for f in self.findings}
        added = {"google:place:" + sid for sid in source_ids} - references
        if len(self.findings) + len(added) > self.request.result_limit:
            raise DependencyFailure("grounding_findings_limit")
        pending, attributions = [], {}
        for source, source_id in zip(places, source_ids, strict=True):
            country = await self.country_for(source_id, place_id, original_country)
            finding, attribution = self.translate_source(
                source, summary, country, coordinates if legacy else None
            )
            if finding.reference not in references:
                pending.append(finding)
                attributions[finding.reference] = attribution
        # Never expose an unchanged multi-place summary until every associated
        # source is verified and attributed. A bounded partial search is not exhaustive.
        self.findings.extend(pending)
        self.context.source_attributions.update(attributions)

    async def country_for(self, source_id, original_id, original_country):
        if source_id == original_id:
            return original_country
        check = self.progress.get("country:" + source_id)
        if check is None:
            check = await self.call(
                "GET",
                "https://places.googleapis.com/v1/places/" + source_id,
                mask="id,addressComponents",
            )
            self.progress["country:" + source_id] = check
        components = check.get("addressComponents")
        if check.get("id") != source_id or not isinstance(components, list):
            raise DependencyFailure("invalid_grounding_country_binding")
        countries = [
            c.get("shortText")
            for c in components
            if isinstance(c, dict) and isinstance(c.get("types"), list) and "country" in c["types"]
        ]
        country = countries[0] if len(countries) == 1 else None
        if self.request.country_context and country != self.request.country_context:
            raise DependencyFailure("map_country_conflict_or_unverified")
        return country

    @staticmethod
    def translate_source(source, summary, country, pin):
        links, attribution = source.get("googleMapsLinks"), source.get("attribution")
        if not isinstance(links, dict) or not isinstance(attribution, dict):
            raise DependencyFailure("missing_grounding_attribution")
        link = _source_url(links.get("placeUrl"))
        title = attribution.get("title")
        if not isinstance(title, str) or not title.strip():
            raise DependencyFailure("missing_grounding_attribution")
        attribution_url = _source_url(attribution.get("url"))
        location = source.get("location")
        if location is not None and not isinstance(location, dict):
            raise DependencyFailure("invalid_grounding_location")
        latitude = pin[0] if pin else location.get("latitude") if location else None
        longitude = pin[1] if pin else location.get("longitude") if location else None
        try:
            finding = GeoEvidenceFinding(
                reference="google:place:" + source["id"],
                label=summary,
                country_code=country,
                map_link=link,
                latitude=latitude,
                longitude=longitude,
            )
        except ValidationError:
            raise DependencyFailure("invalid_grounded_finding") from None
        return finding, {
            "reference": finding.reference,
            "provider": "Google Maps",
            "url": link,
            "attribution": {"title": title, "url": attribution_url},
        }
