"""CR-4b step 1: an unfinished order conversation saves and resumes (drafts). No model calls."""

import json

import pytest
from test_semantic_intake import report
from test_single_order_intake import FIELDS, apply, proposed, ready, run
from test_single_order_intake import flow as fresh_flow

flow = fresh_flow
other = fresh_flow


def partial(flow):
    """The merchant has given the name and phone so far."""
    raw = flow.raw["order"]
    turn = flow.begin_turn("m1", f"{raw['customer_name']}, {raw['customer_phone']}")
    proposal = proposed(
        flow,
        changes=[(k, raw[k], "addition") for k in ("customer_name", "customer_phone")],
        intent="continue",
    )
    run(flow.apply(proposal, turn=turn))


def test_a_saved_order_resumes_exactly_and_can_finish(flow, other):
    assert other is not flow and other.intake is not flow.intake
    assert other.intake.details == {}
    partial(flow)
    saved = json.loads(json.dumps(flow.save()))  # survives JSON storage
    other.load(saved)
    assert other.intake.details == flow.intake.details
    assert other.intake.evidence == flow.intake.evidence
    assert other.intake.transcript == flow.intake.transcript
    assert other.intake.revision == flow.intake.revision
    assert other.turn == flow.turn
    assert other.intake.snapshot() == flow.intake.snapshot()
    # The resumed conversation carries on to a complete, checked order.
    raw = other.raw["order"]
    rest = [k for k in FIELDS if raw.get(k) is not None and k not in other.intake.details]
    turn = other.begin_turn("m2", json.dumps({k: raw[k] for k in rest}))
    proposal = proposed(
        other,
        changes=[(k, raw[k], "addition") for k in rest],
        intent="finished",
        quality="adequate",
    )
    run(other.apply(proposal, turn=turn))
    assert other.review() and other.review().summary


def test_open_review_findings_survive_a_save(flow, other):
    calls = []

    async def audit(request):
        calls.append(request)
        return report(request, "fragile")

    flow.semantic_reviewer = audit
    ready(flow)
    apply(flow, text="perfect")
    assert flow.semantic_hold
    other.load(json.loads(json.dumps(flow.save())))
    assert other.semantic_hold and other.semantic_findings == {"fragile"}
    assert other.semantic_audits == flow.semantic_audits


def test_a_confirmed_order_is_not_a_draft(flow):
    flow.confirmed_saved = True
    with pytest.raises(ValueError):
        flow.save()


def test_an_unknown_saved_format_is_refused(flow):
    with pytest.raises(ValueError):
        flow.load({"format": "something-else"})
