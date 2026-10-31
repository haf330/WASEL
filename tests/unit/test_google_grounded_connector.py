"""Dedicated grounding data, exact identity and attribution; controlled HTTP only."""

import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from wasel_core.domain.geographic_evidence import GeoEvidenceRequest
from wasel_core.geography.execution import (
    EvaluationContext,
    GeographicLimits,
    UsageAllowance,
    active_evaluation,
)
from wasel_runtime.geography.grounding import GroundedGoogleEvidenceProvider
from wasel_runtime.geography.http import JsonHTTP


def grounded(place_id="one"):
    return {
        "places": [
            {
                "id": place_id,
                "place": "places/" + place_id,
                "googleMapsLinks": {"placeUrl": "https://maps.google.com/?cid=123"},
                "attribution": {"title": "Google Maps", "url": "https://maps.google.com/"},
                "location": {"latitude": 33.9, "longitude": 35.5},
            }
        ],
        "summary": "Unchanged grounded summary [0]",
    }


def invoke(
    *,
    payload=None,
    country="LB",
    transient=False,
    rpc_transient=False,
    limit=1,
    secondary_country="LB",
    locating_information=False,
    natural_text_query=False,
    trace=None,
):
    calls = []
    attempts = 0

    def handler(request):
        nonlocal attempts
        calls.append(request)
        if request.url.path.endswith(":autocomplete"):
            return httpx.Response(
                200,
                json={
                    "suggestions": [{"placePrediction": {"placeId": str(i)}} for i in range(limit)]
                    if limit > 1
                    else [{"placePrediction": {"placeId": "one"}}]
                },
            )
        if request.url.path.endswith("/mcp"):
            attempts += 1
            if transient and attempts == 1:
                return httpx.Response(503)
            assert request.headers["Accept"] == "application/json, text/event-stream"
            body = json.loads(request.content)
            assert body["params"]["name"] == "search_places"
            if rpc_transient and attempts == 1:
                return httpx.Response(
                    200, json={"jsonrpc": "2.0", "id": body["id"], "error": {"code": -32603}}
                )
            place_id = (
                "one"
                if natural_text_query
                else body["params"]["arguments"]["text_query"].rsplit(" ", 1)[-1]
            )
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "structuredContent": payload if payload is not None else grounded(place_id)
                    },
                },
            )
        place_id = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(
            200,
            json={
                "id": place_id,
                "displayName": {"text": "Raw Places name"},
                "formattedAddress": "Raw Places address",
                "addressComponents": [
                    {
                        "types": ["country"],
                        "shortText": secondary_country if place_id == "other" else country,
                    },
                    {"types": ["locality"], "longText": "Raw locality"},
                ],
            },
        )

    async def run():
        context = EvaluationContext(GeographicLimits(), UsageAllowance())
        context.trace_google = trace
        token = active_evaluation.set(context)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                report = await GroundedGoogleEvidenceProvider(
                    JsonHTTP(client),
                    "fixture-key",
                    request_upper_usd=Decimal("0.017"),
                    locating_information=locating_information,
                    natural_text_query=natural_text_query,
                ).lookup_evidence(
                    GeoEvidenceRequest(
                        query="Synthetic landmark", country_context="LB", result_limit=limit
                    )
                )
                return report, context, calls
        finally:
            active_evaluation.reset(token)

    return asyncio.run(run())


def test_only_grounded_summary_reaches_model_facing_evidence():
    report, context, calls = invoke()
    assert report.status == "completed"
    finding = report.findings[0]
    assert finding.label == "Unchanged grounded summary [0]"
    assert finding.locality is None and finding.address_text is None
    assert "Raw Places" not in report.model_dump_json()
    assert finding.country_code == "LB"
    assert str(finding.map_link) == "https://maps.google.com/?cid=123"
    assert len(calls) == context.evidence_http_requests == 3
    assert context.source_attributions[finding.reference]["provider"] == "Google Maps"
    assert "Unchanged grounded summary" not in json.dumps(context.events)


def test_country_rejection_happens_before_grounding_call():
    report, _, calls = invoke(country="FR")
    assert not report.findings
    assert report.status == "unsupported_input"
    assert all(not str(c.url).endswith("/mcp") for c in calls)


@pytest.mark.parametrize(
    "change",
    [
        {"places": []},
        {"places": [{}, {}]},
        {"summary": ""},
        {"places": [grounded("other")["places"][0] | {"place": "places/mismatch"}]},
    ],
)
def test_unbound_or_ambiguous_summary_is_not_returned_as_evidence(change):
    report, _, _ = invoke(payload=grounded() | change)
    assert not report.findings
    assert report.status == "invalid_provider_data"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/source",
        "http://maps.google.com/",
        "https://secret@maps.google.com/",
        "https://maps.google.com:999/",
    ],
)
def test_unsafe_source_urls_are_not_accepted(url):
    payload = grounded()
    payload["places"][0]["googleMapsLinks"]["placeUrl"] = url
    report, _, _ = invoke(payload=payload)
    assert not report.findings
    assert report.reason == "invalid_google_source_link"


