"""Partial address/evidence boundaries; scripted reasoning is not live accuracy."""

import asyncio
import json

import pytest
from pydantic import ValidationError

from wasel_core.domain.address_assessment import AddressAssessmentRequest, AddressAssessmentResult
from wasel_core.domain.geographic_evidence import GeoEvidenceResult
from wasel_core.domain.records import utc_now
from wasel_core.geography.address_assessor import AddressAssessor
from wasel_core.geography.execution import DependencyFailure, GeographicLimits, UsageAllowance


def lookup():
    return {"action": "lookup", "query": "Fixture Tower Test City"}


def finish(status="sufficient", **kwargs):
    return {
        "action": "finish",
        "conclusion": {"status": status, "evidence_references": ["test:place:1"], **kwargs},
    }


class Evidence:
    def __init__(self, *, fail=False, country="LB"):
        self.requests = []
        self.fail, self.country = fail, country

    async def lookup_evidence(self, request):
        self.requests.append(request)
        if self.fail:
            raise DependencyFailure("provider_unavailable")
        return GeoEvidenceResult(
            provider="synthetic",
            input_fingerprint=request.fingerprint(),
            retrieved_at=utc_now(),
            status="completed",
            findings=tuple(
                {
                    "reference": f"test:place:{i}",
                    "label": f"Fixture Tower {i}",
                    "country_code": self.country,
                }
                for i in (1, 2)
            ),
        )


class Model:
    def __init__(self, turns):
        self.turns, self.inputs = iter(turns), []

    async def complete(self, messages, context):
        self.inputs.append(json.loads(messages[1]["content"]))
        value = next(self.turns)
        return value if isinstance(value, str) else json.dumps(value)


def run_case(turns, evidence=None, request=None):
    evidence = evidence or Evidence()
    model = Model(turns)
    request = request or AddressAssessmentRequest(
        original_address="Fixture Tower", country_context="LB"
    )
    reports = []
    assessor = AddressAssessor(
        model,
        evidence,
        limits=GeographicLimits(),
        allowance=UsageAllowance(),
        diagnostics=reports.append,
    )
    return asyncio.run(assessor.assess_address(request)), request, model, evidence, reports


def test_partial_assessment_needs_no_order_or_routing_fields():
    result, request, model, evidence, reports = run_case([lookup(), finish()])
    assert result.status == "sufficient" and result.matches_request(request)
    assert len(evidence.requests) == 1 and evidence.requests[0].country_context == "LB"
    assert "order" not in model.inputs[0] and "weight_kg" not in model.inputs[0]
    assert not {"route_id", "branch_id", "confirmed"}.intersection(result.model_dump())
    assert request.original_address not in json.dumps(reports)


def test_ambiguity_preserves_grounded_choices():
    options = [{"reference": f"test:place:{i}", "label": f"Fixture Tower {i}"} for i in (1, 2)]
    result, *_ = run_case(
        [lookup(), finish("ambiguous", question_kind="place_choice", options=options)]
    )
    assert result.status == "ambiguous" and len(result.options) == 2


@pytest.mark.parametrize("mode", ["no_lookup", "invented_reference", "invented_option"])
def test_unsupported_sufficiency_or_options_fail_closed(mode):
    if mode == "no_lookup":
        turns = [finish(), finish()]
    elif mode == "invented_reference":
        bad = finish(evidence_references=["invented"])
        turns = [lookup(), bad, bad]
    else:
        bad = finish(
            "ambiguous",
            question_kind="place_choice",
            options=[
                {"reference": "invented1", "label": "Unverified 1"},
                {"reference": "invented2", "label": "Unverified 2"},
            ],
        )
        turns = [lookup(), bad, bad]
    result, *_ = run_case(turns)
    assert result.status == "unavailable" and not result.evidence_references


@pytest.mark.parametrize("evidence", [Evidence(fail=True), Evidence(country="US")])
def test_failed_or_wrong_country_evidence_does_not_label_address_invalid(evidence):
    result, *_ = run_case([lookup(), finish("needs_detail", question_kind="city")], evidence)
    assert result.status == "unavailable" and result.question_kind == "none"


def test_result_binding_changes_with_address_country_map_and_observation():
    result, request, *_ = run_case([lookup(), finish()])
    for update in (
        {"clarified_address": "Other district"},
        {"country_context": "US"},
        {"map_link": "https://maps.google.com/?q=1,2"},
        {"observations": ({"message_id": "m2", "excerpt": "New district"},)},
    ):
        changed = AddressAssessmentRequest.model_validate(request.model_dump() | update)
        assert not result.matches_request(changed)


