"""Exercise send and follow-through failure paths without provider calls."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_investigation_agent import REPORT, Models, ask, started, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.investigation import agent as inv
from wasel_core.coordination.timing import BEIRUT
from wasel_core.coordination.tools import AgentAction
from wasel_core.domain.coordination import CommitmentState, DeadlineKind
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageSendResult, MessageStatus
from wasel_core.domain.records import utc_now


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
    # R194: plain words, no contact reference, no doubled full stop.
    [notice] = [
        e["text"]
        for e in play.transcript()
        if e["who"] == "To Branch Manager" and "WASEL update" in e["text"]
    ]
    assert (
        'The merchant replied that they won\'t be doing what you decided: "I cannot do that."'
        in notice
    )
    assert "fixture-merchant" not in notice and "synthetic:" not in notice and '.".' not in notice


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


BRANCH_HOLDER = ParcelHolder(kind="branch", reference="fixture-branch", display_name="Branch")


def decided_and_promised(tmp_path, yes="Yes, I will.", latest=None, time_words=None):
    """A report, a decision that asks the merchant to act, and their yes (M131)."""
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
            "quote": "Approved. Merchant sends the parcel back to the branch.",
            "what_happens": "The parcel goes back to the branch.",
            "who_must_act": ["merchant"],
        },
    )
    asyncio.run(play.reply("manager", "Approved. Merchant sends the parcel back to the branch."))
    window = latest(play) if callable(latest) else latest
    models.queue(
        "read_follow_through",
        {"answer": "will_apply", "quote": yes, "latest": window, "time_words": time_words},
    )
    asyncio.run(play.reply("merchant", yes))
    return models, play


def deadlines(play, kind):
    return [
        d
        for d in play.store.case_deadlines(play.merchant, play.case_id)
        if d.kind == kind and d.state == "pending"
    ]


def local(moment):
    return moment.astimezone(BEIRUT)


def hours_until(play, moment):
    return (moment - play.company.state.now()).total_seconds() / 3600


def test_a_promise_keeps_the_case_open_until_a_company_step_shows_it(tmp_path):
    models, play = decided_and_promised(tmp_path)
    case = play.store.load_case(play.merchant, play.case_id)
    assert case.closed_at is None and case.flagged_at is None
    (check,) = deadlines(play, DeadlineKind.DECISION_NOT_SEEN)
    # M142: no time was given, so the step is checked at 20:30, the end of the working day.
    assert local(check.due_at).strftime("%H:%M") == "20:30"
    sequence = play.company.coordination.add_step(
        play.number, "In Warehouse", holder=BRANCH_HOLDER
    ).sequence
    models.queue(
        "read_decision_step",
        {"done": True, "step_sequence": sequence, "why": "It is back at the branch."},
    )
    play.wait_due(hours_until(play, check.due_at))
    case = play.store.load_case(play.merchant, play.case_id)
    assert case.closed_at is not None and f"company step {sequence}" in case.closure_reason


def test_the_check_comes_after_the_latest_time_the_words_allow(tmp_path):
    def tomorrow_noon(play):
        day = local(play.company.state.now()).date() + timedelta(days=1)
        return f"{day.isoformat()} 12:00"

    models, play = decided_and_promised(
        tmp_path, "Yes, tomorrow morning.", tomorrow_noon, "tomorrow morning"
    )
    (check,) = deadlines(play, DeadlineKind.DECISION_NOT_SEEN)
    assert local(check.due_at).strftime("%H:%M") == "12:30"
    seen = models.m["read_follow_through"].seen[-1]
    assert seen["now_local"] and seen["decision"].startswith("Approved.")
    set_event = next(e for e in play._trace() if e.kind == "decision_check_set")
    assert set_event.data["time_words"] == "tomorrow morning"


def test_an_unseen_step_starts_a_follow_up_turn_and_any_change_goes_to_the_manager(tmp_path):
    models, play = decided_and_promised(tmp_path)
    (check,) = deadlines(play, DeadlineKind.DECISION_NOT_SEEN)
    models.queue(
        "decide", step("ask", ask=[ask("merchant", "Did the parcel go back?")]), step("wait")
    )
    play.wait_due(hours_until(play, check.due_at))
    seen = models.m["decide"].seen[-1]
    assert seen["wake"]["reason"] == "decided_step_due_no_company_update"
    assert seen["stage"] == "following_up"
    case = play.store.load_case(play.merchant, play.case_id)
    assert case.closed_at is None and case.flag_reason != "decision_not_seen"
    assert not any(
        "No newer company step" in e["text"]
        for e in play.transcript()
        if e["who"] == "To Branch Manager"
    )
    proposals = len(play.store.case_proposals(play.merchant, play.case_id))

    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("merchant", "Not yet. The customer asked us to keep it until Saturday."))
    assert models.m["decide"].seen[-1]["stage"] == "following_up"
    assert len(play.store.case_proposals(play.merchant, play.case_id)) == proposals + 1


def test_a_follow_up_cannot_agree_a_change_without_the_manager(tmp_path):
    models, play = decided_and_promised(tmp_path)
    (check,) = deadlines(play, DeadlineKind.DECISION_NOT_SEEN)
    models.queue(
        "decide",
        step("close", closing={"step_sequence": 1, "reason": "Agreed Saturday."}),
        step("ask", ask=[ask("merchant", "Did the parcel go back?")]),
        step("wait"),
    )
    play.wait_due(hours_until(play, check.due_at))
    assert "closes only on a newer company step" in models.m["decide"].seen[-2]["not_done"][0]
    assert play.store.load_case(play.merchant, play.case_id).closed_at is None


def test_a_follow_up_closes_when_the_record_shows_the_step_happened_late(tmp_path):
    """R182: the record showed the return two minutes after the time given; the reader said not
    done, and the follow-up could not close."""
    models, play = decided_and_promised(tmp_path)
    (check,) = deadlines(play, DeadlineKind.DECISION_NOT_SEEN)
    sequence = play.company.coordination.add_step(
        play.number, "In Warehouse", holder=BRANCH_HOLDER
    ).sequence
    models.queue(
        "read_decision_step",
        {"done": False, "step_sequence": None, "why": "It came back after the time given."},
    )
    models.queue(
        "decide",
        step("close", closing={"step_sequence": sequence, "reason": "Back at the branch."}),
    )
    play.wait_due(hours_until(play, check.due_at))
    assert models.m["decide"].seen[-1]["stage"] == "following_up"
    case = play.store.load_case(play.merchant, play.case_id)
    assert case.closed_at is not None and f"company step {sequence}" in case.closure_reason


def test_a_setback_step_goes_to_the_manager_and_never_closes(tmp_path):
    models, play = decided_and_promised(tmp_path)
    play.company.coordination.add_step(
        play.number, "Delayed", holder=BRANCH_HOLDER, reason="No Answer لم يرد"
    )
    before = len(models.m["read_decision_step"].seen)
    models.m["decide"].default = step("ask", ask=[ask("merchant", "What happened?")])
    play.wait_due(24)
    case = play.store.load_case(play.merchant, play.case_id)
    assert case.closed_at is None
    assert len(models.m["read_decision_step"].seen) == before
    # M143: the agent asks at once, in a follow-up turn told of the new delay.
    seen = models.m["decide"].seen
    first = next(s for s in seen if s["wake"]["reason"] == "new_delay_after_decision")
    assert first["stage"] == "following_up"
    assert any(e.kind == "decision_follow_up" and e.data.get("setback_step") for e in play._trace())
    assert any(
        e["who"] == "To Merchant" and "What happened?" in e["text"] for e in play.transcript()
    )
    notices = [e["text"] for e in play.transcript() if e["who"] == "To Branch Manager"]
    assert any(
        "A newer company step shows Delayed (No Answer لم يرد) after the decision" in n
        for n in notices
    )


def test_a_matching_step_at_the_deadline_closes_without_a_not_seen_notice(tmp_path):
    models, play = decided_and_promised(tmp_path)
    sequence = play.company.coordination.add_step(
        play.number, "In Warehouse", holder=BRANCH_HOLDER
    ).sequence
    models.queue(
        "read_decision_step",
        {"done": True, "step_sequence": sequence, "why": "It is back at the branch."},
    )
    play.wait_due(25)
    case = play.store.load_case(play.merchant, play.case_id)
    # This fixture's branch has no contact, so the move flags `no_reachable_holder`; not ours.
    assert case.closed_at is not None and case.flag_reason != "decision_not_seen"
    notices = [e["text"] for e in play.transcript() if e["who"] == "To Branch Manager"]
    assert not any("No newer company step" in n for n in notices)


def test_reports_show_earlier_delays_and_cancellations_on_the_order():
    """M142: a code-written line, from company steps before this case and earlier cases."""
    from datetime import UTC, datetime

    def at(day):
        return datetime(2026, 11, day, 10, tzinfo=UTC)

    def company_step(sequence, status, day, reason=None):
        return SimpleNamespace(sequence=sequence, status=status, occurred_at=at(day), reason=reason)

    this = SimpleNamespace(case_id="now", company_order_number="1", opened_at_step=5)
    earlier = SimpleNamespace(
        case_id="before",
        trigger="delay",
        opened_at=at(12),
        closed_at=at(13),
        closure_reason="Delivered records the agreed delivery.",
    )
    tools = SimpleNamespace(
        case=this,
        merchant_id="m",
        history=SimpleNamespace(
            steps=[
                company_step(1, "Out For Delivery", 11),
                company_step(2, "Delayed", 12, "No Answer لم يرد"),
                company_step(3, "Request Cancel", 14),
                company_step(4, "Delayed", 15),
                company_step(5, "Delayed", 16, "Customer Postponed"),
            ]
        ),
        store=SimpleNamespace(cases_for_order=lambda merchant, number: [this, earlier]),
    )
    line = inv.InvestigationReportTools._order_history(tools)
    assert line == (
        "Earlier on this order: delayed 2 times (12 Nov, No Answer لم يرد; 15 Nov); cancellation "
        "requested once (14 Nov); earlier WASEL delay case on 12 Nov, closed: Delivered records "
        "the agreed delivery"
    )
    tools.history.steps = tools.history.steps[:1]
    tools.store.cases_for_order = lambda merchant, number: [this]
    assert inv.InvestigationReportTools._order_history(tools) is None


def test_no_details_check_goes_out_after_the_first_report():
    """R178: a late details check to someone first told the decision blocked the next report."""
    agent = object.__new__(inv.CaseInvestigator)

    def people(tools):
        raise AssertionError("no one should be considered for a details check")

    agent._case_people = people
    tools = SimpleNamespace(
        confirm_values={"customer_name": "Invented Customer"},
        store=SimpleNamespace(case_proposals=lambda merchant, case_id: ["a report"]),
    )
    case = SimpleNamespace(merchant_id="m", case_id="c")
    asyncio.run(agent._send_confirmations(case, tools))


def test_the_writer_knows_the_greeting_and_when_each_message_was_sent(tmp_path):
    """R185: a first message repeated WASEL's greeting, and a check thanked a day-old message."""
    models, play = decided_and_promised(tmp_path)
    briefs = models.m["write_message"].seen
    assert briefs and all(b["code_adds_greeting"] is False for b in briefs)
    assert all(b["now_local"] for b in briefs)
    assert all("at" in line for b in briefs for line in b["conversation_with_them"])


