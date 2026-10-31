"""Deterministic execution checks, deliberately not live reasoning evidence."""

import asyncio
import json

import pytest

from wasel_core.domain.geographic_evidence import GeoEvidenceFinding, GeoEvidenceResult
from wasel_core.domain.geographic_resolution import (
    CompanyGeoArea,
    CompanyGeoAssignment,
    CompanyGeoSnapshot,
    GeoResolutionRequest,
)
from wasel_core.geography import GeographicLimits, GeographicResolver
from wasel_core.geography.execution import DependencyFailure, active_evaluation


@pytest.fixture
def geo_request(sample_order):
    return GeoResolutionRequest(
        order=sample_order,
        country_context="LB",
        company_geography=CompanyGeoSnapshot(
            source_references=("fixture:coverage",),
            scope_description="Invented test scope",
            coverage_complete=False,
            mapping_version="fixture-v1",
            areas=(
                CompanyGeoArea(
                    reference="fixture:area",
                    name="Fixture operational area",
                    aliases=("Fixture Area Alpha",),
                    assignments=(CompanyGeoAssignment(branch_id="B1", route_id="R1"),),
                ),
            ),
        ),
    )


def finish(**changes):
    conclusion = {
        "status": "resolved",
        "locality": "Fixture Area Alpha",
        "country_code": "LB",
        "branch_id": "B1",
        "route_id": "R1",
        "evidence_references": ["input:original_address", "fixture:area"],
        **changes,
    }
    return {"action": "finish", "conclusion": conclusion}


class Model:
    def __init__(self, *turns):
        self.turns = list(turns)
        self.messages = []
        self.contexts = []

    async def complete(self, messages, context):
        self.messages.append(json.loads(json.dumps(messages)))
        self.contexts.append(context)
        value = self.turns.pop(0)
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, str) else json.dumps(value)


class Evidence:
    def __init__(self, *, country="LB", invalid=False, fail=False):
        self.requests = []
        self.country = country
        self.invalid = invalid
        self.fail = fail

    async def lookup_evidence(self, geo_request):
        from datetime import UTC, datetime

        self.requests.append(geo_request)
        if self.fail:
            raise DependencyFailure("temporarily_unavailable", temporary=True)
        return GeoEvidenceResult(
            provider="test-only",
            input_fingerprint="0" * 64 if self.invalid else geo_request.fingerprint(),
            retrieved_at=datetime.now(UTC),
            status="completed",
            findings=(
                GeoEvidenceFinding(
                    reference="fixture:geographic-source",
                    label="Fixture Area Alpha",
                    locality="Fixture Area Alpha",
                    country_code=self.country,
                ),
            ),
        )


def run(geo_request, model, evidence=None, **kwargs):
    reports = []
    resolver = GeographicResolver(
        model, evidence or Evidence(), diagnostics=reports.append, **kwargs
    )
    result = asyncio.run(resolver.resolve_geography(geo_request))
    return result, reports


def test_resolve_preserves_input_minimizes_model_data_and_returns_existing_contract(geo_request):
    before = geo_request.model_dump_json()
    model = Model(finish())
    result, reports = run(geo_request, model)
    assert geo_request.accepts_result(result)
    assert geo_request.model_dump_json() == before
    assert result.status == "resolved"
    sent = json.loads(model.messages[0][1]["content"])
    assert set(sent) == {
        "original_address",
        "clarified_address",
        "map_link",
        "country_context",
        "company_geography",
        "available_evidence_references",
    }
    assert "input:original_address" in sent["available_evidence_references"]
    assert "fixture:area" in sent["available_evidence_references"]
    assert geo_request.order.customer_phone not in json.dumps(model.messages)
    assert reports[0]["model_attempts"] == 1
    assert not result.needs_operations_review
    assert active_evaluation.get() is None


def test_lookup_binding_and_private_diagnostics(geo_request):
    evidence = Evidence()
    model = Model(
        {"action": "lookup", "query": "Fixture Area Alpha"},
        finish(
            evidence_references=["fixture:geographic-source", "fixture:area"],
        ),
    )
    result, reports = run(geo_request, model, evidence)
    assert result.status == "resolved"
    assert evidence.requests[0].country_context == "LB"
    assert evidence.requests[0].result_limit == 5
    assert reports[0]["evidence_lookups"] == 1
    assert geo_request.order.original_address not in json.dumps(reports)