def test_partial_contract_rejects_fabricated_order_and_route_outputs():
    with pytest.raises(ValidationError):
        AddressAssessmentRequest.model_validate({"order": {}, "country_context": "LB"})
    with pytest.raises(ValidationError):
        AddressAssessmentResult.model_validate(
            {
                "status": "sufficient",
                "input_fingerprint": "a" * 64,
                "evaluated_at": utc_now(),
                "route_id": "invented",
            }
        )


def test_single_candidate_confirmation_must_quote_its_finding():
    result, *_ = run_case(
        [
            lookup(),
            finish(
                "needs_detail",
                question_kind="confirm_place",
                options=[{"reference": "test:place:1", "label": "Fixture Tower 1"}],
            ),
        ]
    )
    assert result.question_kind == "confirm_place"
    bad = finish(
        "needs_detail",
        question_kind="confirm_place",
        options=[{"reference": "test:place:1", "label": "Invented place name"}],
    )
    result, *_ = run_case([lookup(), bad, bad])
    assert result.status == "unavailable"


def test_model_cannot_replace_supplied_map_link():
    bad = {"action": "lookup", "map_link": "https://maps.google.com/?q=1,2"}
    result, _, _, evidence, _ = run_case([bad, bad])
    assert result.status == "unavailable" and not evidence.requests


def test_assessor_rejects_complete_order_before_sending_identity_fields(sample_order):
    model, evidence = Model([]), Evidence()
    assessor = AddressAssessor(
        model, evidence, limits=GeographicLimits(), allowance=UsageAllowance()
    )
    with pytest.raises(ValidationError):
        asyncio.run(assessor.assess_address(sample_order))
    assert not model.inputs and not evidence.requests


def test_identical_repeated_action_objects_dispatch_only_once():
    repeated_lookup = json.dumps(lookup()) + "\n\n" + json.dumps(lookup())
    repeated_finish = json.dumps(finish()) + "\n\n" + json.dumps(finish())
    result, _, _, evidence, _ = run_case([repeated_lookup, repeated_finish])
    assert result.status == "sufficient"
    assert len(evidence.requests) == 1


def test_conflicting_repeated_actions_are_never_selected_arbitrarily():
    conflict = (
        json.dumps(lookup()) + "\n" + json.dumps({"action": "lookup", "query": "Other place"})
    )
    result, _, _, evidence, _ = run_case([conflict, conflict])
    assert result.status == "unavailable" and not evidence.requests


def test_inconsistent_sufficient_question_gets_precise_content_free_correction():
    option = {"reference": "test:place:1", "label": "Fixture Tower 1"}
    result, _, model, _, reports = run_case(
        [
            lookup(),
            finish("sufficient", question_kind="confirm_place", options=[option]),
            finish("ambiguous", question_kind="confirm_place", options=[option]),
        ]
    )
    assert result.status == "ambiguous"
    assert len(model.inputs) == 3
    corrections = [e for e in reports[0]["events"] if e["kind"] == "output_correction"]
    assert corrections == [
        {"kind": "output_correction", "code": "conclusion:no_question_for_outcome"}
    ]


def test_place_information_is_copied_from_known_findings_not_model_text():
    result, *_ = run_case([lookup(), finish("needs_detail", question_kind="location_detail")])
    assert result.place_information[0].reference == "test:place:1"
    assert result.place_information[0].description == "Fixture Tower 1"
    bad = finish(
        "needs_detail",
        question_kind="location_detail",
        place_information=[{"reference": "test:place:1", "description": "Invented street"}],
    )
    result, *_ = run_case([lookup(), bad, bad])
    assert result.status == "unavailable" and not result.place_information


@pytest.mark.parametrize("dialogue", ["place_question", "cannot_identify"])
def test_place_dialogue_cannot_grant_destination_sufficiency(dialogue):
    request = AddressAssessmentRequest(
        original_address="Fixture Tower", country_context="LB", dialogue_kind=dialogue
    )
    result, *_ = run_case([lookup(), finish(), finish()], request=request)
    assert result.status == "unavailable"
    assert not result.place_information


def test_dialogue_kind_is_part_of_exact_request_binding():
    result, request, *_ = run_case([lookup(), finish()])
    assert not result.matches_request(
        request.model_copy(update={"dialogue_kind": "place_question"})
    )