def test_retry_keeps_successful_country_and_place_lookup_work():
    report, context, calls = invoke(transient=True)
    assert report.status == "completed"
    assert context.evidence_attempts == 2
    assert len(calls) == 4
    assert sum(c.url.path.endswith(":autocomplete") for c in calls) == 1
    assert sum(c.url.path.endswith("/mcp") for c in calls) == 2


def test_temporary_rpc_error_is_retried_without_reusing_the_error():
    report, context, calls = invoke(rpc_transient=True)
    assert report.status == "completed"
    assert context.evidence_attempts == 2
    assert sum(c.url.path.endswith("/mcp") for c in calls) == 2
    assert len(calls) == 4


def test_subrequest_limit_includes_grounding_and_preserves_completed_finding():
    report, context, calls = invoke(limit=3)
    assert report.status == "incomplete"
    assert report.reason == "evidence_http_limit"
    assert len(report.findings) == 1
    assert len(calls) == context.evidence_http_requests == 4


def test_new_free_text_source_requires_its_own_country_verification():
    report, context, calls = invoke(payload=grounded("other"))
    assert report.status == "completed"
    assert report.findings[0].reference == "google:place:other"
    assert len(calls) == context.evidence_http_requests == 4
    assert calls[-1].url.path.endswith("/other")


def test_missing_attribution_is_a_failure_without_raw_places_fallback():
    payload = grounded()
    del payload["places"][0]["attribution"]
    report, _, _ = invoke(payload=payload)
    assert not report.findings
    assert report.reason == "missing_grounding_attribution"


def test_multi_place_summary_requires_country_and_attribution_for_every_source():
    payload = grounded("0")
    payload["places"].append(grounded("other")["places"][0])
    payload["summary"] = "Unchanged summary [0] and [1]"
    report, context, _ = invoke(payload=payload, limit=2)
    assert len(report.findings) == 2
    assert {f.reference for f in report.findings} == {"google:place:0", "google:place:other"}
    assert all(f.label == payload["summary"] for f in report.findings)
    assert len(context.source_attributions) == 2
    assert context.evidence_http_requests == 4


def test_foreign_secondary_source_prevents_exposing_whole_summary():
    payload = grounded("0")
    payload["places"].append(grounded("other")["places"][0])
    report, context, _ = invoke(payload=payload, limit=2, secondary_country="FR")
    assert not report.findings
    assert not context.source_attributions
    assert report.reason == "map_country_conflict_or_unverified"


def test_collection_lookup_requests_location_without_exposing_raw_places_as_evidence():
    report, context, calls = invoke(locating_information=True)
    assert report.status == "completed"
    rpc = next(c for c in calls if c.url.path.endswith("/mcp"))
    query = json.loads(rpc.content)["params"]["arguments"]["text_query"]
    assert "street, district and city" in query
    assert query.endswith("place ID one")
    assert report.findings[0].label == "Unchanged grounded summary [0]"
    assert report.findings[0].address_text is None
    assert len(calls) == context.evidence_http_requests == 3


def test_empty_grounding_exposes_response_shape_without_provider_content():
    events = []
    report, _, _ = invoke(payload={}, trace=events.append)
    assert report.reason == "ambiguous_or_invalid_grounding"
    assert events == [
        {
            "kind": "google_grounding_response",
            "has_summary": False,
            "place_count": None,
            "response_keys": [],
            "query_contains_place_id": True,
            "query_requests_location_details": False,
        }
    ]


def test_natural_grounding_search_preserves_whole_supplied_query():
    report, _, calls = invoke(natural_text_query=True, locating_information=True)
    rpc = next(call for call in calls if call.url.path.endswith("/mcp"))
    query = json.loads(rpc.content)["params"]["arguments"]["text_query"]
    assert "Synthetic landmark" in query
    assert "which locality" in query
    assert report.status == "completed"
    assert report.findings[0].country_code == "LB"


def test_natural_search_checks_country_before_exposing_source():
    report, _, calls = invoke(natural_text_query=True, country="FR")
    assert report.status == "unsupported_input"
    assert report.findings == ()
    assert sum(c.url.path.endswith("/mcp") for c in calls) == 1
    assert any(c.url.path.endswith("/one") for c in calls)


def test_natural_search_never_uses_raw_places_when_summary_is_empty():
    report, _, _ = invoke(natural_text_query=True, payload={})
    assert report.reason == "ambiguous_or_invalid_grounding"
    assert report.findings == ()