@pytest.mark.parametrize(
    "changes",
    [
        {"route_id": "invented"},
        {"country_code": "FR"},
        {"evidence_references": ["invented", "fixture:area"]},
        {"branch_id": "B2"},
        {"locality": None},
    ],
)
def test_invalid_conclusion_gets_one_bounded_correction(geo_request, changes):
    model = Model(finish(**changes), finish())
    result, reports = run(geo_request, model)
    assert result.status == "resolved"
    assert reports[0]["output_corrections"] == 1
    assert reports[0]["model_attempts"] == 2


@pytest.mark.parametrize("raw", ["not json", '{"action":"unknown"}', '{"action":"finish"}'])
def test_exhausted_unusable_output_returns_failed_lookup_error(geo_request, raw):
    result, reports = run(geo_request, Model(raw, raw))
    assert result.status == "failed"
    assert result.reasons == ("lookup_error",)
    assert reports[0]["output_corrections"] == 1
    assert geo_request.accepts_result(result)


def test_valid_uncertainty_is_not_corrected(geo_request):
    model = Model(finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"]))
    result, reports = run(geo_request, model)
    assert result.status == "unresolved"
    assert result.branch_id == "B1"
    assert reports[0]["output_corrections"] == 0
    assert not model.turns


def test_missing_mapping_preserves_locality_and_does_not_invent_assignments(geo_request):
    geo_request = GeoResolutionRequest(order=geo_request.order, country_context="LB")
    result, _ = run(
        geo_request,
        Model(
            finish(
                status="unresolved",
                branch_id=None,
                route_id=None,
                reasons=["missing_mapping"],
                evidence_references=["input:original_address"],
            )
        ),
    )
    assert result.locality == "Fixture Area Alpha"
    assert result.branch_id is None
    assert geo_request.accepts_result(result)


@pytest.mark.parametrize(
    "evidence", [Evidence(fail=True), Evidence(invalid=True), Evidence(country="FR")]
)
def test_optional_evidence_failure_preserves_independent_conclusion(geo_request, evidence):
    model = Model({"action": "lookup", "query": "Fixture Area Alpha"}, finish())
    result, _ = run(geo_request, model, evidence)
    assert result.status == "resolved"


def test_fabricated_replacement_link_is_rejected_before_fetch(geo_request):
    evidence = Evidence()
    result, _ = run(
        geo_request,
        Model(
            {"action": "lookup", "map_link": "https://www.google.com/maps/place/replacement"},
            finish(status="unresolved", route_id=None, reasons=["conflicting_evidence"]),
        ),
        evidence,
    )
    assert result.status == "unresolved"
    assert not evidence.requests


def test_model_call_cap_is_enforced_independently_of_connector(geo_request):
    model = Model("bad", finish())
    result, reports = run(geo_request, model, limits=GeographicLimits(model_attempts=1))
    assert result.status == "failed"
    assert reports[0]["model_attempts"] == 1
    assert len(model.turns) == 1


def test_evidence_call_cap_does_not_start_extra_lookup(geo_request):
    evidence = Evidence()
    model = Model({"action": "lookup", "query": "first"}, {"action": "lookup", "query": "second"})
    result, reports = run(geo_request, model, evidence, limits=GeographicLimits(evidence_lookups=1))
    assert result.status == "failed"
    assert len(evidence.requests) == 1
    assert reports[0]["evidence_lookups"] == 1


def test_duplicate_query_not_repeated_within_evaluation(geo_request):
    evidence = Evidence()
    lookup = {"action": "lookup", "query": "same"}
    result, _ = run(geo_request, Model(lookup, lookup, finish()), evidence)
    assert result.status == "resolved"
    assert len(evidence.requests) == 1


def test_supported_checkpoint_survives_later_optional_technical_failure(geo_request):
    partial = finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"])[
        "conclusion"
    ]
    model = Model(
        {"action": "lookup", "query": "more evidence", "conclusion": partial},
        DependencyFailure("temporarily_unavailable"),
    )
    result, _ = run(geo_request, model, Evidence(fail=True))
    assert result.status == "unresolved"
    assert result.locality == "Fixture Area Alpha"
    assert result.branch_id == "B1"


