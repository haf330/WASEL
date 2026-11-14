"""Tool-loop resolver with synthetic areas, a scripted model and controlled Google."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from wasel_core.checking import OrderChecker
from wasel_core.domain import OrderCheckRequest
from wasel_core.domain.enums import ParcelService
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


@pytest.mark.parametrize(
    ("query", "label"),
    [
        ("Dora", "Daoura"),
        ("Daoura", "Dora"),
        ("Saida", "Sayda"),
        ("Jounieh", "Juniyyeh"),
        ("Sour", "Sur"),
        ("Tal", "Tall"),
        ("Sidon", "Saida"),
        ("Tyre", "Sour"),
        ("Byblos", "Jbail"),
        ("Choueifat", "Es Shwayfate"),
        ("بدارو", "Badaro"),
        ("Badaro", "بدارو"),
        ("Bhamdoun", "بحمدون"),
        ("دورا", "Daoura"),
    ],
)
def test_search_preserves_short_names_and_cross_script_candidates(query, label):
    search = CompanySearch([Area(label, "Fixture group", "R1", "Route", "row")])
    assert [h.area.label for h in search.search(query)] == [label]


def test_vowel_positions_guard_against_unrelated_latin_consonant_matches():
    search = CompanySearch(
        [
            Area(label, "Fixture group", f"R{i}", "Route", i)
            for i, label in enumerate(("Barti", "Baaouerta", "Beirut Barbour"))
        ]
    )
    assert [h.area.label for h in search.search("Beirut")] == ["Beirut Barbour"]
    assert [h.area.label for h in search.search("بيروت")] == ["Beirut Barbour"]
    # A cross-script token elsewhere must not weaken same-script comparisons.
    assert search.search("Beirut بدارو") == []


def test_cross_script_matching_does_not_turn_single_letters_into_places():
    search = CompanySearch([Area("Badaro", "Fixture", "R1", "Route", "row")])
    assert search.search("ب") == []


@pytest.mark.parametrize("query", ["Rue Maroun Naqqash", "Riad el-Solh", "بدارو Beirut"])
def test_compound_queries_do_not_return_unasked_single_word_places(query):
    search = CompanySearch(
        [
            Area(label, "Remote group", f"R{i}", "Route", i)
            for i, label in enumerate(
                ["Naqqach", "Maarboun", "Sil", "Es Serail", "Halba", "Badaro"]
            )
        ]
    )
    assert search.search(query) == []


@pytest.mark.parametrize(
    ("query", "label", "matched"),
    [
        ("نزلة المكلس", "Mkalless - مكلس", "مكلس"),
        ("شارع الحازمية", "Hazmiye - حازمية", "حازميه"),
        ("طريق صيدا", "Saida - صيدا", "صيدا"),
        ("Market Square", "Market", "market"),
    ],
)
def test_exact_name_mentions_are_visible_without_assigning_the_queries_geographic_role(
    query, label, matched
):
    search = CompanySearch([Area(label, "Fixture", "R1", "Route", "row")])
    hit = search.search(query)[0]
    assert hit.match == "name_mention"
    assert hit.matched_name == matched
    assert not hit.address_specific


def test_compound_civic_search_exposes_exact_namesakes_without_fuzzy_fragments():
    search = CompanySearch(
        [
            Area("Halba", "North", "N", "North", "town"),
            Area("Es Serail", "South", "S", "South", "remote"),
            Area("Halbata", "Elsewhere", "E", "Elsewhere", "similar"),
        ]
    )
    hits = search.search("Halba Serail")
    assert {hit.area.key: hit.match for hit in hits} == {
        "town": "name_mention",
        "remote": "name_mention",
    }
    assert all(not hit.address_specific for hit in hits)


def test_qualified_civic_query_uses_only_address_context_in_the_matching_group():
    search = CompanySearch(
        [
            Area("Serail - سراي", "Nabatieh - النبطية", "LOCAL", "Local", "local"),
            Area("Es Serail - السراي", "Other town", "REMOTE", "Remote", "remote"),
        ]
    )
    assert search.search("السرايا النبطية") == []
    hits = search.search("النبطية", context="النبطية، قرب السرايا")
    assert [(hit.area.key, hit.address_specific) for hit in hits] == [("local", True)]


@pytest.mark.parametrize("query", ["شام", "شام fixture"])
def test_transliteration_does_not_override_an_explicit_other_script_alias(query):
    search = CompanySearch([Area("Shama - شمع", "Fixture", "R1", "Route", "row")])
    assert search.search(query) == []
    assert search.search("شمع")[0].match == "exact"
    assert search.search("Shama")[0].match == "exact"


def test_address_context_respects_the_explicit_alias_in_the_written_script():
    search = CompanySearch([Area("Shama - شمع", "Fixture", "R1", "Route", "row")])
    assert search.search("Fixture", context="شام، قرب fixture landmark") == []


@pytest.mark.parametrize("query", ["Fixture City", "مدينة"])
def test_town_search_preserves_address_named_areas_in_its_group(query):
    search = CompanySearch(
        [
            Area("Fixture City - مدينة", "Fixture City - مدينة", "TOWN", "Town", "town"),
            Area("Civic Hall - سراي", "Fixture City - مدينة", "CIVIC", "Civic", "hall"),
            Area("Distant Hall - سراي", "Other town", "OTHER", "Other", "other"),
            Area("Unmentioned Square", "Fixture City - مدينة", "SQUARE", "Square", "square"),
        ]
    )
    hits = search.search(query, context="مدينة، قرب السرايا، Main street")
    assert {h.area.key for h in hits} == {"town", "hall"}
    assert search.search(query, limit=1, context="مدينة، قرب السرايا")[0].area.key == "hall"
    assert next(h for h in hits if h.area.key == "hall").match == "address_in_group"
    assert {h.area.key for h in search.search(query)} == {"town"}


def test_city_search_keeps_original_street_after_google_supplies_only_city():
    search = CompanySearch(
        [
            Area("Fixture City", "Fixture City", "CITY", "Town", "town"),
            Area("Named Street", "Fixture City", "STREET", "Street", "street"),
        ]
    )
    assert {
        h.area.key
        for h in search.search(
            "Fixture City",
            context="Named Street, near the church",
        )
    } == {"town", "street"}


@pytest.mark.parametrize("query", ["Harbor", "المرفأ"])
def test_group_context_uses_written_town_aliases_and_exact_short_arabic_names(query):
    search = CompanySearch(
        [
            Area("Harbor - المرفأ", "Harbor", "TOWN", "Town", "town"),
            Area("Hill - تل", "Harbor", "HILL", "Hill", "hill"),
            Area("Remote Hill - تل", "Elsewhere", "OTHER", "Other", "remote"),
        ]
    )
    hits = search.search(query, context="المرفأ، ساحة التل، قرب مكتبة")
    assert {hit.area.key: hit.address_specific for hit in hits} == {
        "town": False,
        "hill": True,
    }


def test_neighborhood_alias_does_not_become_an_alias_for_its_entire_group():
    search = CompanySearch(
        [
            Area("Harbor - المرفأ", "Harbor", "TOWN", "Town", "town"),
            Area("Market - سوق", "Harbor", "MARKET", "Market", "market"),
            Area("Hill - تل", "Harbor", "HILL", "Hill", "hill"),
        ]
    )
    assert [hit.area.key for hit in search.search("سوق", context="سوق قرب التل")] == ["market"]


def test_ambiguous_name_exposes_qualifiers_without_short_label_bias():
    areas = [
        Area(f"Jdaide {i} - جديدة منطقة {i}", "Fixture", f"R{i}", "Route", i) for i in range(20)
    ]
    target = Area("Jdaide el Meten - جديدة المتن", "Fixture", "R20", "Route", 20)
    search = CompanySearch([*areas, target])
    assert len(search.search("جديدة")) == 21
    assert target in [h.area for h in search.search("Jdeideh")]
    assert search.search("Jdeideh Metn")[0].area == target
    assert len(search.search("جديدة", limit=5)) == 5


@pytest.mark.parametrize(
    "query,qualified,compound",
    [
        ("Jdeideh", "Jdaide el Meten", "Aaley ej Jdide"),
        ("Broummana", "Broumana Heights", "Ain Broumana"),
    ],
)
def test_partial_spelling_ranks_name_prefix_before_unrelated_compound(query, qualified, compound):
    search = CompanySearch(
        [
            Area(compound, "Fixture", "R1", "Route", "compound"),
            Area(qualified, "Fixture", "R2", "Route", "qualified"),
        ]
    )
    assert [hit.area.key for hit in search.search(query)] == ["qualified", "compound"]


def test_context_ignores_fuzzy_building_words_and_standalone_numbers():
    search = CompanySearch(
        [
            Area("Harbor - المرفأ", "Harbor", "TOWN", "Town", "town"),
            Area("Serail - سراي", "Harbor", "CIVIC", "Civic", "serail"),
            Area("Sibnay - سبنيه", "Harbor", "OTHER", "Other", "sibnay"),
            Area("MINA 2 - مينا طرابلس 2", "Harbor", "MINA", "Mina", "mina"),
            Area("Nwayre", "Beirut", "BM11", "Other Beirut", "nwayre"),
            Area("Mar Mkhayel - مار مخايل", "Beirut", "BM01", "Mar Mikhael", "mkhayel"),
        ]
    )
    hits = search.search("Harbor", context="المرفأ، قرب السرايا، بناية النور، طابق 2")
    assert {hit.area.key: hit.address_specific for hit in hits} == {
        "town": False,
        "serail": True,
    }
    beirut_hits = search.search(
        "Mar Mkhayel Beirut",
        context="Mar Mikhael, Armenia st, near EDL, 2nd building on the right after the stairs",
    )
    assert [hit.area.key for hit in beirut_hits] == ["mkhayel"]
    assert not any(hit.address_specific for hit in beirut_hits)
    alley_search = CompanySearch([Area("Aley - عاليه", "Alley", "BC07", "Aley", "aley")])
    alley_hits = alley_search.search("Aley", context="عاليه، بحمدون الضيعة، طريق العام")
    assert [hit.area.key for hit in alley_hits] == ["aley"]
    assert not alley_hits[0].address_specific


def test_multiword_city_qualified_search_does_not_fuzzy_match_unrelated_area():
    search = CompanySearch(
        [
            Area("El Hamra - حمرا", "Beirut", "BM12", "Hamra", "hamra"),
            Area("Ras Beirut - راس بيروت", "Beirut", "BM13", "Ras", "ras"),
        ]
    )
    assert [hit.area.key for hit in search.search("Hamra, Beirut")] == ["hamra"]


class Model:
    def __init__(self, *turns):
        self.turns = [t if isinstance(t, str) else json.dumps({"thought": "t", **t}) for t in turns]
        self.messages = []

    async def complete(self, messages, context):
        self.messages = list(messages)
        return self.turns.pop(0)


def run(
    model,
    *,
    places=None,
    limits=None,
    sample_order,
    snapshot=SNAPSHOT,
    company=SEARCH,
    area_definition=definition,
    **options,
):
    async def no_google(query):
        raise AssertionError("google not expected")

    request = GeoResolutionRequest(
        order=sample_order, country_context="LB", company_geography=snapshot
    )
    events = []
    resolver = ToolLoopResolver(
        model,
        places or no_google,
        company,
        area_definition,
        limits=limits,
        trace=events.append,
        **options,
    )
    result, found = asyncio.run(resolver.resolve_with_context(request))
    return request, result, found, events


@pytest.mark.parametrize("initial_query", ["Fixture City", "السرايا Fixture City"])
@pytest.mark.parametrize("resolve_specific", [True, False])
@pytest.mark.parametrize("town_group", ["Fixture City", "Regional towns"])
def test_civic_area_cannot_be_bypassed_by_a_broad_town_route(
    sample_order,
    initial_query,
    resolve_specific,
    town_group,
):
    areas = [
        Area("Fixture City", town_group, "CITY", "Town", "town"),
        Area("Civic Hall - السراي", "Fixture City", "CIVIC", "Civic", "hall"),
        Area("Other Ward", "Fixture City", "WARD", "Ward", "ward"),
        Area("Civic Hall Remote - سراي بعيد", "Other group", "REMOTE", "Other", "remote"),
    ]
    search = CompanySearch(areas)
    by_key = {a.key: a for a in areas}

    def area_definition(order, key):
        area = by_key[key]
        return CompanyGeoArea(
            reference=key,
            name=area.label,
            assignments=(CompanyGeoAssignment(branch_id="B", route_id=area.route_id),),
        )

    model = Model(
        {"action": "search_company", "query": initial_query},
        {"action": "finish", "status": "resolved", "area": "Fixture City"},
        {"action": "search_company", "query": "Other Ward"},
        {"action": "finish", "status": "resolved", "area": "Other Ward"},
        {"action": "search_company", "query": "السرايا Fixture City"},
        {"action": "finish", "status": "resolved", "area": "Fixture City"},
        {"action": "finish", "status": "resolved", "area": "Civic Hall - السراي"}
        if resolve_specific
        else {
            "action": "finish",
            "status": "unresolved",
            "partial_area": "Fixture City",
            "unresolved_because": "conflicting_places",
        },
    )
    _, result, _, events = run(
        model,
        company=search,
        area_definition=area_definition,
        limits=GeographicLimits(model_attempts=10),
        sample_order=sample_order.model_copy(
            update={
                "original_address": "Fixture City, قرب السرايا, Main Street",
            }
        ),
    )
    assert result.route_id == ("CIVIC" if resolve_specific else None)
    assert result.status == ("resolved" if resolve_specific else "unresolved")
    assert "NOT a conflicting_places conflict" in events[1]["observation"]["error"]
    assert "different route" in events[3]["observation"]["error"]
    assert "different route" in events[5]["observation"]["error"]


def test_unseparated_bilingual_town_is_not_mistaken_for_a_specific_address_area():
    search = CompanySearch(
        [
            Area("Nabatieh النبطية", "El Nabatieh", "TOWN", "Town", "town"),
            Area("Serail - سراي", "El Nabatieh", "CIVIC", "Civic", "hall"),
        ]
    )
    hits = search.search("النبطية", context="النبطية، قرب السرايا، Main Street")
    assert {h.area.key: h.address_specific for h in hits} == {"town": False, "hall": True}
    assert search.search("النبطية")[0].match == "exact"


@pytest.mark.parametrize(
    ("same_catalogue_route", "same_applicable_route", "same_branch"),
    [(True, False, True), (False, True, True), (True, True, False)],
)
def test_specificity_guard_uses_the_orders_applicable_assignment(
    sample_order, same_catalogue_route, same_applicable_route, same_branch
):
    areas = [
        Area("Fixture City", "Fixture City", "NORMAL", "Town", "town"),
        Area(
            "Named Ward",
            "Fixture City",
            "NORMAL" if same_catalogue_route else "OTHER_NORMAL",
            "Ward",
            "ward",
        ),
    ]
    by_key = {area.key: area for area in areas}

    def area_definition(order, key):
        assert order.parcel_service == "bulky_heavy"
        return CompanyGeoArea(
            reference=key,
            name=by_key[key].label,
            assignments=(
                CompanyGeoAssignment(
                    branch_id="B1" if key == "town" or same_branch else "B2",
                    route_id="BULKY" if key == "town" or same_applicable_route else "OTHER_BULKY",
                ),
            ),
        )

    rejected = not (same_applicable_route and same_branch)
    _, result, _, events = run(
        Model(
            {"action": "search_company", "query": "Fixture City"},
            {"action": "finish", "status": "resolved", "area": "Fixture City"},
            {"action": "finish", "status": "resolved", "area": "Named Ward"},
        ),
        company=CompanySearch(areas),
        area_definition=area_definition,
        sample_order=sample_order.model_copy(
            update={
                "parcel_service": ParcelService.BULKY_HEAVY,
                "original_address": "Fixture City, Named Ward, fixture building",
            }
        ),
    )
    assert result.locality == ("Named Ward" if rejected else "Fixture City")
    assert result.route_id == ("OTHER_BULKY" if not same_applicable_route else "BULKY")
    assert result.branch_id == ("B1" if same_branch else "B2")
    assert ("observation" in events[1]) == rejected


def test_landmark_word_is_not_required_as_a_destination(sample_order):
    model = Model(
        {"action": "search_company", "query": "Kaslik"},
        {"action": "search_company", "query": "Palace Sweets"},
        {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
    )
    _, result, _, events = run(model, sample_order=sample_order)
    assert result.route_id == "R4"
    assert isinstance(events[1]["observation"]["results"], str)


def test_address_match_does_not_force_a_route_for_a_road_name_conflict(sample_order):
    model = Model(
        {"action": "search_company", "query": "Beirut"},
        {
            "action": "finish",
            "status": "unresolved",
            "partial_area": "Achrafiye - الاشرفية",
            "unresolved_because": "conflicting_places",
        },
    )
    _, result, _, events = run(
        model,
        sample_order=sample_order.model_copy(
            update={"original_address": "Achrafiye, rue Hazmiye, fixture building"}
        ),
    )
    matches = events[0]["observation"]["results"]
    assert {hit["route"] for hit in matches if hit["address_match"]} == {
        "R1",
        None,
    }
    assert result.status == "unresolved" and result.reasons == ("conflicting_evidence",)
    assert result.locality == "Achrafiye - الاشرفية" and result.route_id is None


@pytest.mark.parametrize(
    "address",
    [
        "Achrafiye, rue Broumana, Cedar workshop",
        "rue Broumana, Cedar workshop, Achrafiye",
        "Cedar workshop؛ شارع برمانا؛ الأشرفية",
        "شارع برمانا\nالأشرفية قرب Cedar workshop",
        "Achrafiye rue Broumana near Cedar workshop",
    ],
)
@pytest.mark.parametrize("parcel_service", [ParcelService.NORMAL, ParcelService.BULKY_HEAVY])
def test_google_verified_local_street_can_resolve_regardless_of_punctuation(
    sample_order, address, parcel_service
):
    async def places(query):
        return [
            {
                "reference": "google:place:local-workshop",
                "name": "Cedar workshop",
                "address": "Broumana Street, Achrafiye, Beirut, Lebanon",
                "areas": ["neighborhood: Achrafiye"],
            }
        ]

    def service_definition(order, key):
        return CompanyGeoArea(
            reference=key,
            name=ROUTES[key].label,
            assignments=(
                CompanyGeoAssignment(
                    branch_id="B",
                    route_id="BULKY" if order.parcel_service == ParcelService.BULKY_HEAVY else "R1",
                ),
            ),
        )

    _, result, _, events = run(
        Model(
            {"action": "search_company", "query": "Achrafiye"},
            {"action": "search_company", "query": "Broumana"},
            {"action": "google_place", "query": "Cedar workshop Broumana street Achrafiye"},
            {"action": "finish", "status": "resolved", "area": "Achrafiye - الاشرفية"},
        ),
        places=places,
        area_definition=service_definition,
        sample_order=sample_order.model_copy(
            update={
                "original_address": address,
                "parcel_service": parcel_service,
            }
        ),
    )
    assert result.status == "resolved"
    assert result.route_id == ("BULKY" if parcel_service == ParcelService.BULKY_HEAVY else "R1")
    assert {hit["route"] for hit in events[0]["observation"]["results"]} == {result.route_id}
    assert "google:place:local-workshop" in result.evidence_references
    assert "observation" not in events[-1]


@pytest.mark.parametrize("road", ["Roma", "John Rama", "Rama Other Town"])
def test_personal_or_similar_road_names_do_not_block_resolution(sample_order, road):
    areas = [
        Area("Fixture City", "Fixture City", "CITY", "Town", "town"),
        Area("Rama", "Other region", "OTHER", "Other", "other"),
    ]
    by_key = {area.key: area for area in areas}

    def area_definition(order, key):
        return CompanyGeoArea(
            reference=key,
            name=by_key[key].label,
            assignments=(CompanyGeoAssignment(branch_id="B", route_id=by_key[key].route_id),),
        )

    _, result, _, _ = run(
        Model(
            {"action": "search_company", "query": "Fixture City"},
            {"action": "finish", "status": "resolved", "area": "Fixture City"},
        ),
        company=CompanySearch(areas),
        area_definition=area_definition,
        sample_order=sample_order.model_copy(
            update={"original_address": f"Fixture City, rue {road}, fixture building"}
        ),
    )
    assert result.status == "resolved" and result.route_id == "CITY"


def test_road_name_does_not_override_applicable_service_assignment(sample_order):
    def bulky_area(order, key):
        return CompanyGeoArea(
            reference=key,
            name=ROUTES[key].label,
            assignments=(CompanyGeoAssignment(branch_id="B", route_id="BULKY_SHARED"),),
        )

    _, result, _, _ = run(
        Model(
            {"action": "search_company", "query": "Achrafiye"},
            {"action": "finish", "status": "resolved", "area": "Achrafiye - الاشرفية"},
        ),
        area_definition=bulky_area,
        sample_order=sample_order.model_copy(
            update={
                "parcel_service": ParcelService.BULKY_HEAVY,
                "original_address": "Achrafiye, rue Broumana, fixture building",
            }
        ),
    )
    assert result.status == "resolved" and result.route_id == "BULKY_SHARED"


@pytest.mark.parametrize("clarified", [False, True])
def test_a_street_alone_or_new_clarification_does_not_create_a_road_conflict(
    sample_order, clarified
):
    _, result, _, _ = run(
        Model(
            {"action": "search_company", "query": "Broumana"},
            {"action": "finish", "status": "resolved", "area": "Broumana - برمانا المتن"},
        ),
        sample_order=sample_order.model_copy(
            update={
                "original_address": "Achrafiye, rue Broumana" if clarified else "rue Broumana",
                "clarified_address": "Broumana, fixture building" if clarified else None,
            }
        ),
    )
    assert result.status == "resolved" and result.route_id == "R5"


def test_google_city_does_not_prevent_searching_the_specific_original_clue(sample_order):
    async def places(query):
        return [{"reference": "google:place:fixture", "areas": ["locality: Fixture City"]}]

    _, result, _, _ = run(
        Model(
            {"action": "google_place", "query": "Kaslik street"},
            {"action": "search_company", "query": "Kaslik"},
            {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
        ),
        places=places,
        sample_order=sample_order,
    )
    assert result.route_id == "R4"


def test_same_name_business_result_elsewhere_does_not_force_a_destination_conflict(sample_order):
    async def places(query):
        return [
            {
                "reference": "google:place:remote-fixture",
                "name": "Palace Sweets",
                "areas": ["locality: Other Town"],
            }
        ]

    _, result, _, events = run(
        Model(
            {"action": "search_company", "query": "Kaslik"},
            {"action": "google_place", "query": "Palace Sweets"},
            {"action": "search_company", "query": "Palace Sweets"},
            {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
        ),
        places=places,
        sample_order=sample_order.model_copy(
            update={"original_address": "Kaslik, near Palace Sweets, fixture building"}
        ),
    )
    assert result.status == "resolved" and result.route_id == "R4"
    assert "observation" not in events[-1]


@pytest.mark.parametrize("locality", ["Kaslik", None])
def test_google_locality_context_is_explicit_and_preserved_in_the_observation(
    sample_order, locality
):
    queries = []

    async def places(query):
        queries.append(query)
        return [{"reference": "google:place:shop", "name": "Local shop"}]

    _, result, _, events = run(
        Model(
            {"action": "google_place", "query": "Local shop", "locality": locality},
            {"action": "search_company", "query": "Kaslik"},
            {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
        ),
        places=places,
        sample_order=sample_order,
    )
    assert queries == ["Local shop, Kaslik" if locality else "Local shop"]
    observation = events[0]["observation"]
    assert observation["query"] == "Local shop"
    assert observation["locality_context"] == locality
    assert observation["places"] == [{"name": "Local shop"}]
    assert ("No locality context supplied" in observation["scope"]) == (locality is None)
    assert "google:place:shop" in result.evidence_references


@pytest.mark.parametrize("shared_service_route", [False, True])
def test_google_observation_compares_company_names_using_the_orders_service(
    sample_order, shared_service_route
):
    async def places(query):
        assert query == "Rue Broumana, Achrafiye"
        return [{"reference": "google:place:street", "name": "Local road"}]

    def service_definition(order, key):
        assert order.parcel_service == ParcelService.BULKY_HEAVY
        return CompanyGeoArea(
            reference=key,
            name=ROUTES[key].label,
            assignments=(
                CompanyGeoAssignment(
                    branch_id="B",
                    route_id="SHARED" if shared_service_route else ROUTES[key].route_id,
                ),
            ),
        )

    _, result, _, events = run(
        Model(
            {"action": "google_place", "query": "Rue Broumana", "locality": "Achrafiye"},
            {"action": "finish", "status": "resolved", "area": "Broumana - برمانا المتن"},
            {"action": "search_company", "query": "Broumana", "locality": "Achrafiye"},
            {"action": "finish", "status": "resolved", "area": "Achrafiye - الاشرفية"},
        ),
        places=places,
        area_definition=service_definition,
        sample_order=sample_order.model_copy(update={"parcel_service": ParcelService.BULKY_HEAVY}),
    )
    context = events[0]["observation"]["company_context"]
    assert context["query_name_matches"][0]["area"] == "Broumana - برمانا المتن"
    assert context["locality_name_matches"][0]["area"] == "Achrafiye - الاشرفية"
    assert context["query_name_matches"][0]["route"] == ("SHARED" if shared_service_route else "R5")
    assert context["locality_name_matches"][0]["route"] == (
        "SHARED" if shared_service_route else "R1"
    )
    assert "exact label returned by search_company" in events[1]["observation"]["error"]
    observation = events[2]["observation"]
    assert observation["locality_context"] == "Achrafiye"
    assert observation["locality_results"][0]["area"] == "Achrafiye - الاشرفية"
    assert result.locality == "Achrafiye - الاشرفية"


def test_oversized_google_context_can_be_corrected_without_using_lookup_budget(sample_order):
    queries, reports = [], []

    async def places(query):
        queries.append(query)
        return []

    _, result, _, events = run(
        Model(
            {"action": "google_place", "query": "q" * 190, "locality": "l" * 20},
            {"action": "google_place", "query": "Local shop", "locality": "Kaslik"},
            {"action": "search_company", "query": "Kaslik"},
            {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
        ),
        places=places,
        diagnostics=reports.append,
        sample_order=sample_order,
    )
    assert "200 characters" in events[0]["observation"]["error"]
    assert queries == ["Local shop, Kaslik"]
    assert reports[0]["evidence_lookups"] == 1
    assert result.status == "resolved"


def test_truncated_search_requests_a_qualifier_and_can_remain_unresolved(sample_order):
    search = CompanySearch(
        [Area(f"Jdaide {i} - جديدة منطقة {i}", "Fixture", f"R{i}", "Route", i) for i in range(30)]
    )
    model = Model(
        {"action": "search_company", "query": "جديدة"},
        {"action": "finish", "status": "unresolved", "unresolved_because": "same_name_unclear"},
    )
    _, result, _, events = run(
        model,
        company=search,
        area_definition=lambda order, key: CompanyGeoArea(
            reference=str(key), name=search.areas[key].label, assignments=()
        ),
        sample_order=sample_order,
    )
    observation = events[0]["observation"]
    assert len(observation["results"]) == 25 and observation["truncated"] is True
    assert "qualifier" in observation["hint"]
    assert result.reasons == ("ambiguous_destination",)


def test_disabled_google_cannot_dispatch_or_consume_evidence_budget(sample_order):
    reports = []
    request = GeoResolutionRequest(
        order=sample_order,
        country_context="LB",
        company_geography=SNAPSHOT,
    )
    model = Model(
        {"action": "google_place", "query": "Kaslik"},
        {"action": "search_company", "query": "Kaslik"},
        {"action": "finish", "status": "resolved", "area": "Jounieh Kaslik - جونيه كسليك"},
    )
    events = []
    resolver = ToolLoopResolver(
        model,
        None,
        SEARCH,
        definition,
        diagnostics=reports.append,
        trace=events.append,
    )
    result = asyncio.run(resolver.resolve_geography(request))
    assert result.route_id == "R4"
    assert "disabled" in events[0]["observation"]["error"]
    assert "disabled" in model.messages[0]["content"]
    assert reports[0]["evidence_lookups"] == reports[0]["evidence_http_requests"] == 0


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
