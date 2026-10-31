"""Tool-loop resolver with synthetic areas, a scripted model and controlled Google."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import httpx

from wasel_core.checking import OrderChecker
from wasel_core.domain import OrderCheckRequest
from wasel_core.domain.geographic_resolution import (
    CompanyGeoArea,
    CompanyGeoAssignment,
    CompanyGeoSnapshot,
    GeoResolutionRequest,
)
from wasel_core.geography.company_search import Area, CompanySearch, skeleton, tokens
from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    UsageAllowance,
    active_evaluation,
)
from wasel_core.geography.tool_loop import ToolLoopResolver
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.places import GooglePlaceSearch

AREAS = [
    Area("Achrafiye - الاشرفية", "Beirut", "R1", "East", "row-1"),
    Area("El Achrafiye - أشرفية المية ومية", "Sour", "R9", "South", "row-2"),
    Area("Jounieh Kaslik - جونيه كسليك", "Keserwan", "R4", "North", "row-3"),
    Area("Hazmiye - حازمية", "Beirut", "R8", "Baabda", "row-4"),
    Area("Dahr Broummana - ضهر برمانا", "Maten", "R3", "Hills", "row-5"),
    Area("Broumana - برمانا المتن", "Maten", "R5", "Metn", "row-6"),
]
SEARCH = CompanySearch(AREAS)
ROUTES = {area.key: area for area in AREAS}
SNAPSHOT = CompanyGeoSnapshot(
    source_references=("curated-reference:test",),
    scope_description="Synthetic areas",
    coverage_complete=False,
    mapping_version="test-v1",
)


def definition(order, key):
    area = ROUTES[key]
    # row-4 stands in for a dual-service area with an unknown parcel service.
    assignments = (
        () if key == "row-4" else (CompanyGeoAssignment(branch_id="B", route_id=area.route_id),)
    )
    return CompanyGeoArea(reference=key, name=area.label, assignments=assignments)


def labels(query):
    return [hit.area.label for hit in SEARCH.search(query)]


def test_spelling_variants_share_a_skeleton():
    assert skeleton("achrafieh") == skeleton("achrafiye") == skeleton("ashrafieh")
    assert tokens("الحازمية") == ["حازميه"]
    assert tokens("El Hazmiye") == ["hazmiye"]


def test_search_finds_spelling_article_and_partial_name():
    assert labels("Achrafieh")[0] == "Achrafiye - الاشرفية"
    assert labels("الحازمية")[0] == "Hazmiye - حازمية"
    assert labels("Kaslik") == ["Jounieh Kaslik - جونيه كسليك"]
    assert labels("Broummana")[0] == "Broumana - برمانا المتن"


class Model:
    def __init__(self, *turns):
        self.turns = [t if isinstance(t, str) else json.dumps({"thought": "t", **t}) for t in turns]
        self.messages = []

    async def complete(self, messages, context):
        self.messages = list(messages)
        return self.turns.pop(0)


def run(model, *, places=None, limits=None, sample_order, snapshot=SNAPSHOT, **options):
    async def no_google(query):
        raise AssertionError("google not expected")

    request = GeoResolutionRequest(
        order=sample_order, country_context="LB", company_geography=snapshot
    )
    events = []
    resolver = ToolLoopResolver(
        model,
        places or no_google,
        SEARCH,
        definition,
        limits=limits,
        trace=events.append,
        **options,
    )
    result, found = asyncio.run(resolver.resolve_with_context(request))
    return request, result, found, events


def test_finish_takes_route_from_the_company_definition(sample_order):
    request, result, snapshot, _ = run(
        Model(
            {"action": "search_company", "query": "Achrafieh"},
            {"action": "finish", "status": "resolved", "area": "Achrafiye - الاشرفية"},
        ),
        sample_order=sample_order,
    )
    assert (result.status, result.locality, result.route_id) == (
        "resolved",
        "Achrafiye - الاشرفية",
        "R1",
    )
    assert [area.reference for area in snapshot.areas] == ["row-1"]
    assert request.model_copy(update={"company_geography": snapshot}).accepts_result(result)


def test_unsearched_area_is_refused_and_the_model_continues(sample_order):
    model = Model(
        {"action": "finish", "status": "resolved", "area": "Hazmiye - حازمية"},
        {"action": "search_company", "query": "Kaslik"},
        {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
    )
    _, result, _, events = run(model, sample_order=sample_order)
    assert result.route_id == "R4"
    assert "exact label" in events[0]["observation"]["error"]


def test_unresolved_keeps_partial_locality_without_route(sample_order):
    request, result, snapshot, _ = run(
        Model(
            {"action": "search_company", "query": "Broumana"},
            {
                "action": "finish",
                "status": "unresolved",
                "partial_area": "Broumana - برمانا المتن",
                "unresolved_because": "town_or_region_only",
            },
        ),
        sample_order=sample_order,
    )
    assert (result.status, result.locality, result.route_id) == (
        "unresolved",
        "Broumana - برمانا المتن",
        None,
    )
    assert result.reasons == ("insufficient_address",)
    assert request.model_copy(update={"company_geography": snapshot}).accepts_result(result)


def test_unresolved_needs_a_reason_code(sample_order):
    _, result, _, events = run(
        Model(
            {"action": "finish", "status": "unresolved"},
            {"action": "finish", "status": "unresolved", "unresolved_because": "no_locality"},
        ),
        sample_order=sample_order,
    )
    assert result.reasons == ("insufficient_address",) and result.locality is None
    assert "unresolved_because" in events[0]["observation"]["error"]


def test_area_without_applicable_assignment_is_not_routed(sample_order):
    _, result, _, _ = run(
        Model(
            {"action": "search_company", "query": "Hazmieh"},
            {"action": "finish", "status": "resolved", "area": "Hazmiye - حازمية"},
        ),
        sample_order=sample_order,
    )
    assert (result.status, result.locality, result.reasons) == (
        "unresolved",
        "Hazmiye - حازمية",
        ("missing_mapping",),
    )


def test_only_the_first_action_is_used(sample_order):
    first = json.dumps({"thought": "t", "action": "search_company", "query": "Kaslik"})
    guess = json.dumps({"thought": "t", "action": "finish", "status": "resolved", "area": "x"})
    _, result, _, events = run(
        Model(
            first + guess,
            {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
        ),
        sample_order=sample_order,
    )
    assert result.route_id == "R4" and events[0]["discarded_extra_output"] is True


def test_google_limit_and_failure_become_observations(sample_order):
    calls = []

    async def places(query):
        calls.append(query)
        if len(calls) == 2:
            raise DependencyFailure("temporarily_unavailable", temporary=True)
        return [{"reference": "google:place:p1", "name": "ABC", "areas": ["locality: Achrafieh"]}]

    _, result, _, events = run(
        Model(
            {"action": "google_place", "query": "ABC mall"},
            {"action": "google_place", "query": "again"},
            {"action": "google_place", "query": "third"},
            {"action": "search_company", "query": "Achrafieh"},
            {"action": "finish", "status": "resolved", "area": "Achrafiye - الاشرفية"},
        ),
        places=places,
        limits=GeographicLimits(evidence_lookups=2),
        sample_order=sample_order,
    )
    assert calls == ["ABC mall", "again"]
    assert "unavailable" in events[1]["observation"]["error"]
    assert "limit" in events[2]["observation"]["error"]
    assert result.evidence_references == ("row-1", "google:place:p1")


def test_repeated_invalid_output_is_a_technical_failure(sample_order):
    _, result, _, _ = run(
        Model("not json", "still not json"),
        limits=GeographicLimits(output_corrections=1),
        sample_order=sample_order,
    )
    assert (result.status, result.reasons) == ("failed", ("lookup_error",))


def test_exhausted_steps_are_incomplete_not_failed(sample_order):
    _, result, _, _ = run(
        Model(*[{"action": "search_company", "query": "Kaslik"}] * 3),
        max_steps=3,
        sample_order=sample_order,
    )
    assert (result.status, result.reasons) == ("unresolved", ("evaluation_incomplete",))


def test_clarified_address_is_sent_with_the_original(sample_order):
    order = sample_order.model_copy(update={"clarified_address": "Near ABC, Achrafieh"})
    model = Model({"action": "finish", "status": "unresolved", "unresolved_because": "no_locality"})
    run(model, sample_order=order)
    assert json.loads(model.messages[1]["content"]) == {
        "address": order.original_address,
        "clarified_address": "Near ABC, Achrafieh",
    }


def test_checker_validates_against_the_returned_snapshot():
    class Company:
        async def validate_order(self, request):
            raise AssertionError("company-owned checks are not repeated")

    example = OrderCheckRequest.model_validate_json(
        Path("examples/order-checking/request.json").read_text(encoding="utf-8")
    )
    request = OrderCheckRequest.model_validate(
        example.model_dump()
        | {
            "order": example.order.model_dump()
            | {
                "source_channel": "portal",
                "entry_mode": "data_entry",
                "created_by": "fixture-staff-actor",
            },
            "account_context": example.account_context.model_dump()
            | {"entry_mode": "data_entry", "actor_id": "fixture-staff-actor"},
            "company_geography": SNAPSHOT.model_dump(),
        }
    )
    resolver = ToolLoopResolver(
        Model(
            {"action": "search_company", "query": "Kaslik"},
            {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
        ),
        None,
        SEARCH,
        definition,
    )
    checks = asyncio.run(OrderChecker(resolver, Company()).check_order(request))
    assert checks.geo_resolution.route_id == "R4"
    assert checks.matches_current_inputs(request) and not checks.matches_request(request)


def test_google_place_search_returns_areas_and_records_attribution():
    def handler(request):
        body = json.loads(request.content)
        assert body["regionCode"] == "LB" and "locationRestriction" in body
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": "abc123",
                        "displayName": {"text": "ABC Achrafieh"},
                        "formattedAddress": "Alfred Naccache, Beirut",
                        "googleMapsUri": "https://maps.google.com/?cid=1",
                        "addressComponents": [
                            {"longText": "Achrafieh", "types": ["neighborhood"]},
                            {"longText": "Beirut", "types": ["locality", "political"]},
                            {"longText": "Lebanon", "types": ["country"]},
                        ],
                    }
                ]
            },
        )

    async def call():
        context = EvaluationContext(GeographicLimits(), UsageAllowance())
        token = active_evaluation.set(context)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                search = GooglePlaceSearch(
                    JsonHTTP(client), "key", request_upper_usd=Decimal("0.03")
                )
                return await search("ABC Achrafieh"), context
        finally:
            active_evaluation.reset(token)

    places, context = asyncio.run(call())
    assert places == [
        {
            "reference": "google:place:abc123",
            "name": "ABC Achrafieh",
            "address": "Alfred Naccache, Beirut",
            "areas": ["neighborhood: Achrafieh", "locality: Beirut"],
        }
    ]
    assert context.evidence_http_requests == 1
    assert context.source_attributions["google:place:abc123"]["provider"] == "Google Maps"