def test_invalid_output_after_checkpoint_preserves_partial_information_as_failed(geo_request):
    partial = finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"])[
        "conclusion"
    ]
    result, _ = run(
        geo_request,
        Model(
            {"action": "lookup", "query": "more", "conclusion": partial},
            "bad",
            "bad",
        ),
    )
    assert result.status == "failed"
    assert result.reasons == ("lookup_error",)
    assert result.locality == "Fixture Area Alpha"
    assert result.branch_id == "B1"


def test_total_deadline_cancels_model_without_background_work(geo_request):
    cancelled = []

    class Hanging:
        async def complete(self, messages, context):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

    result, reports = run(geo_request, Hanging(), limits=GeographicLimits(total_seconds=0.01))
    assert result.status == "failed"
    assert cancelled == [True]
    assert reports[0]["events"][-1]["code"] == "evaluation_timeout"


def test_caller_cancellation_propagates_and_resets_context(geo_request):
    async def scenario():
        started = asyncio.Event()

        class Hanging:
            async def complete(self, messages, context):
                started.set()
                await asyncio.Event().wait()

        resolver = GeographicResolver(Hanging(), Evidence())
        task = asyncio.create_task(resolver.resolve_geography(geo_request))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert active_evaluation.get() is None

    asyncio.run(scenario())


def test_programming_error_is_not_converted_to_geographic_failure(geo_request):
    with pytest.raises(RuntimeError, match="programming bug"):
        run(geo_request, Model(RuntimeError("programming bug")))


def test_expected_diagnostic_write_error_warns_but_keeps_valid_result(geo_request):
    def broken(report):
        raise OSError("secret-bearing-path")

    resolver = GeographicResolver(Model(finish()), Evidence(), diagnostics=broken)
    with pytest.warns(RuntimeWarning, match="geographic_diagnostic_write_failed") as warnings:
        result = asyncio.run(resolver.resolve_geography(geo_request))
    assert result.status == "resolved"
    assert "secret-bearing-path" not in str(warnings[0].message)


def test_concurrent_evaluations_have_separate_contexts_and_no_cross_run_cache(geo_request):
    class ContextModel:
        async def complete(self, messages, context):
            await asyncio.sleep(0)
            return json.dumps(
                {"action": "lookup", "query": "same"} if context.model_attempts == 1 else finish()
            )

    async def scenario():
        evidence = Evidence()
        reports = []
        resolver = GeographicResolver(ContextModel(), evidence, diagnostics=reports.append)
        results = await asyncio.gather(*(resolver.resolve_geography(geo_request) for _ in range(2)))
        assert all(r.status == "resolved" for r in results)
        assert len(evidence.requests) == 2
        assert len({r["evaluation_reference"] for r in reports}) == 2
        assert all(r["model_attempts"] == 2 for r in reports)

    asyncio.run(scenario())


def test_source_attribution_is_separate_from_result_and_routine_diagnostics(geo_request):
    class SourceModel(Model):
        async def complete(self, messages, context):
            context.source_attributions["fixture:source"] = {
                "provider": "Google Maps",
                "url": "https://maps.google.com/?cid=123",
                "reference": "fixture:source",
            }
            return await super().complete(messages, context)

    sources = []
    result, reports = run(geo_request, SourceModel(finish()), attribution=sources.append)
    assert result.status == "resolved"
    assert sources[0]["sources"][0]["url"] == "https://maps.google.com/?cid=123"
    assert "cid=123" not in json.dumps(reports)
    assert not hasattr(result, "sources")


def test_evidence_research_adds_company_context_and_validates_result(geo_request):
    extra = CompanyGeoArea(
        reference="fixture:more-specific",
        name="Fixture Area Alpha",
        assignments=(CompanyGeoAssignment(branch_id="B2", route_id="R2"),),
    )
    seen = []

    def search(request, findings):
        seen.append(findings[0].reference)
        return request.company_geography.model_copy(
            update={"areas": (*request.company_geography.areas, extra)}
        )

    model = Model(
        {"action": "lookup", "query": "Fixture Area Alpha"},
        finish(
            branch_id="B2",
            route_id="R2",
            evidence_references=["fixture:geographic-source", "fixture:more-specific"],
        ),
    )
    resolver = GeographicResolver(model, Evidence())
    result, snapshot = asyncio.run(resolver.resolve_with_context(geo_request, search))
    assert seen == ["fixture:geographic-source"]
    assert not geo_request.accepts_result(result)
    enriched = geo_request.model_copy(update={"company_geography": snapshot})
    assert enriched.accepts_result(result)
    assert result.status == "resolved"
    assert "fixture:more-specific" in model.messages[1][-1]["content"]


