"""Google API-shape and transport tests with httpx mocks, never live verification."""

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
from wasel_runtime.geography.google import GoogleEvidenceProvider
from wasel_runtime.geography.http import JsonHTTP


def place(place_id="one", *, country="LB"):
    components = [{"types": ["locality"], "longText": "Fixture Town"}]
    if country is not None:
        components.append({"types": ["country"], "shortText": country})
    return {
        "id": place_id,
        "displayName": {"text": "Fixture Landmark"},
        "formattedAddress": "Fixture Town, Lebanon",
        "addressComponents": components,
        "location": {"latitude": 33.9, "longitude": 35.5},
    }


def invoke(request, handler, *, limits=None):
    async def scenario():
        context = EvaluationContext(limits or GeographicLimits(), UsageAllowance())
        token = active_evaluation.set(context)
        try:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler), trust_env=False
            ) as client:
                provider = GoogleEvidenceProvider(
                    JsonHTTP(client), "SECRET-GOOGLE-KEY", request_upper_usd=Decimal("0.01")
                )
                result = await provider.lookup_evidence(request)
                return result, context
        finally:
            active_evaluation.reset(token)

    return asyncio.run(scenario())


def text_request(country="LB", limit=5):
    return GeoEvidenceRequest(query="fixture landmark", country_context=country, result_limit=limit)


def test_temporary_reverse_response_is_dispatched_again_on_retry():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200, json={"status": "UNKNOWN_ERROR" if len(calls) == 1 else "ZERO_RESULTS"}
        )

    result, context = invoke(
        GeoEvidenceRequest(
            map_link="https://maps.google.com/?q=33.9,35.5", country_context="LB", result_limit=1
        ),
        handler,
    )
    assert result.status == "completed"
    assert not result.findings
    assert len(calls) == context.evidence_attempts == 2


def test_country_is_hard_restricted_and_details_have_minimal_fields():
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith(":autocomplete"):
            body = json.loads(request.content)
            assert body["includedRegionCodes"] == ["lb"]
            assert not body["includeQueryPredictions"]
            return httpx.Response(
                200, json={"suggestions": [{"placePrediction": {"placeId": "one"}}]}
            )
        assert request.headers["X-Goog-Api-Key"] == "SECRET-GOOGLE-KEY"
        assert "reviews" not in request.headers["X-Goog-FieldMask"]
        return httpx.Response(200, json=place())

    result, context = invoke(text_request(), handler)
    assert result.status == "completed"
    assert result.findings[0].country_code == "LB"
    assert result.matches_request(text_request())
    assert context.evidence_http_requests == 2
    assert "SECRET" not in json.dumps(context.events)
    assert len(calls) == 2


@pytest.mark.parametrize("country", [None, "FR"])
def test_known_country_rejects_foreign_and_country_unknown_details(country):
    def handler(request):
        if request.url.path.endswith(":autocomplete"):
            return httpx.Response(
                200, json={"suggestions": [{"placePrediction": {"placeId": "one"}}]}
            )
        return httpx.Response(200, json=place(country=country))

    result, _ = invoke(text_request(), handler)
    assert result.status == "unsupported_input"
    assert not result.findings
    assert result.reason == "map_country_conflict_or_unverified"


def test_unknown_country_is_not_filled_from_request_or_hardcoded_default():
    def handler(request):
        if request.url.path.endswith(":autocomplete"):
            assert "includedRegionCodes" not in json.loads(request.content)
            return httpx.Response(
                200, json={"suggestions": [{"placePrediction": {"placeId": "one"}}]}
            )
        return httpx.Response(200, json=place(country="FR"))

    result, _ = invoke(text_request(country=None), handler)
    assert result.findings[0].country_code == "FR"


def test_http_subrequest_cap_retains_reliable_partial_findings():
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith(":autocomplete"):
            return httpx.Response(
                200,
                json={"suggestions": [{"placePrediction": {"placeId": str(i)}} for i in range(5)]},
            )
        return httpx.Response(200, json=place(request.url.path.rsplit("/", 1)[1]))

    result, context = invoke(text_request(), handler)
    assert result.status == "incomplete"
    assert result.reason == "evidence_http_limit"
    assert len(result.findings) == 3
    assert len(calls) == context.evidence_http_requests == 4


@pytest.mark.parametrize("body", [{}, {"suggestions": []}])
def test_completed_empty_lookup_is_not_outside_coverage(body):
    result, context = invoke(text_request(), lambda r: httpx.Response(200, json=body))
    assert result.status == "completed"
    assert not result.findings
    assert context.evidence_attempts == 1


@pytest.mark.parametrize(
    "body",
    [
        {"suggestions": None},
        {"suggestions": "bad"},
        {"error": "bad"},
        {"suggestions": [{"placePrediction": {"placeId": "../bad"}}]},
        {"suggestions": [{"queryPrediction": {"text": "not a place"}}]},
    ],
)
def test_invalid_provider_data_is_not_empty_success_or_retried(body):
    result, context = invoke(text_request(), lambda r: httpx.Response(200, json=body))
    assert result.status == "invalid_provider_data"
    assert context.evidence_attempts == 1
    assert not result.findings


