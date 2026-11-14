"""Exercise send and follow-through failure paths without provider calls."""

import asyncio
from types import SimpleNamespace

import pytest
from test_investigation_agent import REPORT, Models, ask, started, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.investigation import agent as inv
from wasel_core.coordination.tools import AgentAction
from wasel_core.domain.coordination import CommitmentState


def test_uncertain_send_is_not_a_successful_question(tmp_path, monkeypatch):
    async def unavailable(self, request):
        raise ConnectionError("Synthetic acknowledgement loss")

    monkeypatch.setattr(RecordingMessagingAdapter, "send_text", unavailable)
    models = Models()
    play = started(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("handoff", handoff={"issue": "Send outcome unresolved", "next_owner": "staff"}),
    )
    assert not [e for e in play._trace() if e.kind == "open_asked"]
    assert next(e for e in play._trace() if e.kind == "open_send_issue").data["state"] == "unknown"
    assert "not recorded as asked" in models.m["decide"].seen[-1]["not_done"][0]


def test_repeated_cached_checks_stop_without_more_reads(tmp_path):
    models = Models()
    play = started(tmp_path, models, *[step("check", check="order_details") for _ in range(4)])
    assert "flagged for a person" in play.status()
    events = [e for e in play._trace() if e.kind == "open_check"]
    assert len([e for e in events if not e.data.get("reused")]) == 1


def test_changed_inputs_exclude_and_refresh_the_saved_check(tmp_path, monkeypatch):
    original = inv.CaseInvestigator._load_confirm_values
    changed = []

    async def load(self, tools):
        await original(self, tools)
        if changed:
            tools.confirm_values["customer_phone"] = "03 111222"

    monkeypatch.setattr(inv.CaseInvestigator, "_load_confirm_values", load)
    models = Models()
    play = started(
        tmp_path,
        models,
        step("check", check="order_details"),
        step("ask", ask=[ask("merchant", "What happened?")]),
        step("wait"),
    )
    changed.append(True)
    models.queue("decide", step("check", check="order_details"), step("wait"))
    asyncio.run(play.reply("merchant", "Details correct."))
    before = models.m["decide"].seen[-2]
    assert (
        "order_details" not in before["tool_results"]
        and "order_details" in before["stale_tool_results"]
    )
    assert (
        len([e for e in play._trace() if e.kind == "open_check" and not e.data.get("reused")]) == 2
    )


def test_refused_follow_through_does_not_close_the_case(tmp_path):
    models = Models()
    play = started(
        tmp_path,
        models,
        step(
            "ask",
            ask=[
                ask("parcel_holder", "What happened?"),
                ask("merchant", "What did the customer say?"),
            ],
        ),
        step("wait"),
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("holder", "Details correct. I called."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("merchant", "Details correct. Customer cannot receive today."))
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": "Approved. Merchant must confirm the new details.",
            "what_happens": "Merchant must confirm the new details.",
            "who_must_act": ["merchant"],
        },
    )
    asyncio.run(play.reply("manager", "Approved. Merchant must confirm the new details."))
    models.queue("read_follow_through", {"answer": "will_not", "quote": "I cannot do that."})
    models.queue("decide", step("wait"), step("wait"), step("wait"))
    asyncio.run(play.reply("merchant", "I cannot do that."))
    case = play.store.load_case(play.merchant, play.case_id)
    assert case.closed_at is None and case.flag_reason == "follow_through_refused"


@pytest.mark.parametrize(
    "state", [CommitmentState.AWAITING, CommitmentState.NO_ANSWER, CommitmentState.WILL_NOT]
)
def test_original_decision_cannot_close_with_unresolved_required_action(state):
    agent = object.__new__(inv.CaseInvestigator)
    proposal = SimpleNamespace(proposal_id="p", decision_message_id="decision")
    record = SimpleNamespace(proposal_id="p", state=state)
    tools = SimpleNamespace(
        _messages=lambda: [SimpleNamespace(message_id="decision")],
        _proposal=lambda: proposal,
        merchant_id="m",
        case=SimpleNamespace(case_id="c"),
        store=SimpleNamespace(case_commitments=lambda *args: [record]),
    )
    action = AgentAction(
        thought="test", tool="close_case", basis="manager", message_number=1, reason="Answered."
    )
    _, refused = asyncio.run(agent._run(tools, action))
    assert "unresolved or refused" in refused[0]