def test_failed_evidence_never_produces_new_candidates(geo_request):
    seen = []
    model = Model({"action": "lookup", "query": "Fixture Area Alpha"}, finish())
    resolver = GeographicResolver(model, Evidence(fail=True))
    result, snapshot = asyncio.run(
        resolver.resolve_with_context(geo_request, lambda *args: seen.append(args))
    )
    assert seen == []
    assert snapshot == geo_request.company_geography
    assert geo_request.accepts_result(result)


def test_trace_shows_actions_evidence_and_result_without_changing_decision(geo_request):
    events = []
    model = Model(
        {"action": "lookup", "query": "Fixture Area Alpha"},
        finish(evidence_references=["fixture:geographic-source", "fixture:area"]),
    )
    resolver = GeographicResolver(model, Evidence(), trace=events.append)
    result = asyncio.run(resolver.resolve_geography(geo_request))
    assert geo_request.accepts_result(result)
    assert [event["kind"] for event in events] == [
        "started",
        "model_action",
        "evidence_result",
        "model_action",
        "finished",
    ]
    evidence = events[2]
    assert evidence["request"]["query"] == "Fixture Area Alpha"
    assert evidence["status"] == "completed"
    assert evidence["findings"][0]["label"] == "Fixture Area Alpha"
    assert events[-1]["result"]["status"] == "resolved"


def test_trace_shows_empty_google_result_and_sink_failure_is_nonblocking(geo_request):
    events = []
    model = Model({"action": "lookup", "query": "Fixture Area Alpha"}, finish())
    resolver = GeographicResolver(model, Evidence(fail=True), trace=events.append)
    result = asyncio.run(resolver.resolve_geography(geo_request))
    lookup = next(event for event in events if event["kind"] == "evidence_result")
    assert lookup["reason"] == "temporarily_unavailable" and lookup["findings"] == []
    assert geo_request.accepts_result(result)

    def broken(_):
        raise RuntimeError("trace sink unavailable")

    resolver = GeographicResolver(Model(finish()), Evidence(), trace=broken)
    assert geo_request.accepts_result(asyncio.run(resolver.resolve_geography(geo_request)))


def test_clue_gate_searches_full_location_context_and_omits_floor(geo_request):
    order = geo_request.order.model_copy(
        update={"original_address": "Broad City, Specific Place, Cedar Street, floor 3"}
    )
    request = geo_request.model_copy(update={"order": order})
    evidence = Evidence(fail=True)
    trace = []
    clues = [
        {"text": "Broad City", "source": "original_address", "kind": "broad_area"},
        {"text": "Specific Place", "source": "original_address", "kind": "specific_area"},
        {"text": "Cedar Street", "source": "original_address", "kind": "street"},
        {"text": "floor 3", "source": "original_address", "kind": "other"},
    ]
    model = Model(
        {"action": "clues", "clues": clues},
        {"action": "lookup", "query": "Broad City, Specific Place, Cedar Street"},
        finish(),
        finish(),
    )
    resolver = GeographicResolver(model, evidence, trace=trace.append)
    result, snapshot = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",), ()]),
        )
    )
    assert "Broad City, Specific Place, Cedar Street" in evidence.requests[0].query
    assert "floor" not in evidence.requests[0].query
    assert result.status == "unresolved" and result.route_id is None
    assert request.model_copy(update={"company_geography": snapshot}).accepts_result(result)
    assert any(e["kind"] == "address_clues" for e in trace)