def test_an_earlier_decision_check_waits_while_a_new_report_is_with_the_manager(tmp_path):
    """R190: after a setback report, the first decision's check woke the agent for nothing."""
    models, play = decided_and_promised(tmp_path)
    (check,) = deadlines(play, DeadlineKind.DECISION_NOT_SEEN)
    play.company.coordination.add_step(
        play.number, "Delayed", holder=BRANCH_HOLDER, reason="No Answer لم يرد"
    )
    models.m["decide"].default = step("wait")
    models.queue("decide", step("ask", ask=[ask("merchant", "What happened?")]))
    play.wait_due(0.1)
    asyncio.run(play._coordinator().poll_delays(play.merchant))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("merchant", "The courier never came. We can send it tomorrow."))
    assert any(p.state == "pending" for p in play.store.case_proposals(play.merchant, play.case_id))
    calls = len(models.m["decide"].seen)
    play.wait_due(hours_until(play, check.due_at) + 0.1)
    assert len(models.m["decide"].seen) == calls
    assert any(e.kind == "decision_check_superseded" for e in play._trace())


def test_a_failed_send_keeps_the_case_going_with_staff_told(tmp_path, monkeypatch):
    """M219 (owner, 2026-11-27): a message that cannot be delivered still flags the case for
    staff, but the agent is told to carry on with the others, not to hand the case over."""

    async def failed(self, request):
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus.FAILED,
            recorded_at=utc_now(),
            reason="Synthetic delivery failure",
        )

    monkeypatch.setattr(RecordingMessagingAdapter, "send_text", failed)
    models = Models()
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    told = models.m["decide"].seen[-1]["not_done"][0]
    assert "was not delivered" in told and "no reason to hand the case over" in told
    assert "Carry on with anyone else" in told
    assert next(e for e in play._trace() if e.kind == "open_send_issue").data["state"] == "failed"
    assert "flagged for a person" in play.status()
