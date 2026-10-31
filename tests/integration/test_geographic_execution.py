"""Compose production resolver/connectors over controlled HTTP, not real LLM evidence."""

import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from wasel_core.domain.geographic_resolution import GeoResolutionRequest
from wasel_core.geography import ToolLoopResolver
from wasel_core.geography.company_search import Area, CompanySearch
from wasel_core.geography.tool_loop import LoopAction
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.places import GooglePlaceSearch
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
    actions = iter(
        [
            {"action": "google_place", "query": "Fixture Tower"},
            {"action": "search_company", "query": "Fixture Area Alpha"},
            {"action": "finish", "status": "resolved", "area": "Fixture Area Alpha"},
        ]
    )

    def handler(http_request):
        nonlocal model_calls
        calls.append(http_request.url.host)
        if http_request.url.host == "openrouter.ai":
            model_calls += 1
            if temporary_failure and model_calls == 1:
                return httpx.Response(503)
            action = {"thought": "t", **next(actions)}
            if action["action"] == "search_company":
                messages = json.loads(http_request.content)["messages"]
                assert "locality: Fixture Area Alpha" in messages[-1]["content"]
            return httpx.Response(
                200,
                json={
                    "model": endpoint.model,
                    "provider": endpoint.provider,
                    "choices": [{"message": {"content": json.dumps(action)}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 30, "cost": "0.00016"},
                },
            )
        assert json.loads(http_request.content)["regionCode"] == "LB"
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": "fixture",
                        "displayName": {"text": "Fixture Tower"},
                        "formattedAddress": "Fixture Area Alpha, Lebanon",
                        "addressComponents": [
                            {"types": ["locality"], "longText": "Fixture Area Alpha"},
                            {"types": ["country"], "shortText": "LB"},
                        ],
                    }
                ]
            },
        )

    path = tmp_path / "usage.sqlite3"
    UsageLedger.initialize(path, Decimal("10"))
    ledger = UsageLedger(path, Decimal("10"))
    reports = []
    area = request.company_geography.areas[0]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            http = JsonHTTP(client)
            resolver = ToolLoopResolver(
                OpenRouterModel(
                    http, "fixture-key", endpoint, schema=LoopAction.model_json_schema()
                ),
                GooglePlaceSearch(http, "fixture-key", request_upper_usd=Decimal("0.01")),
                CompanySearch([Area(area.name, "Fixture", "TEST-R", "Fixture", area.reference)]),
                lambda order, key: area,
                allowance=ledger,
                diagnostics=reports.append,
            )
            return await resolver.resolve_geography(request)

    before = request.model_dump_json()
    result = asyncio.run(run())
    assert result.status == "resolved" and result.route_id == "TEST-R"
    assert result.evidence_references == ("fixture:area", "google:place:fixture")
    assert request.accepts_result(result)
    assert request.model_dump_json() == before
    assert reports[0]["model_attempts"] == 3 + temporary_failure
    assert reports[0]["model_retries"] == temporary_failure
    assert reports[0]["evidence_http_requests"] == 1
    assert ledger.reserved_usd > Decimal("0.01")
    assert len(calls) == 4 + temporary_failure
    serialized = json.dumps(reports)
    assert "Fixture Area Alpha" not in serialized
    assert "fixture-key" not in serialized