@pytest.mark.parametrize(
    ("relationship", "citation", "expected"),
    [
        ("broader_context", "fixture:geographic-source", "resolved"),
        ("same_area", "fixture:geographic-source", "resolved"),
        ("conflict", "fixture:geographic-source", "unresolved"),
        ("uncertain", "fixture:geographic-source", "unresolved"),
        ("broader_context", "input:original_address", "unresolved"),
    ],
)
def test_gate_requires_evidence_for_relationship_to_different_area(
    geo_request, relationship, citation, expected
):
    order = geo_request.order.model_copy(update={"original_address": "Broad City, Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    clues = [
        {"text": "Broad City", "source": "original_address", "kind": "specific_area"},
        {"text": "Specific Place", "source": "original_address", "kind": "specific_area"},
    ]
    result_action = finish(
        evidence_references=["input:original_address", "fixture:area", "fixture:geographic-source"]
    )
    result_action["clue_relationships"] = [
        {"clue_index": 0, "relationship": relationship, "evidence_references": [citation]}
    ]
    events = []
    resolver = GeographicResolver(
        Model(
            {"action": "clues", "clues": clues},
            {"action": "lookup", "query": "Broad City, Specific Place"},
            result_action,
        ),
        Evidence(),
        trace=events.append,
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [(), ("fixture:area",)]),
        )
    )
    assert result.status == expected
    if expected == "resolved":
        assert (result.branch_id, result.route_id) == ("B1", "R1")
    gate = next(event for event in events if event["kind"] == "clue_relationship_gate")
    assert gate["clues"][0]["clue"]["text"] == "Broad City"
    assert gate["clues"][1]["decision"] == "direct_candidate"


def test_unresolved_model_result_preserves_supported_partial_assignment(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    clues = [{"text": "Specific Place", "source": "original_address", "kind": "specific_area"}]
    partial = finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"])
    resolver = GeographicResolver(Model({"action": "clues", "clues": clues}, partial), Evidence())
    result, snapshot = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",)]),
        )
    )
    assert result.status == "unresolved"
    assert (result.locality, result.branch_id, result.route_id) == (
        "Fixture Area Alpha",
        "B1",
        None,
    )
    assert request.model_copy(update={"company_geography": snapshot}).accepts_result(result)


def test_candidate_followups_use_company_name_and_all_location_context(geo_request):
    other = CompanyGeoArea(
        reference="fixture:other",
        name="Other Place",
        assignments=(CompanyGeoAssignment(branch_id="B2", route_id="R2"),),
    )
    snapshot = geo_request.company_geography.model_copy(
        update={"areas": (*geo_request.company_geography.areas, other)}
    )
    order = geo_request.order.model_copy(
        update={"original_address": "Broad City, Specific Place, floor 3"}
    )
    request = geo_request.model_copy(update={"order": order, "company_geography": snapshot})
    clues = [
        {"text": "Broad City", "source": "original_address", "kind": "broad_area"},
        {"text": "Specific Place", "source": "original_address", "kind": "specific_area"},
        {"text": "floor 3", "source": "original_address", "kind": "other"},
    ]
    followup = {"action": "lookup", "query": "candidate", "candidate_reference": "fixture:area"}
    comparison = finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"])
    comparison["candidate_assessments"] = [
        {
            "candidate_reference": "fixture:area",
            "assessment": "supports",
            "explanation": "Matches the named place",
            "evidence_references": ["input:original_address"],
        },
        {
            "candidate_reference": "fixture:other",
            "assessment": "uncertain",
            "explanation": "Insufficient evidence",
            "evidence_references": [],
        },
    ]
    events = []
    evidence = Evidence()
    resolver = GeographicResolver(
        Model(
            {"action": "clues", "clues": clues},
            {"action": "lookup", "query": "Broad City, Specific Place"},
            followup,
            comparison,
        ),
        evidence,
        trace=events.append,
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [(), ()]),
        )
    )
    assert result.status == "unresolved"
    assert len(evidence.requests) == 2
    assert "Broad City, Specific Place" in evidence.requests[0].query
    assert "Fixture operational area" in evidence.requests[1].query
    assert "Broad City, Specific Place" in evidence.requests[1].query
    assert "floor" not in evidence.requests[1].query
    lookup_events = [e for e in events if e["kind"] == "evidence_result"]
    assert lookup_events[-1]["candidate_reference"] == "fixture:area"
    assessments = next(e for e in events if e["kind"] == "candidate_comparison")
    assert len(assessments["assessments"]) == 2