@pytest.mark.parametrize("status", [401, 403, 400, 302])
def test_permanent_errors_and_redirects_are_not_retried(status):
    result, context = invoke(text_request(), lambda r: httpx.Response(status))
    assert result.status == ("unsupported_input" if status == 400 else "invalid_provider_data")
    assert context.evidence_attempts == context.evidence_http_requests == 1


def test_one_temporary_transport_retry_is_bounded():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, json={})

    result, context = invoke(text_request(), handler)
    assert result.status == "completed"
    assert context.evidence_attempts == len(calls) == 2


def test_exhausted_transport_failure_has_no_fabricated_matches():
    result, context = invoke(text_request(), lambda r: httpx.Response(503))
    assert result.status == "temporarily_unavailable"
    assert not result.findings
    assert context.evidence_attempts == 2


def test_configurable_zero_retries_makes_exactly_one_attempt():
    _, context = invoke(
        text_request(), lambda r: httpx.Response(503), limits=GeographicLimits(evidence_retries=0)
    )
    assert context.evidence_http_requests == context.evidence_attempts == 1


@pytest.mark.parametrize(
    "link",
    [
        "https://evil.example/pin",
        "https://www.google.com.evil.example/maps/place/pin",
        "https://www.google.com/maps/@33.9,35.5,12z",
        "https://www.google.com/maps/?center=33.9,35.5",
        "https://www.google.com/maps/search/?api=1&query=not-a-coordinate",
        "https://www.google.com/maps/search/?api=1&query=999,999",
        "https://user:password@www.google.com/maps/place/pin",
        "http://www.google.com/maps/place/pin",
        "https://www.google.com:8080/maps/place/pin",
    ],
)
def test_unsupported_links_make_no_network_requests(link):
    request = GeoEvidenceRequest(map_link=link, country_context="LB", result_limit=5)

    def no_network(request):
        pytest.fail("unsupported link was fetched")

    result, context = invoke(request, no_network)
    assert result.status == "unsupported_input"
    assert not result.findings
    assert context.evidence_http_requests == 0


def test_coordinate_link_uses_exact_supplied_pin_not_returned_area_centroid():
    request = GeoEvidenceRequest(
        map_link="https://www.google.com/maps/search/?api=1&query=33.9,35.5",
        country_context="LB",
        result_limit=5,
    )

    def handler(request):
        assert request.url.host == "maps.googleapis.com"
        assert request.url.params["latlng"] == "33.9,35.5"
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "results": [
                    {
                        "place_id": "pin",
                        "formatted_address": "Fixture Town",
                        "address_components": [
                            {"types": ["country"], "short_name": "LB"},
                            {"types": ["locality"], "long_name": "Fixture Town"},
                        ],
                        "geometry": {"location": {"lat": 34.0, "lng": 36.0}},
                    }
                ],
            },
        )

    result, _ = invoke(request, handler)
    assert result.findings[0].latitude == 33.9
    assert result.findings[0].longitude == 35.5
    assert result.findings[0].locality == "Fixture Town"


def test_official_short_link_uses_resource_name_from_entity_then_bound_place_details():
    request = GeoEvidenceRequest(
        map_link="https://maps.app.goo.gl/fixture", country_context="LB", result_limit=5
    )
    calls = []

    def handler(req):
        calls.append(req)
        assert req.url.host not in {"maps.app.goo.gl", "www.google.com"}
        if req.url.host == "mapstools.googleapis.com":
            assert json.loads(req.content)["urls"] == [str(request.map_link)]
            return httpx.Response(200, json={"entities": [{"place": "places/one"}]})
        return httpx.Response(200, json=place())

    result, context = invoke(request, handler)
    assert result.status == "completed"
    assert result.findings[0].reference == "google:place:one"
    assert len(calls) == context.evidence_http_requests == 2


@pytest.mark.parametrize(
    "body",
    [
        {"entities": []},
        {"entities": [{"placeId": "wrong-field"}]},
        {"entities": [{"place": "places/../unsafe"}]},
        {"entities": [{}], "failedRequests": {"0": {"code": 3}}},
    ],
)
def test_unresolvable_or_malformed_official_links_never_invent_pin_data(body):
    request = GeoEvidenceRequest(
        map_link="https://maps.app.goo.gl/fixture", country_context="LB", result_limit=5
    )
    result, context = invoke(request, lambda r: httpx.Response(200, json=body))
    assert result.status in {"unsupported_input", "invalid_provider_data"}
    assert not result.findings
    assert context.evidence_http_requests == 1


def test_shared_usage_budget_blocks_dispatch_before_http():
    async def scenario():
        context = EvaluationContext(GeographicLimits(), UsageAllowance(limit_usd=Decimal("0")))
        token = active_evaluation.set(context)

        def no_network(request):
            pytest.fail("usage budget was bypassed")

        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(no_network)) as client:
                adapter = GoogleEvidenceProvider(
                    JsonHTTP(client), "secret", request_upper_usd=Decimal("0.01")
                )
                result = await adapter.lookup_evidence(text_request())
                assert result.status == "invalid_provider_data"
                assert result.reason == "usage_budget_exhausted"
                assert context.evidence_http_requests == 0
        finally:
            active_evaluation.reset(token)

    asyncio.run(scenario())
