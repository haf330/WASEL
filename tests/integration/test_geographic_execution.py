"""Compose production resolver/connectors over controlled HTTP, not real LLM evidence."""

import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from wasel_core.domain.geographic_resolution import GeoResolutionRequest
from wasel_core.geography import GeographicResolver
from wasel_runtime.geography.google import GoogleEvidenceProvider
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import ModelEndpoint
from wasel_runtime.geography.usage import UsageLedger


@pytest.mark.parametrize("temporary_failure", [False, True])
def test_connectors_compose_with_shared_limits_and_durable_budget(
    tmp_path, sample_order, temporary_failure
):
    request = GeoResolutionRequest(
        order=sample_order,
        country_context="LB",
        company_geography={
            "source_references": ["fixture:policy"],
            "scope_description": "Invented test area",
            "coverage_complete": False,
            "areas": [
                {
                    "reference": "fixture:area",
                    "name": "Fixture Area Alpha",
                    "assignments": [{"branch_id": "TEST-B", "route_id": "TEST-R"}],
                }
            ],
        },
    )
    endpoint = ModelEndpoint(
        model="fixture/model",
        provider="FixtureProvider",
        input_usd_per_million="1",
        output_usd_per_million="2",
    )
    calls = []
    model_calls = 0
    evidence_seen = False

    def handler(http_request):
        nonlocal model_calls, evidence_seen
        calls.append(http_request.url.host)
        if http_request.url.host == "openrouter.ai":
            model_calls += 1
            if temporary_failure and model_calls == 1:
                return httpx.Response(503)
            messages = json.loads(http_request.content)["messages"]
            if not evidence_seen:
                action = {"action": "lookup", "query": "Fixture Area Alpha"}
            else:
                assert any("google:place:fixture" in message["content"] for message in messages)
                action = {
                    "action": "finish",
                    "conclusion": {
                        "status": "resolved",
                        "locality": "Fixture Area Alpha",
                        "country_code": "LB",
                        "branch_id": "TEST-B",
                        "route_id": "TEST-R",
                        "evidence_references": ["fixture:area", "google:place:fixture"],
                    },
                }
            return httpx.Response(
                200,
                json={
                    "model": endpoint.model,
                    "provider": endpoint.provider,
                    "choices": [{"message": {"content": json.dumps(action)}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 30, "cost": "0.00016"},
                },
            )
        if http_request.url.path.endswith(":autocomplete"):
            assert json.loads(http_request.content)["includedRegionCodes"] == ["lb"]
            return httpx.Response(
                200, json={"suggestions": [{"placePrediction": {"placeId": "fixture"}}]}
            )
        evidence_seen = True
        return httpx.Response(
            200,
            json={
                "id": "fixture",
                "displayName": {"text": "Fixture Town"},
                "formattedAddress": "Fixture Area Alpha, Lebanon",
                "addressComponents": [
                    {"types": ["locality"], "longText": "Fixture Area Alpha"},
                    {"types": ["country"], "shortText": "LB"},
                ],
            },
        )

    path = tmp_path / "usage.sqlite3"
    UsageLedger.initialize(path, Decimal("10"))
    ledger = UsageLedger(path, Decimal("10"))
    reports = []

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            http = JsonHTTP(client)
            resolver = GeographicResolver(
                OpenRouterModel(http, "fixture-key", endpoint),
                GoogleEvidenceProvider(http, "fixture-key", request_upper_usd=Decimal("0.01")),
                allowance=ledger,
                diagnostics=reports.append,
            )
            return await resolver.resolve_geography(request)

    before = request.model_dump_json()
    result = asyncio.run(run())
    assert result.status == "resolved"
    assert request.accepts_result(result)
    assert request.model_dump_json() == before
    assert reports[0]["model_attempts"] == 2 + temporary_failure
    assert reports[0]["model_retries"] == temporary_failure
    assert reports[0]["evidence_http_requests"] == 2
    assert ledger.reserved_usd > Decimal("0.02")
    assert len(calls) == 4 + temporary_failure
    serialized = json.dumps(reports)
    assert "Fixture Area Alpha" not in serialized
    assert "fixture-key" not in serialized