def test_candidate_lookup_rejects_unknown_company_reference(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    clues = [{"text": "Specific Place", "source": "original_address", "kind": "specific_area"}]
    bad = {"action": "lookup", "query": "candidate", "candidate_reference": "invented"}
    evidence = Evidence()
    events = []
    resolver = GeographicResolver(
        Model({"action": "clues", "clues": clues}, bad, bad), evidence, trace=events.append
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",)]),
        )
    )
    assert result.status == "failed"
    assert evidence.requests == []
    assert any(e.get("code") == "invalid_model_output:invalid_candidate_lookup" for e in events)


def test_duplicate_candidate_lookup_is_not_sent_twice(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    clues = [{"text": "Specific Place", "source": "original_address", "kind": "specific_area"}]
    followup = {"action": "lookup", "query": "candidate", "candidate_reference": "fixture:area"}
    evidence = Evidence()
    events = []
    resolver = GeographicResolver(
        Model({"action": "clues", "clues": clues}, followup, followup, followup),
        evidence,
        trace=events.append,
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",)]),
        )
    )
    assert result.status == "failed"
    assert len(evidence.requests) == 1
    assert any(
        e.get("code") == "invalid_model_output:duplicate_lookup_within_evaluation" for e in events
    )


def test_failed_candidate_lookup_can_remain_unresolved(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    clues = [{"text": "Specific Place", "source": "original_address", "kind": "specific_area"}]
    followup = {"action": "lookup", "query": "candidate", "candidate_reference": "fixture:area"}
    partial = finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"])
    evidence = Evidence(fail=True)
    resolver = GeographicResolver(
        Model({"action": "clues", "clues": clues}, followup, partial), evidence
    )
    result, snapshot = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",)]),
        )
    )
    assert result.status == "unresolved"
    assert request.model_copy(update={"company_geography": snapshot}).accepts_result(result)
    assert len(evidence.requests) == 1


def test_uncertain_candidate_is_investigated_before_finishing(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    clues = [{"text": "Specific Place", "source": "original_address", "kind": "specific_area"}]
    partial = finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"])
    partial["candidate_assessments"] = [
        {
            "candidate_reference": "fixture:area",
            "assessment": "uncertain",
            "explanation": "Need location evidence",
            "evidence_references": [],
        }
    ]
    evidence, events = Evidence(), []
    resolver = GeographicResolver(
        Model({"action": "clues", "clues": clues}, partial, partial), evidence, trace=events.append
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",)]),
        )
    )
    assert result.status == "unresolved"
    assert len(evidence.requests) == 1
    assert "Specific Place" in evidence.requests[0].query
    assert "Fixture operational area" in evidence.requests[0].query
    assert any(e["kind"] == "candidate_followup_requested" for e in events)


def test_selected_candidate_assessed_as_contradicting_is_not_resolved(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    clues = [{"text": "Specific Place", "source": "original_address", "kind": "specific_area"}]
    result_action = finish()
    result_action["candidate_assessments"] = [
        {
            "candidate_reference": "fixture:area",
            "assessment": "contradicts",
            "explanation": "The candidate conflicts with the address",
            "evidence_references": ["input:original_address"],
        }
    ]
    resolver = GeographicResolver(
        Model({"action": "clues", "clues": clues}, result_action, result_action), Evidence()
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",)]),
        )
    )
    assert result.status == "unresolved"
    assert result.route_id is None


def test_optional_followup_failure_preserves_validated_partial_result(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    clues = [{"text": "Specific Place", "source": "original_address", "kind": "specific_area"}]
    partial = finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"])
    partial["candidate_assessments"] = [
        {
            "candidate_reference": "fixture:area",
            "assessment": "uncertain",
            "explanation": "Needs more evidence",
            "evidence_references": [],
        }
    ]
    resolver = GeographicResolver(
        Model({"action": "clues", "clues": clues}, partial, DependencyFailure("model_timeout")),
        Evidence(),
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",)]),
        )
    )
    assert result.status == "unresolved"
    assert result.locality == "Fixture Area Alpha" and result.branch_id == "B1"
    assert result.route_id is None


def test_model_can_request_distinct_company_candidates(geo_request):
    other = CompanyGeoArea(
        reference="fixture:other",
        name="Other Place",
        assignments=(CompanyGeoAssignment(branch_id="B2", route_id="R2"),),
    )
    snapshot = geo_request.company_geography.model_copy(
        update={"areas": (*geo_request.company_geography.areas, other)}
    )
    order = geo_request.order.model_copy(update={"original_address": "Specific Place, Broad City"})
    request = geo_request.model_copy(update={"order": order, "company_geography": snapshot})
    clues = [
        {"text": "Specific Place", "source": "original_address", "kind": "specific_area"},
        {"text": "Broad City", "source": "original_address", "kind": "broad_area"},
    ]
    first = {"action": "lookup", "query": "candidate", "candidate_reference": "fixture:area"}
    second = {"action": "lookup", "query": "candidate", "candidate_reference": "fixture:other"}
    partial = finish(status="unresolved", route_id=None, reasons=["ambiguous_destination"])
    evidence, events = Evidence(), []
    resolver = GeographicResolver(
        Model({"action": "clues", "clues": clues}, first, second, partial),
        evidence,
        trace=events.append,
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",), ()]),
        )
    )
    assert result.status == "unresolved"
    assert len(evidence.requests) == 2
    assert "Fixture operational area" in evidence.requests[0].query
    assert "Other Place" in evidence.requests[1].query
    assert [e["candidate_reference"] for e in events if e["kind"] == "evidence_result"] == [
        "fixture:area",
        "fixture:other",
    ]


def test_citing_a_different_area_does_not_make_it_the_selected_area(geo_request):
    other = CompanyGeoArea(
        reference="fixture:other",
        name="Other Area",
        assignments=(CompanyGeoAssignment(branch_id="B2", route_id="R2"),),
    )
    snapshot = geo_request.company_geography.model_copy(
        update={"areas": (*geo_request.company_geography.areas, other)}
    )
    order = geo_request.order.model_copy(update={"original_address": "First Area, Other Area"})
    request = geo_request.model_copy(update={"order": order, "company_geography": snapshot})
    clues = [
        {"text": "First Area", "source": "original_address", "kind": "specific_area"},
        {"text": "Other Area", "source": "original_address", "kind": "specific_area"},
    ]
    proposed = finish(
        evidence_references=["input:original_address", "fixture:area", "fixture:other"]
    )
    resolver = GeographicResolver(
        Model({"action": "clues", "clues": clues}, proposed, proposed), Evidence()
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (
                req.company_geography,
                [("fixture:area",), ("fixture:other",)],
            ),
        )
    )
    assert result.status == "unresolved"


def test_resolved_area_fills_single_complete_cited_assignment(geo_request):
    result, _ = run(geo_request, Model(finish(branch_id=None, route_id=None)))
    assert result.status == "resolved"
    assert (result.branch_id, result.route_id) == ("B1", "R1")
    assert geo_request.accepts_result(result)


def test_resolved_area_does_not_guess_between_multiple_assignments(geo_request):
    area = geo_request.company_geography.areas[0].model_copy(
        update={
            "assignments": (
                CompanyGeoAssignment(branch_id="B1", route_id="R1"),
                CompanyGeoAssignment(branch_id="B2", route_id="R2"),
            )
        }
    )
    snapshot = geo_request.company_geography.model_copy(update={"areas": (area,)})
    request = geo_request.model_copy(update={"company_geography": snapshot})
    result, _ = run(
        request,
        Model(
            finish(branch_id=None, route_id=None),
            finish(
                status="unresolved",
                branch_id=None,
                route_id=None,
                reasons=["ambiguous_destination"],
            ),
        ),
    )
    assert result.status == "unresolved"
    assert result.branch_id is None and result.route_id is None


def test_clue_extraction_rejects_words_not_in_the_address(geo_request):
    wrong = {
        "action": "clues",
        "clues": [
            {"text": "Invented Place", "source": "original_address", "kind": "specific_area"}
        ],
    }
    resolver = GeographicResolver(Model(wrong, wrong), Evidence())
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            geo_request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, clues: (req.company_geography, []),
        )
    )
    assert result.status == "failed"
    assert result.route_id is None


def test_floor_misclassified_as_geographic_is_rejected(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Broad City, floor 3"})
    request = geo_request.model_copy(update={"order": order})
    invalid = {
        "action": "clues",
        "clues": [
            {"text": "Broad City, floor 3", "source": "original_address", "kind": "landmark"}
        ],
    }
    evidence = Evidence()
    resolver = GeographicResolver(Model(invalid, invalid), evidence)
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, clues: (req.company_geography, []),
        )
    )
    assert result.status == "failed" and not evidence.requests


def test_identical_repeated_actions_are_normalized_without_accepting_conflicts():
    from pydantic import ValidationError

    from wasel_core.geography.resolver import parse_reasoning_turn

    first = {"action": "lookup", "query": "Specific Place"}
    identical = json.dumps(first) + "\n" + json.dumps(first)
    parsed, normalized = parse_reasoning_turn(identical)
    assert normalized and parsed.query == "Specific Place"
    for bad in (identical + " trailing", json.dumps(first) + json.dumps(finish())):
        with pytest.raises(ValidationError):
            parse_reasoning_turn(bad)


def test_initial_clues_survive_premature_actions_without_executing_them(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    request = geo_request.model_copy(update={"order": order})
    first = {
        "action": "clues",
        "clues": [
            {"text": "Specific Place", "source": "original_address", "kind": "specific_area"}
        ],
    }
    premature = {"action": "lookup", "query": "Imaginary place"}
    raw = "\n".join(json.dumps(item) for item in (first, premature, finish()))
    trace = []
    evidence = Evidence()
    resolver = GeographicResolver(
        Model(raw, {"action": "lookup", "query": "Specific Place"}, finish()),
        evidence,
        trace=trace.append,
    )
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [()]),
        )
    )
    assert len(evidence.requests) == 1
    assert "Specific Place" in evidence.requests[0].query
    assert "Imaginary" not in evidence.requests[0].query
    assert result.status == "unresolved"
    assert any(event["kind"] == "discarded_premature_actions" for event in trace)


def test_premature_action_normalization_stays_scoped_to_valid_initial_sequence():
    from pydantic import ValidationError

    from wasel_core.geography.resolver import parse_reasoning_turn

    clue = {"action": "clues", "clues": []}
    other_clue = {
        "action": "clues",
        "clues": [{"text": "x", "source": "original_address", "kind": "other"}],
    }
    lookup = {"action": "lookup", "query": "Example"}
    for objects, initial in [
        ([clue, lookup], False),
        ([clue, other_clue], True),
        ([clue, finish()], True),
        ([clue, lookup, {"action": "finish"}], True),
    ]:
        with pytest.raises(ValidationError):
            parse_reasoning_turn(
                "\n".join(json.dumps(obj) for obj in objects), allow_initial_clue_prefix=initial
            )


@pytest.mark.parametrize(
    ("source", "excerpt"),
    [
        ("Broad City floor 3", "3"),
        ("Broad City 3rd floor", "3rd"),
        ("طرابلس الطابق الثالث", "الثالث"),
        ("Broad City étage 3", "3"),
    ],
)
def test_floor_substrings_are_not_allowed_as_geographic_clues(source, excerpt):
    from wasel_core.geography.resolver import overlaps_floor_detail

    assert overlaps_floor_detail(source, excerpt)


def test_excessive_area_clues_fail_safely_without_running_search(geo_request):
    item = {"text": "Fixture", "source": "original_address", "kind": "specific_area"}
    turn = {"action": "clues", "clues": [item] * 9}
    evidence = Evidence()
    searches = []
    resolver = GeographicResolver(Model(turn, turn), evidence)
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            geo_request,
            lambda req, findings: req.company_geography,
            clue_search=lambda req, clues: searches.append(clues),
        )
    )
    assert result.status == "failed"
    assert not searches and not evidence.requests


def test_company_first_does_not_force_lookup_for_new_specific_candidate(geo_request):
    order = geo_request.order.model_copy(update={"original_address": "Specific Place"})
    clues = {
        "action": "clues",
        "clues": [
            {
                "text": "Specific Place",
                "source": "original_address",
                "kind": "specific_area",
                "search_variants": ["Specific Plase"],
            }
        ],
    }
    evidence = Evidence()
    resolver = GeographicResolver(Model(clues, finish()), evidence)
    result, _ = asyncio.run(
        resolver.resolve_with_context(
            geo_request.model_copy(update={"order": order}),
            lambda req, findings: req.company_geography,
            clue_search=lambda req, items: (req.company_geography, [("fixture:area",)]),
        )
    )
    assert result.status == "resolved"
    assert not evidence.requests
