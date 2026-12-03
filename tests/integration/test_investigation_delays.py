"""D4 scripted mechanics. Invented scenarios; no claim of live reasoning acceptance."""

import asyncio
import math
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import test_coordination_staff as staff_support
from test_coordination_records import DRIVER, MERCHANT, person
from test_coordination_staff import (
    BRANCH,
    DELIVERY_MANAGER,
    STAFF,
    agent_tools,
    seed,
)
from test_investigation_agent import REPORT, Models, ask, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.investigation import actions
from wasel_core.coordination.investigation import agent as inv
from wasel_core.coordination.timing import BEIRUT, working_time
from wasel_core.domain.coordination import (
    DeadlineKind,
    DeadlineState,
    OutboundMessage,
    ProposalState,
)
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.policy import CoordinationTimings
from wasel_core.memory.errors import MemoryConflict

staff_case = staff_support.staff_case

HOLDER = person("synthetic:driver-7")
QUOTE = "I reached the customer. We agreed I will deliver on this trip."


def advance_during_working_hours(company, policy, seconds):
    target = company.state.now() + timedelta(seconds=seconds)
    advance_to(company, working_time(target, policy.coordination_timings))


def prepare(fixture, holder=DRIVER, trigger="delay"):
    company, store, policy = fixture
    number = seed(company, holder, trigger)
    models, messaging = Models(), RecordingMessagingAdapter()
    coord = models.factory(store, messaging, company, policy, company.state.now)
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]))
    models.m["decide"].default = step("wait")
    opened = asyncio.run(
        coord.poll_delays(MERCHANT) if trigger == "delay" else coord.poll_rejections(MERCHANT)
    )
    return company, store, policy, number, models, messaging, coord, opened[0]


def quiet(fixture, **window):
    values = prepare(fixture)
    company, store, policy, number, models, messaging, coord, case = values
    # Derive the reply number from actual evidence identity instead of assuming send count.
    original = models.m["decide"].default

    def agree(_):
        seen = models.m["decide"].seen[-1]
        number = next(m["number"] for m in seen["messages"] if m.get("text") == QUOTE)
        return step(
            "quiet_wait",
            agreement={
                "next_step": "Delivery on this trip",
                "sources": [{"message": number, "quote": QUOTE}],
                **{k: (v(company) if callable(v) else v) for k, v in window.items()},
            },
        )

    models.m["decide"].default = agree
    asyncio.run(coord.receive(HOLDER, QUOTE, dedupe_key="agreement"))
    models.m["decide"].default = original
    assert store.load_case(MERCHANT, case.case_id).delay_watch is not None
    return values


def report(models, reason=None):
    models.queue("decide", step("report", **({"report_reason": reason} if reason else {})))
    payload = dict(REPORT)
    payload["record_and_delay"] = payload.pop("record_and_rejection")
    payload["agreement"] = "Delivery on this trip was agreed." if reason is None else "None"
    models.queue("write_report", payload)


def test_quiet_wait_survives_restart_checks_without_models_and_closes_on_matching_step(staff_case):
    company, store, policy, number, models, messaging, coord, case = quiet(staff_case)
    watch = store.load_case(MERCHANT, case.case_id).delay_watch
    assert watch.sources[0].quote == QUOTE
    assert watch.sources[0].actor_reference == HOLDER.recipient_reference
    assert watch.agreed_at_step == 1
    pending = [d for d in store.case_deadlines(MERCHANT, case.case_id) if d.state == "pending"]
    assert [d.kind for d in pending] == ["timeline_check"]
    calls = sum(len(m.seen) for m in models.m.values())
    advance_during_working_hours(company, policy, 25 * 3600)
    restarted = models.factory(store, messaging, company, policy, company.state.now)
    asyncio.run(restarted.run_due())
    # M137: the agreed step is overdue with no company update, so the agent is woken once.
    decided = models.m["decide"].seen
    assert decided[-1]["wake"]["reason"] == "agreed_step_due_no_company_update"
    woken = sum(len(m.seen) for m in models.m.values())
    assert woken > calls
    advance_during_working_hours(company, policy, 25 * 3600)
    asyncio.run(restarted.run_due())
    assert sum(len(m.seen) for m in models.m.values()) == woken  # only once per agreement
    company.coordination.add_step(number, "Delivered", holder=DRIVER, branch_id="current")
    models.queue(
        "decide",
        step(
            "close",
            closing={
                "step_sequence": 2,
                "reason": "Delivered records the agreed delivery on this trip.",
            },
        ),
    )
    # M142: checks wait for working hours, so move to the next check rather than a fixed day.
    (check,) = [
        d
        for d in store.case_deadlines(MERCHANT, case.case_id)
        if d.kind == "timeline_check" and d.state == "pending"
    ]
    company.state.advance(int((check.due_at - company.state.now()).total_seconds()) + 60)
    asyncio.run(restarted.run_due())
    assert not store.load_case(MERCHANT, case.case_id).is_open
    assert not store.case_proposals(MERCHANT, case.case_id)
    assert not models.m["write_report"].seen


def test_watched_delay_delivers_a_reply_before_the_scheduled_check(staff_case):
    company, store, policy, number, models, messaging, coord, case = quiet(staff_case)
    watch = store.load_case(MERCHANT, case.case_id).delay_watch
    (check,) = [d for d in store.case_deadlines(MERCHANT, case.case_id) if d.state == "pending"]
    assert check.kind == "timeline_check"
    assert company.state.now() < check.due_at

    async def poll():
        await coord.poll_delays(MERCHANT)
        assert await coord.run_due() == 0

    decider = models.m["decide"]
    calls_before = sum(len(model.seen) for model in models.m.values())
    asyncio.run(poll())
    assert sum(len(model.seen) for model in models.m.values()) == calls_before

    reply = "I can't make the delivery. I still have the parcel."
    before = len(decider.seen)
    result = asyncio.run(coord.receive(HOLDER, reply, dedupe_key="early-reply"))
    assert result.status == "attached" and result.case_ids == (case.case_id,)
    (decision,) = decider.seen[before:]
    assert [m["text"] for m in decision["messages"] if m.get("text") == reply] == [reply]

    duplicate = asyncio.run(coord.receive(HOLDER, reply, dedupe_key="early-reply"))
    assert duplicate.status == "duplicate"
    asyncio.run(poll())
    assert len(decider.seen) == before + 1

    current = store.load_case(MERCHANT, case.case_id)
    assert current.delay_watch == watch
    assert current.last_seen_step == case.last_seen_step
    assert [d for d in store.case_deadlines(MERCHANT, case.case_id) if d.state == "pending"] == [
        check
    ]


def test_an_agreed_latest_time_sets_the_first_check(staff_case):
    """M142: the first check follows the latest time the agreed words allow, not 24 hours."""

    def five_pm_tomorrow(company):
        day = company.state.now().astimezone(BEIRUT).date() + timedelta(days=1)
        return f"{day.isoformat()} 17:00"

    company, store, policy, number, models, messaging, coord, case = quiet(
        staff_case, latest=five_pm_tomorrow, time_words="tomorrow by 5 pm"
    )
    watch = store.load_case(MERCHANT, case.case_id).delay_watch
    assert watch.time_words == "tomorrow by 5 pm"
    assert watch.check_at.astimezone(BEIRUT).strftime("%H:%M") == "17:30"
    (check,) = [d for d in store.case_deadlines(MERCHANT, case.case_id) if d.state == "pending"]
    assert check.kind == "timeline_check" and check.due_at == watch.check_at


def test_an_unreadable_agreed_time_is_refused(staff_case):
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)

    def agree(_):
        seen = models.m["decide"].seen[-1]
        number = next(m["number"] for m in seen["messages"] if m.get("text") == QUOTE)
        return step(
            "quiet_wait",
            agreement={
                "next_step": "Delivery on this trip",
                "sources": [{"message": number, "quote": QUOTE}],
                "latest": "this evening",
            },
        )

    models.m["decide"].default = agree
    asyncio.run(coord.receive(HOLDER, QUOTE, dedupe_key="agreement"))
    refusals = [s.get("not_done") for s in models.m["decide"].seen if s.get("not_done")]
    assert any("agreement.latest must be a future local time" in r[0] for r in refusals)


def test_unrelated_movement_keeps_agreement_open(staff_case):
    company, store, policy, number, models, messaging, coord, case = quiet(staff_case)
    company.coordination.add_step(number, "In Warehouse", holder=BRANCH, branch_id="current")
    advance_during_working_hours(company, policy, 25 * 3600)
    asyncio.run(coord.run_due())
    current = store.load_case(MERCHANT, case.case_id)
    assert current.is_open and current.delay_watch.agreed_at_step == 1
    assert models.m["decide"].seen[-1]["agreed_next_step"]["next_step"] == "Delivery on this trip"
    assert not store.case_proposals(MERCHANT, case.case_id)
    assert any(
        d.kind == "timeline_check" and d.state == "pending"
        for d in store.case_deadlines(MERCHANT, case.case_id)
    )


@pytest.mark.parametrize("reason", ["order_change", "unsettled_conflict", "cannot_or_silent"])
def test_three_judged_report_situations_reach_manager(staff_case, reason):
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    report(models, reason)
    asyncio.run(coord.receive(HOLDER, "An invented account needing a decision.", dedupe_key=reason))
    assert store.load_case(MERCHANT, case.case_id).delay_report_required == reason
    assert len(store.case_proposals(MERCHANT, case.case_id)) == 1
    seen = models.m["write_report"].seen[-1]
    assert seen["rules_card"] == "delay"
    assert "from_the_merchant" not in seen["opening_messages"]
    thread = store.find_thread(DELIVERY_MANAGER)
    assert thread is not None


@pytest.mark.parametrize("kind", ["delay", "late_limit", "no_action_limit"])
def test_new_trigger_after_agreement_requires_report_and_refuses_quiet_or_close(staff_case, kind):
    company, store, policy, number, models, messaging, coord, case = quiet(staff_case)
    if kind == "delay":
        company.coordination.add_step(number, "Delayed", holder=DRIVER, branch_id="current")
        report(models)
        asyncio.run(coord.poll_delays(MERCHANT))
    else:
        from wasel_core.domain.coordination import CoordinationTrigger

        # A clock alarm is scheduled work: outside working hours it waits for the opening.
        advance_during_working_hours(company, policy, 0)
        trigger = CoordinationTrigger(
            merchant_id=MERCHANT,
            company_order_number=number,
            trigger=kind,
            trigger_reference="invented:" + kind,
            step_sequence=1,
            occurred_at=company.state.now(),
            recorded_at=company.state.now(),
            data={"limit": 72},
        )
        _, _, marker = store.accept_trigger(trigger)
        # Both close and quiet waiting must be refused before the queued report.
        models.queue(
            "decide",
            step(
                "quiet_wait",
                agreement={"next_step": "Try later", "sources": [{"message": 1, "quote": QUOTE}]},
            ),
            step("close", closing={"step_sequence": 1, "reason": "Unproven."}),
        )
        report(models)
        asyncio.run(coord._wake(case, "trigger_received", marker))
    assert (
        store.load_case(MERCHANT, case.case_id).delay_report_required
        == "new_trigger_after_agreement"
    )
    assert store.case_proposals(MERCHANT, case.case_id)
    assert store.load_case(MERCHANT, case.case_id).delay_watch is not None


def test_clock_case_asks_current_branch_staff(staff_case):
    company, store, policy = staff_case
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.add_step(number, "In Warehouse", holder=BRANCH, branch_id="current")
    company.coordination.set_delivery_branch(number, "delivery")
    advance_during_working_hours(company, policy, 96 * 3600)
    models, messaging = Models(), RecordingMessagingAdapter()
    models.queue("decide", step("ask", ask=[ask("branch_staff", "Where is the parcel?")]))
    models.m["decide"].default = step("wait")
    coord = models.factory(store, messaging, company, policy, company.state.now)
    cases = asyncio.run(coord.check_clocks(MERCHANT))
    assert cases and len({c.case_id for c in cases}) == 1
    assert models.m["decide"].seen[0]["rules_card"] == "delay"
    assert store.find_thread(STAFF)
    assert not store.find_thread(DELIVERY_MANAGER)


def test_mixed_case_switches_to_cancellation_and_reports(staff_case):
    company, store, policy, number, models, messaging, coord, case = quiet(staff_case)
    company.coordination.add_step(number, "Request Cancel", holder=DRIVER, branch_id="current")
    company.coordination.reject_cancellation(number, "Keep this order", "fixture-merchant-sender")
    models.queue("decide", step("wait"))
    asyncio.run(coord.poll_rejections(MERCHANT))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(
        coord.receive(
            person("fixture-merchant-sender"), "Details are correct.", dedupe_key="merchant"
        )
    )
    assert store.case_proposals(MERCHANT, case.case_id)
    seen = models.m["decide"].seen[-1]
    assert seen["case"]["trigger"] == "rejected_cancellation"
    assert "rules_card" not in seen and "agreed_next_step" not in seen
    assert seen["messages"][0]["text"] == "Keep this order"


def test_cancellation_quiet_wait_is_refused_by_code(staff_case):
    company, store, policy, number, models, messaging, coord, case = prepare(
        staff_case, trigger="rejection"
    )
    tools = agent_tools(coord, case, company, store, policy)
    refused = asyncio.run(coord.agent._quiet_wait(case, tools, SimpleNamespace(agreement=None)))
    assert "cannot wait quietly" in refused[0]
    assert store.load_case(MERCHANT, case.case_id).delay_watch is None


def test_agreement_cannot_cite_outgoing_or_fabricated_quote(staff_case):
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    models.queue(
        "decide",
        step(
            "quiet_wait",
            agreement={
                "next_step": "Deliver",
                "sources": [{"message": 1, "quote": "Invented agreement"}],
            },
        ),
    )
    asyncio.run(coord.receive(HOLDER, "Only an account; no agreement.", dedupe_key="not-agreed"))
    assert store.load_case(MERCHANT, case.case_id).delay_watch is None
    assert any("exact words" in str(v.get("not_done")) for v in models.m["decide"].seen)


def test_silence_requires_report_even_without_an_incoming_claim(staff_case):
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    report(models)
    # M142: silence waits for working hours, so move past the latest pending deadline.
    due = max(
        d.due_at for d in store.case_deadlines(MERCHANT, case.case_id) if d.state == "pending"
    )
    seconds = max(25 * 3600, int((due - company.state.now()).total_seconds()) + 60)
    advance_during_working_hours(company, policy, seconds)
    asyncio.run(coord.run_due())
    assert store.case_proposals(MERCHANT, case.case_id)
    assert not store.case_claims(MERCHANT, case.case_id)
    assert store.load_case(MERCHANT, case.case_id).delay_report_required == "cannot_or_silent"


@pytest.mark.parametrize(
    "decision, task",
    [
        (
            "Have the current driver bring it back to Invented Branch by 9 a.m. tomorrow. "
            "The branch will assign another driver after it arrives.",
            "Please bring the parcel to Invented Branch by 9 a.m. tomorrow.",
        ),
        (
            "Have the current driver keep the parcel ready at Invented Depot by noon tomorrow. "
            "The branch will send another driver to collect it.",
            "Please have the parcel ready for pickup at Invented Depot by noon tomorrow.",
        ),
    ],
    ids=["return-to-branch", "prepare-for-pickup"],
)
def test_manager_decision_keeps_the_drivers_own_task(staff_case, decision, task):
    _, store, _, _, models, _, coord, case = prepare(staff_case)
    report(models)
    asyncio.run(coord.receive(HOLDER, "I still have the parcel.", dedupe_key="driver"))
    models.queue(
        "read_decision",
        {
            "kind": "change",
            "quote": decision,
            "what_happens": decision,
            "who_must_act": ["parcel_holder"],
            "recipient_actions": [{"role": "parcel_holder", "request": task}],
        },
    )

    def write(_):
        brief = models.m["write_message"].seen[-1]
        return {"text": brief["need"], "arabic_text": None if brief["language_known"] else "ترجمة"}

    models.m["write_message"].default = write
    asyncio.run(coord.receive(DELIVERY_MANAGER, decision, dedupe_key="decision"))
    (driver,) = [
        brief
        for brief in models.m["write_message"].seen
        if brief["kind"] == "closing" and brief["to"] == "parcel_holder"
    ]
    assert driver["need"] == task
    assert driver["must_act_on_decision"] is True
    (merchant,) = [
        brief
        for brief in models.m["write_message"].seen
        if brief["kind"] == "closing" and brief["to"] == "merchant"
    ]
    assert merchant["need"] == decision
    assert merchant["must_act_on_decision"] is False
    (sent,) = [
        message.request.text
        for message in store.case_messages(MERCHANT, case.case_id)
        if hasattr(message, "request") and task in message.request.text
    ]
    assert f"{task}\n\nWill you do this? Please reply." in sent

    models.queue("read_follow_through", {"answer": "will_apply", "quote": "Yes, I can."})
    asyncio.run(coord.receive(HOLDER, "Yes, I can.", dedupe_key="confirmation"))
    (confirmation,) = models.m["read_follow_through"].seen
    assert confirmation["decision"] == decision
    assert confirmation["request_sent"] == sent
    (commitment,) = store.case_commitments(MERCHANT, case.case_id)
    assert commitment.state == "will_apply"


def advance_to(company, moment):
    company.state.advance(math.ceil((moment - company.state.now()).total_seconds()))


def approve_return(models, coord, hour):
    decision = f"Yes, have the driver return it to Invented Branch by {hour} a.m."
    request = f"Please bring the parcel to Invented Branch by {hour} a.m."
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": decision,
            "what_happens": decision,
            "who_must_act": ["parcel_holder"],
            "recipient_actions": [{"role": "parcel_holder", "request": request}],
        },
    )
    asyncio.run(coord.receive(DELIVERY_MANAGER, decision, dedupe_key=f"approval-{hour}"))
    return decision, request


def confirm_return(models, coord, day, hour):
    words = f"by {hour} a.m."
    reply = f"Yes, I can bring it {words}."
    models.queue(
        "read_follow_through",
        {
            "answer": "will_apply",
            "quote": reply,
            "latest": f"{day.isoformat()} {hour:02}:00",
            "time_words": words,
        },
    )
    asyncio.run(coord.receive(HOLDER, reply, dedupe_key=f"confirm-{hour}"))


@pytest.fixture
def promised_branch_return(staff_case):
    company = staff_case[0]
    day = company.state.now().astimezone(BEIRUT).date() + timedelta(days=1)
    advance_to(company, datetime.combine(day, time(8), BEIRUT))
    _, store, _, _, models, _, coord, case = prepare(staff_case)
    report(models)
    asyncio.run(coord.receive(HOLDER, "Details are right. I have the parcel.", dedupe_key="facts"))

    def write(_):
        brief = models.m["write_message"].seen[-1]
        text = brief["need"]
        if brief["to"] == "merchant":
            text = text.replace("Yes, have the driver return it", "The driver will bring it back")
        return {"text": text, "arabic_text": None if brief["language_known"] else "ترجمة"}

    models.m["write_message"].default = write
    approve_return(models, coord, 9)
    confirm_return(models, coord, day, 9)
    advance_to(company, datetime.combine(day, time(8, 45), BEIRUT))
    return company, store, models, coord, case.case_id, day


def decision_checks(store, case_id):
    return [
        deadline
        for deadline in store.case_deadlines(MERCHANT, case_id)
        if deadline.kind == DeadlineKind.DECISION_NOT_SEEN
    ]


@pytest.mark.parametrize(
    "old_check_runs", [False, True], ids=["early-approval", "approval-after-check"]
)
def test_early_driver_offer_gets_a_new_manager_decision(promised_branch_return, old_check_runs):
    company, store, models, coord, case_id, day = promised_branch_return
    (original,) = store.case_proposals(MERCHANT, case_id)
    (first_check,) = decision_checks(store, case_id)
    assert first_check.due_at == datetime.combine(day, time(9, 30), BEIRUT)
    warning = "I can’t make it by nine. I still have the parcel and can bring it by eleven."
    driver_account = f"The driver says: {warning}"
    suggestion = "Approve a return to Invented Branch by 11 a.m."

    def report_change(_):
        view = models.m["decide"].seen[-1]
        early = view["early_driver_reply"]
        assert view["stage"] == "decided" and view["wake"]["reason"] == "reply_from_parcel_holder"
        assert early["approved_plan"] == original.decision_words
        message = next(m for m in view["messages"] if m["number"] == early["message"])
        assert message["from"] == "parcel_holder" and message["text"] == warning
        return step(
            "report", notes=[{"text": driver_account, "kind": "said", "refs": [early["message"]]}]
        )

    models.m["decide"].default = report_change
    payload = dict(REPORT)
    payload.pop("record_and_rejection")
    models.queue(
        "write_report",
        payload
        | {
            "record_and_delay": "The company record still shows a delay.",
            "agreement": "None",
            "cause": f"You asked for the parcel by 9 a.m. {driver_account}",
            "driver_account": driver_account,
            "suggestion": suggestion,
        },
    )
    asyncio.run(coord.receive(HOLDER, warning, dedupe_key="early-offer"))
    first, pending = store.case_proposals(MERCHANT, case_id)
    assert first == original and pending.state == ProposalState.PENDING
    assert pending.proposed_solution == suggestion and driver_account in pending.text
    assert (
        models.m["write_report"].seen[-1]["earlier_decision"]["decision"] == original.decision_words
    )
    assert models.m["read_decision"].seen[-1]["manager_reply"] == original.decision_words
    assert len(models.m["read_follow_through"].seen) == 1
    models.m["decide"].default = step("wait")
    calls = len(models.m["decide"].seen)
    if old_check_runs:
        advance_to(company, first_check.due_at)
        asyncio.run(coord.run_due())
        assert len(models.m["decide"].seen) == calls
        assert any(
            event.kind == "decision_check_superseded"
            for event in store.case_trace(MERCHANT, case_id)
        )

    decision, request = approve_return(models, coord, 11)
    first, accepted = store.case_proposals(MERCHANT, case_id)
    assert first == original and accepted.state == ProposalState.APPROVED
    assert accepted.decision_words == decision and accepted.proposal_id == pending.proposal_id
    assert suggestion in models.m["read_decision"].seen[-1]["report"]
    thread = store.find_thread(HOLDER)
    (sent,) = [
        message.request.text
        for message in store.thread_messages(thread.thread_id)
        if isinstance(message, OutboundMessage) and request in message.request.text
    ]
    assert f"{request}\n\nWill you do this? Please reply." in sent
    (retired,) = decision_checks(store, case_id)
    assert retired.deadline_id == first_check.deadline_id
    assert retired.state == (DeadlineState.FIRED if old_check_runs else DeadlineState.CANCELLED)

    confirm_return(models, coord, day, 11)
    assert models.m["read_follow_through"].seen[-1]["request_sent"] == sent
    (current,) = [d for d in decision_checks(store, case_id) if d.state == DeadlineState.PENDING]
    assert current.due_at == datetime.combine(day, time(11, 30), BEIRUT)


@pytest.mark.parametrize(
    ("new_time", "check_fired"),
    [("18:00", False), ("18:45", True), ("20:00", False)],
    ids=["within-approval", "after-first-check", "outside-approval"],
)
def test_same_driver_customer_agreement_respects_the_approved_delivery_window(
    staff_case, new_time, check_fired
):
    company, store, _, number, models, _, coord, case = prepare(staff_case)
    day = company.state.now().astimezone(BEIRUT).date() + timedelta(days=1)
    approval = "Yes, the current driver may deliver tomorrow between 17:00 and 19:00."
    report(models)
    asyncio.run(coord.receive(HOLDER, "The customer can receive tomorrow.", dedupe_key="facts"))
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": approval,
            "what_happens": approval,
            "who_must_act": ["parcel_holder"],
            "recipient_actions": [{"role": "parcel_holder", "request": "Deliver tomorrow."}],
        },
    )
    asyncio.run(coord.receive(DELIVERY_MANAGER, approval, dedupe_key="approval"))
    (approved,) = store.case_proposals(MERCHANT, case.case_id)
    models.queue(
        "read_follow_through",
        {
            "answer": "will_apply",
            "quote": "I will deliver tomorrow at 17:30.",
            "latest": f"{day.isoformat()} 17:30",
            "time_words": "tomorrow at 17:30",
        },
    )
    asyncio.run(coord.receive(HOLDER, "I will deliver tomorrow at 17:30.", dedupe_key="commitment"))
    (check,) = decision_checks(store, case.case_id)
    assert check.due_at == datetime.combine(day, time(18), BEIRUT)
    manager_thread = store.find_thread(DELIVERY_MANAGER)
    before = store.thread_messages(manager_thread.thread_id)
    reads = len(models.m["read_decision"].seen)
    if check_fired:
        advance_to(company, check.due_at)
        asyncio.run(coord.run_due())
        assert store.thread_messages(manager_thread.thread_id) == before

    when = "today" if check_fired else "tomorrow"
    reply = f"The customer and I agreed I will deliver {when} at {new_time}."
    models.queue(
        "read_follow_through",
        {"answer": "will_apply", "delivery_agreement": reply},
    )
    if new_time == "20:00":
        notes = "The driver and customer agreed on 20:00, outside the approved window."

        def report_change(_):
            messages = models.m["decide"].seen[-1]["messages"]
            reference = next(
                message["number"] for message in messages if message.get("text") == reply
            )
            return step("report", notes=[{"text": notes, "kind": "said", "refs": [reference]}])

        models.m["decide"].default = report_change
        models.queue(
            "write_report",
            {
                **REPORT,
                "record_and_delay": notes,
                "agreement": "None",
                "suggestion": "Approve 20:00.",
            },
        )
    asyncio.run(coord.receive(HOLDER, reply, dedupe_key="new-time"))
    scoped = models.m["read_follow_through"].seen[-1]
    assert scoped["decision"] == approval and scoped["reply"] == reply
    assert len(models.m["read_decision"].seen) == reads
    if new_time == "20:00":
        original, pending = store.case_proposals(MERCHANT, case.case_id)
        assert original == approved and pending.state == ProposalState.PENDING
        assert decision_checks(store, case.case_id) == [check]
        return

    assert store.case_proposals(MERCHANT, case.case_id) == (approved,)
    assert store.thread_messages(manager_thread.thread_id) == before
    checks = decision_checks(store, case.case_id)
    if check_fired:
        (fired,) = [d for d in checks if d.state == DeadlineState.FIRED]
        (scheduled,) = [d for d in checks if d.state == DeadlineState.PENDING]
        assert fired.deadline_id == check.deadline_id
        assert scheduled.deadline_id != check.deadline_id
        assert scheduled.due_at == datetime.combine(day, time(19, 15), BEIRUT)
    else:
        (moved,) = checks
        assert moved.deadline_id == check.deadline_id and moved.state == DeadlineState.PENDING
        assert moved.due_at == datetime.combine(day, time(18, 30), BEIRUT)
    (agreement,) = [
        e for e in store.case_trace(MERCHANT, case.case_id) if e.kind == "authorized_delivery_time"
    ]
    assert agreement.data["agreement"] == reply
    assert agreement.data["proposal_id"] == str(approved.proposal_id)

    advance_to(company, datetime.combine(day, time(18, 50) if check_fired else time(18, 5), BEIRUT))
    delivery = company.coordination.add_step(
        number, "Delivered", holder=DRIVER, branch_id="current"
    )
    models.queue(
        "read_decision_step",
        {"done": True, "step_sequence": delivery.sequence, "why": "The same driver delivered."},
    )
    asyncio.run(coord.wake_for_order_change(MERCHANT, number))
    assert not store.load_case(MERCHANT, case.case_id).is_open


def test_routine_driver_update_keeps_the_approved_plan(promised_branch_return):
    _, store, models, coord, case_id, _ = promised_branch_return
    proposals = store.case_proposals(MERCHANT, case_id)
    checks = decision_checks(store, case_id)
    messages = len(models.m["write_message"].seen)
    update = "I still have the parcel and am on time for nine."
    # A report that cites no new driver evidence is refused, even in the eligible reply turn.
    models.queue("decide", step("report"), step("wait"))
    asyncio.run(coord.receive(HOLDER, update, dedupe_key="routine-update"))
    view = models.m["decide"].seen[-1]
    assert "Cite the new driver's reply" in view["not_done"][0]
    assert any(m["text"] == update for m in view["messages"])
    assert store.case_proposals(MERCHANT, case_id) == proposals
    assert decision_checks(store, case_id) == checks
    assert len(models.m["write_message"].seen) == messages
    assert store.load_case(MERCHANT, case_id).flagged_at is None


def test_optional_merchant_contact_is_used_only_when_asked(staff_case):
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    merchant = person("fixture-merchant-sender")
    assert store.find_thread(merchant) is None
    models.queue("decide", step("ask", ask=[ask("merchant", "What number did the customer give?")]))
    asyncio.run(coord.receive(HOLDER, "The number reached a stranger.", dedupe_key="holder"))
    thread = store.find_thread(merchant)
    assert thread is not None
    assert any(
        "What number did the customer give?" in m.request.text
        for m in store.thread_messages(thread.thread_id)
        if hasattr(m, "request")
    )


def test_missing_merchant_contact_is_a_recorded_gap(staff_case, monkeypatch):
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    original = company.read_order_history

    async def without_contact(request):
        result = await original(request)
        return result.model_copy(
            update={"history": result.history.model_copy(update={"merchant_contact": None})}
        )

    monkeypatch.setattr(company, "read_order_history", without_contact)
    models.queue("decide", step("ask", ask=[ask("merchant", "What number did the customer give?")]))
    report(models)
    asyncio.run(coord.receive(HOLDER, "The number reached a stranger.", dedupe_key="holder"))
    assert store.load_case(MERCHANT, case.case_id).flag_reason == "no_merchant_contact"
    assert store.case_proposals(MERCHANT, case.case_id)
    assert any(e.kind == "contact_unreachable" for e in store.case_trace(MERCHANT, case.case_id))


@pytest.mark.parametrize(
    "status,sequence", [("Delayed", 2), ("Request Cancel", 2), ("Delivered", 1)]
)
def test_watch_cannot_close_on_delay_cancel_request_or_old_step(staff_case, status, sequence):
    from wasel_core.coordination.tools import AgentAction, ToolRefused

    company, store, policy, number, models, messaging, coord, case = quiet(staff_case)
    company.coordination.add_step(number, status, holder=DRIVER, branch_id="current")
    tools = agent_tools(coord, case, company, store, policy)
    with pytest.raises(ToolRefused, match="newer company step"):
        asyncio.run(
            tools._tool_close_case(
                AgentAction(
                    thought="test",
                    tool="close_case",
                    basis="company_step",
                    step_sequence=sequence,
                    reason="An unproven resolution.",
                )
            )
        )
    assert store.load_case(MERCHANT, case.case_id).is_open


def test_history_optional_merchant_contact_round_trips_and_is_scoped(
    company, simulator_settings, simulator_url
):
    from test_coordination_records import BETA, context

    from wasel_core.domain.logistics import CompanyOrderReadRequest
    from wasel_runtime.simulator.client import SimulatorHTTPClient

    number = seed(company, DRIVER, "delay")
    client = SimulatorHTTPClient(simulator_url)
    result = asyncio.run(
        client.read_order_history(
            CompanyOrderReadRequest(company_order_number=number, account_context=context(company))
        )
    )
    assert result.history.merchant_contact == person("fixture-merchant-sender")
    other = company.state.add_portal_order(BETA)
    company.coordination.add_step(other, "Delayed", holder=DRIVER, branch_id="current")
    denied = asyncio.run(
        client.read_order_history(
            CompanyOrderReadRequest(company_order_number=other, account_context=context(company))
        )
    )
    assert denied.history is None


def test_model_calls_select_delay_prompt_and_schema_without_mutating_shared_model():
    import json

    from wasel_core.geography.execution import EvaluationContext, GeographicLimits

    seen = []

    class Model:
        def __init__(self, schema=None):
            self.schema = schema

        def with_schema(self, schema, name):
            return Model(schema)

        async def complete(self, messages, context):
            seen.append((self.schema, messages[0]["content"]))
            return json.dumps(step("wait"))

    original = Model()
    calls = inv.ModelCalls({"decide": original})
    for content in ({"rules_card": "delay"}, {}):
        asyncio.run(
            calls.ask(
                "decide", content, EvaluationContext(GeographicLimits(), None), lambda *a, **k: None
            )
        )
    assert "quiet_wait" in str(seen[0][0])
    assert "new_trigger_after_agreement" in seen[0][1]
    assert seen[1] == (None, inv.PROMPT["decide"])
    assert original.schema is None


def test_restart_repairs_a_watch_with_no_pending_deadline(staff_case):
    company, store, policy, number, models, messaging, coord, case = quiet(staff_case)
    # Simulate interruption between the old deadline transition and scheduling its successor.
    store.cancel_deadlines(MERCHANT, case.case_id, at=company.state.now())
    calls = sum(len(m.seen) for m in models.m.values())
    restarted = models.factory(store, messaging, company, policy, company.state.now)
    assert asyncio.run(restarted.run_due()) == 0
    assert sum(len(m.seen) for m in models.m.values()) == calls
    assert any(
        d.kind == "timeline_check" and d.state == "pending"
        for d in store.case_deadlines(MERCHANT, case.case_id)
    )


def test_delay_holder_stated_unknown_reads_not_confirmed(staff_case):
    """M99 applies to both triggers through the shared reader."""
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    models.queue(
        "read_confirmation",
        {"status": "not_confirmed", "corrections": [], "unconfirmed": ["order_price"]},
    )
    asyncio.run(coord.receive(HOLDER, "I don't know the amount.", dedupe_key="holder"))
    row = next(
        r for r in models.m["decide"].seen[-1]["confirmations"] if r["role"] == "parcel_holder"
    )
    assert row["status"] == "not_confirmed" and row["unconfirmed"] == ["order_price"]


def test_required_report_may_wait_for_an_owed_reply_without_stalling(staff_case):
    """M129 (R161): a saved report reason must not forbid waiting for an answer still owed."""
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "Did it ring with no answer?")]),
        step("report", report_reason="order_change"),  # refused: a reply is owed
        step("wait"),
    )
    asyncio.run(coord.receive(HOLDER, "The customer asked for tomorrow.", dedupe_key="first"))
    current = store.load_case(MERCHANT, case.case_id)
    assert current.flagged_at is None
    assert current.delay_report_required == "order_change"
    assert not store.case_proposals(MERCHANT, case.case_id)

    report(models, "order_change")
    asyncio.run(coord.receive(HOLDER, "It rang, nobody answered.", dedupe_key="second"))
    assert len(store.case_proposals(MERCHANT, case.case_id)) == 1
    assert store.load_case(MERCHANT, case.case_id).flagged_at is None


def test_required_report_still_refuses_wait_when_no_reply_is_owed(staff_case):
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    models.queue("decide", step("wait", report_reason="order_change"))
    report(models, "order_change")
    asyncio.run(coord.receive(HOLDER, "The customer asked for tomorrow.", dedupe_key="only"))
    assert len(store.case_proposals(MERCHANT, case.case_id)) == 1


def test_an_order_change_report_shows_the_decision_needed_in_the_short_message(staff_case):
    """M215 (owner, 2026-11-26): Story 10's short message left out who asked for the concierge
    handover and the Whish payment, which the full report's `decision_needed` held."""
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    needed = (
        "The merchant says the customer paid 60 USD on Whish and asks the driver to collect "
        "nothing; the customer asked the driver to leave the parcel with the concierge."
    )
    models.queue("decide", step("report", report_reason="order_change"))
    payload = dict(REPORT)
    payload["record_and_delay"] = payload.pop("record_and_rejection")
    payload |= {"agreement": "None", "decision_needed": needed}
    models.queue("write_report", payload)
    asyncio.run(coord.receive(HOLDER, "She paid the shop on Whish.", dedupe_key="only"))
    thread = store.find_thread(DELIVERY_MANAGER)
    [short] = [
        m.request.text for m in store.thread_messages(thread.thread_id) if hasattr(m, "request")
    ]
    assert f"Decision needed: {needed}" in short
    assert short.index("What happened:") < short.index("Decision needed:")
    assert short.index("Decision needed:") < short.index("Suggestion:")


def test_a_report_gets_the_record_against_what_the_merchant_submitted(staff_case):
    """M216 (owner, 2026-11-26): Story 11's decider never read the order details, so the report
    could not set the record's 53 USD against the 35 USD the merchant submitted."""
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    current = {
        "customer_name": "Invented Customer",
        "customer_phone": "03 747474",
        "address": "Invented Residence, Beirut",
        "order_price": "53",
        "currency": "USD",
    }
    company.coordination.set_order_details(number, current, current | {"order_price": "35"})
    report(models, "order_change")
    asyncio.run(coord.receive(HOLDER, "She agreed 35, not 53.", dedupe_key="only"))
    seen = models.m["write_report"].seen[-1]
    assert seen["company_record_differences"] == {
        "order_price": {"company_now": "53", "merchant_submitted": "35"}
    }
    thread = store.find_thread(DELIVERY_MANAGER)
    [short] = [
        m.request.text for m in store.thread_messages(thread.thread_id) if hasattr(m, "request")
    ]
    assert "Company record: order price is 53 now; the merchant first submitted 35." in short


def test_a_manager_task_may_read_the_order_details():
    """M216: when the manager asks for the record itself, WASEL can read it."""
    assert "read_order_details" in actions.STAGE_TOOLS["manager_task"]


def test_the_decider_sees_a_new_company_step_wake(staff_case):
    """M134: a timeline move reaches the model as `new_company_step`, not `order_changed`."""
    company, store, policy, number, models, messaging, coord, case = quiet(staff_case)
    company.coordination.add_step(number, "In Warehouse", holder=BRANCH, branch_id="current")
    advance_during_working_hours(company, policy, 25 * 3600)
    asyncio.run(coord.run_due())
    assert models.m["decide"].seen[-1]["wake"]["reason"] == "new_company_step"


def test_the_front_door_hands_a_holders_reply_to_the_real_coordinator(staff_case):
    """CR-1: with no task of their own, a person with an open case reaches coordination."""
    from wasel_core.conversation.front_door import FrontDoor, Incoming
    from wasel_core.coordination.entry import CoordinationFrontEntry
    from wasel_core.memory.topics import SQLiteTopicMemory

    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    entry = CoordinationFrontEntry(coord)
    assert entry.has_open_cases(HOLDER)
    sent = [m for m in store.thread_messages(store.find_thread(HOLDER).thread_id)]
    ours = next(m for m in sent if hasattr(m, "send_result") and m.send_result)
    assert entry.owns_message(HOLDER, ours.send_result.provider_reference)
    door = FrontDoor(SQLiteTopicMemory(store.database), messaging, {}, entry, company.state.now)
    routed = asyncio.run(
        door.receive(Incoming(person=HOLDER, text="I called twice.", dedupe_key="fd-1"))
    )
    assert routed.route == "coordination:attached"


def test_a_busy_merchant_gets_coordinations_question_only_when_free(staff_case):
    """CR-2 with the real coordinator: held behind one notice, no reminder while busy, and
    the merchant's clock restarts when the question is released (CR3, CR4)."""
    from datetime import timedelta

    from wasel_core.conversation.front_door import FrontDoor, Incoming
    from wasel_core.conversation.outbox import ANSWER_NOW, MerchantOutbox
    from wasel_core.conversation.topics import Topic, TopicKind
    from wasel_core.coordination.entry import CoordinationFrontEntry
    from wasel_core.domain.coordination import DeadlineKind
    from wasel_core.memory.topics import SQLiteTopicMemory

    company, store, policy = staff_case
    seed(company, DRIVER, "delay")
    models, messaging = Models(), RecordingMessagingAdapter()
    memory = SQLiteTopicMemory(store.database)
    outbox = MerchantOutbox(messaging, memory, company.state.now)
    coord = models.factory(store, outbox, company, policy, company.state.now)
    merchant = person("fixture-merchant-sender")
    now = company.state.now()
    memory.start(Topic(person=merchant, kind=TopicKind.ORDER, started_at=now, updated_at=now))

    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]))
    models.m["decide"].default = step("wait")
    case = asyncio.run(coord.poll_delays(MERCHANT))[0]
    models.queue("decide", step("ask", ask=[ask("merchant", "What number did the customer give?")]))
    asyncio.run(coord.receive(HOLDER, "The number reached a stranger.", dedupe_key="h1"))
    question = "What number did the customer give?"
    to_merchant = [m for m in messaging.messages if m.recipient == merchant]
    assert len(to_merchant) == 1 and "need" in to_merchant[0].text, "only the notice"
    assert memory.held(merchant) and question in memory.held(merchant)[0][1].text

    company.state.advance(3 * 3600)
    asyncio.run(coord.run_due())
    assert len([m for m in messaging.messages if m.recipient == merchant]) == 1, "no reminder"

    class Order:
        async def save_draft(self, topic):
            return "{}"

    door = FrontDoor(
        memory,
        messaging,
        {TopicKind.ORDER: Order()},
        CoordinationFrontEntry(coord),
        company.state.now,
        outbox=outbox,
    )
    routed = asyncio.run(
        door.receive(Incoming(person=merchant, text="", dedupe_key="m1", choice=ANSWER_NOW))
    )
    assert routed.route == "answer_now"
    assert any(question in m.text for m in messaging.messages if m.recipient == merchant)
    thread = store.find_thread(merchant)
    reminder = next(
        d
        for d in store.case_deadlines(MERCHANT, case.case_id)
        if d.thread_id == thread.thread_id
        and d.kind == DeadlineKind.REMINDER
        and d.state == "pending"
    )
    released_at = company.state.now()
    # M142: a reminder that would fall at night waits for the next morning.
    expected = working_time(released_at + timedelta(hours=2), CoordinationTimings())
    assert abs(reminder.due_at - expected) < timedelta(minutes=1)


def test_coordination_messages_start_with_the_order_and_customer_label(staff_case):
    """CR9: order number and customer name, then a neutral issue word; Arabic until they write."""
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    first = next(m for m in messaging.messages if m.recipient == HOLDER)
    lines = first.text.split("\n")
    at = 1 if lines[0] == "SIMULATED - no real delivery" else 0
    assert lines[at].startswith(f"Order {number}")
    assert lines[at + 1] == "Delivery delay · تأخير التوصيل" and lines[at + 2] == ""
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "Which number did you call?")]))
    asyncio.run(coord.receive(HOLDER, "I called, no answer.", dedupe_key="lbl"))
    later = [m for m in messaging.messages if m.recipient == HOLDER][-1]
    # NC7: later messages to the same person go straight to the point, without the label.
    assert number not in later.text and "Which number did you call?" in later.text


def test_full_delay_report_headings_use_plain_words(staff_case):
    """R193: the full report said "The current holder's account" and "The delay or clock …"."""
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    report(models)
    asyncio.run(coord.receive(HOLDER, "The customer did not answer.", dedupe_key="h1"))
    manager = next(m.recipient for m in messaging.messages if 'Reply "details"' in m.text)
    asyncio.run(coord.receive(manager, "details", dedupe_key="m1"))
    full = messaging.messages[-1].text
    assert "The delay and any agreed step:" in full and "The driver's account:" in full
    assert "current holder" not in full and "delay or clock" not in full


# M146 (R196): merchant updates keep the approved plan and never say "parcel holder".
R196_SAME_DAY = {
    "kind": "change",
    "quote": "The driver should bring the parcel back to Invented Branch today. "
    "We'll assign another driver tomorrow. Nothing changes on the order.",
    "what_happens": "The driver will bring the parcel back to Invented Branch today, and the "
    "branch will assign another driver tomorrow. The order will not change.",
    "who_must_act": ["parcel_holder"],
    "recipient_actions": [
        {"role": "parcel_holder", "request": "Bring the parcel back to Invented Branch today."}
    ],
}
R196_NINE_AM = {
    "kind": "approve",
    "quote": "Yes, have the driver bring the parcel back to Invented Branch tomorrow by 9 a.m.",
    "what_happens": "The parcel holder will bring the parcel back to Invented Branch by 9 a.m. "
    "tomorrow. The branch will arrange onward delivery after it returns, and the order will "
    "stay as it is.",
    "who_must_act": ["parcel_holder"],
    "recipient_actions": [
        {
            "role": "parcel_holder",
            "request": "Please bring the parcel back to Invented Branch by 9 a.m. tomorrow.",
        }
    ],
}


def decide_with(staff_case, *reads, reply=None):
    """Run one manager decision with scripted reads; the writer sends its brief's `need`."""
    _, store, _, _, models, _, coord, case = prepare(staff_case)
    report(models)
    asyncio.run(coord.receive(HOLDER, "I still have the parcel.", dedupe_key="driver"))
    models.queue("read_decision", *reads)

    def write(_):
        brief = models.m["write_message"].seen[-1]
        return {"text": brief["need"], "arabic_text": None if brief["language_known"] else "ترجمة"}

    models.m["write_message"].default = write
    asyncio.run(coord.receive(DELIVERY_MANAGER, reply or reads[0]["quote"], dedupe_key="decision"))
    briefs = {
        brief["to"]: brief for brief in models.m["write_message"].seen if brief["kind"] == "closing"
    }
    sent = [
        message.request.text
        for message in store.case_messages(MERCHANT, case.case_id)
        if isinstance(message, OutboundMessage)
    ]
    return models, store, case, briefs, sent


def only(sent, words):
    (text,) = [text for text in sent if words in text]
    return text


def test_r196_same_day_decision_tells_the_merchant_the_whole_plan(staff_case):
    models, _, _, briefs, sent = decide_with(staff_case, R196_SAME_DAY)
    plan, request = R196_SAME_DAY["what_happens"], "Bring the parcel back to Invented Branch today."
    merchant, driver = briefs["merchant"], briefs["parcel_holder"]
    assert merchant["need"] == plan and merchant["must_act_on_decision"] is False
    assert merchant["others_must_act"] == ["parcel_holder"]
    assert driver["need"] == request and driver["must_act_on_decision"] is True
    assert "Will you do this?" not in only(sent, plan)
    assert f"{request}\n\nWill you do this? Please reply." in only(sent, request)
    writer = inv.prompts_for("delay")["write_message"]
    assert "Leave out steps between WASEL" not in writer
    assert "onward delivery after the parcel returns" in writer
    assert "Ask them to do something only if they must act on it." in writer


def test_r196_nine_am_decision_is_reread_in_everyday_words(staff_case):
    plain = R196_NINE_AM | {
        "what_happens": R196_NINE_AM["what_happens"].replace("The parcel holder", "The driver")
    }
    models, store, case, briefs, sent = decide_with(staff_case, R196_NINE_AM, plain)
    assert len(models.m["read_decision"].seen) == 2
    (read,) = [
        e.data["result"]
        for e in store.case_trace(MERCHANT, case.case_id)
        if e.kind == "call" and e.data.get("name") == "read_decision"
    ]
    assert read["what_happens"] == plain["what_happens"]
    assert briefs["merchant"]["need"] == plain["what_happens"]
    assert only(sent, "The driver will bring the parcel back to Invented Branch by 9 a.m.")
    for text in [b["need"] for b in briefs.values()] + sent:
        assert "parcel holder" not in text.casefold()


def test_branch_owned_plan_names_the_branch_and_asks_nobody(staff_case):
    reply = (
        "Our branch staff will pick it up from the driver this afternoon and give it to another "
        "driver tomorrow morning. Order unchanged."
    )
    decision = (
        "Branch staff will collect the parcel from the driver this afternoon and hand it to "
        "another driver tomorrow morning. The order will not change."
    )
    read = {
        "kind": "change",
        "quote": reply,
        "what_happens": decision,
        "who_must_act": [],
        "recipient_actions": [],
    }
    _, _, _, briefs, sent = decide_with(staff_case, read)
    merchant = briefs["merchant"]
    assert merchant["need"] == decision and merchant["must_act_on_decision"] is False
    assert merchant["others_must_act"] == []
    # The merchant and the driver each get the plan as an update; nobody is asked to act.
    assert len([text for text in sent if decision in text]) == 2
    assert not any("Will you do this?" in text for text in sent)


@pytest.mark.parametrize("field", ["what_happens", "request"])
def test_decision_reads_refuse_system_role_names(field):
    from wasel_core.coordination.investigation import base

    read = {
        "kind": "approve",
        "what_happens": "The driver will bring it to Invented Branch.",
        "who_must_act": ["parcel_holder"],
        "recipient_actions": [{"role": "parcel_holder", "request": "Please bring it back."}],
    }
    base.DecisionRead.model_validate(read)
    if field == "what_happens":
        read["what_happens"] = "The parcel_holder will bring it to Invented Branch."
    else:
        read["recipient_actions"] = [
            {"role": "parcel_holder", "request": "Parcel holder, please bring it back."}
        ]
    with pytest.raises(ValueError, match="everyday words"):
        base.DecisionRead.model_validate(read)


# M147: an approved plan nobody must act on is watched like a promised one; decline closes.
NEW_DRIVER = ParcelHolder(kind="person", reference="driver-9", display_name="Another Driver")
BRANCH_PLAN = (
    "Our branch staff will pick it up from the driver this afternoon and give it to another "
    "driver tomorrow morning. Order unchanged."
)


def transcript(store, case_id):
    """Every message on the case, in order, word for word (for the verification note)."""
    lines = []
    for message in store.case_messages(MERCHANT, case_id):
        who = store.load_thread(message.thread_id).recipient.recipient_reference
        if isinstance(message, OutboundMessage):
            lines.append(f"To {who}: {message.request.text}")
        else:
            lines.append(f"From {who}: {message.text}")
    print("\n".join(lines))
    return lines


# M148: the same decision given after the manager first set the agent a task.
TASK_WORDS = "Ask the driver whether he can come back tomorrow."
TASK_QUESTION = "Can you come back with the parcel tomorrow?"
TASK_ANSWER = "No, I can't come back tomorrow."
PATHS = ["on-report", "after-task"]


def give_task(models, coord):
    """The manager answers the report with a task; the agent asks and tells the manager."""
    models.queue(
        "read_decision",
        {
            "kind": "task",
            "quote": TASK_WORDS,
            "what_happens": None,
            "who_must_act": ["parcel_holder"],
            "task": TASK_WORDS,
            "question_to_manager": None,
        },
    )
    models.queue("decide", step("ask", ask=[ask("parcel_holder", TASK_QUESTION)]), step("wait"))
    asyncio.run(coord.receive(DELIVERY_MANAGER, TASK_WORDS, dedupe_key="task"))
    models.queue(
        "decide",
        step(
            "tell",
            tell={
                "to": "branch_manager",
                "kind": "manager_update",
                "note": f"The driver said: {TASK_ANSWER}",
            },
        ),
        step("wait"),
    )
    asyncio.run(coord.receive(HOLDER, TASK_ANSWER, dedupe_key="task-answer"))


def decided_without_actors(staff_case, read, reply, path="on-report"):
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    report(models)
    asyncio.run(coord.receive(HOLDER, "I still have the parcel.", dedupe_key="driver"))

    def write(_):
        brief = models.m["write_message"].seen[-1]
        return {"text": brief["need"], "arabic_text": None if brief["language_known"] else "ترجمة"}

    models.m["write_message"].default = write
    if path == "after-task":
        give_task(models, coord)
        task_record = store.case_proposals(MERCHANT, case.case_id)[-1]
        assert task_record.state == ProposalState.DECLINED
        assert task_record.decision_words == TASK_WORDS
        decides = len(models.m["decide"].seen)
    models.queue("read_decision", read)
    asyncio.run(coord.receive(DELIVERY_MANAGER, reply, dedupe_key="decision"))
    if path == "after-task":
        assert len(models.m["decide"].seen) == decides  # read as a decision, not by the decider
        task, decided = store.case_proposals(MERCHANT, case.case_id)
        assert task == task_record  # the task's record is kept as it was
        assert decided.decision_words == read["quote"] and decided.text == task.text
        trace = store.case_trace(MERCHANT, case.case_id)
        (after,) = [e for e in trace if e.kind == "open_decision_after_task"]
        assert after.data["proposal_id"] == str(decided.proposal_id)
    return company, store, number, models, coord, case.case_id


def branch_plan(staff_case, path="on-report"):
    company = staff_case[0]
    tomorrow = company.state.now().astimezone(BEIRUT).date() + timedelta(days=1)
    read = {
        "kind": "change",
        "quote": BRANCH_PLAN,
        "what_happens": "Branch staff will collect the parcel from the driver this afternoon "
        "and hand it to another driver tomorrow morning. The order will not change.",
        "who_must_act": [],
        "recipient_actions": [],
        "latest": f"{tomorrow.isoformat()} 12:00",
        "time_words": "tomorrow morning",
    }
    values = decided_without_actors(staff_case, read, BRANCH_PLAN, path)
    return (*values, tomorrow)


@pytest.mark.parametrize("path", PATHS)
def test_branch_owned_plan_stays_open_with_a_watch_and_closes_on_the_handoff(staff_case, path):
    company, store, number, models, coord, case_id, tomorrow = branch_plan(staff_case, path)
    assert models.m["read_decision"].seen[-1]["now_local"]
    case = store.load_case(MERCHANT, case_id)
    assert case.is_open and case.flagged_at is None
    trace = store.case_trace(MERCHANT, case_id)
    decided = store.case_proposals(MERCHANT, case_id)[-1]
    (started,) = [e for e in trace if e.kind == "decision_watch_started"]
    assert started.data["step_sequence"] == 1
    assert started.data["proposal_id"] == str(decided.proposal_id)
    (check_set,) = [e for e in trace if e.kind == "decision_check_set"]
    assert check_set.data["time_words"] == "tomorrow morning"
    (check,) = decision_checks(store, case_id)
    assert check.state == DeadlineState.PENDING
    assert check.due_at == datetime.combine(tomorrow, time(12, 30), BEIRUT)
    assert not store.case_commitments(MERCHANT, case_id)
    sent = transcript(store, case_id)
    assert not any("Will you do this?" in line for line in sent)

    company.coordination.add_step(number, "In Warehouse", holder=BRANCH, branch_id="current")
    handoff = company.coordination.add_step(
        number, "Picked Up", holder=NEW_DRIVER, branch_id="current"
    ).sequence
    models.queue(
        "read_decision_step",
        {"done": True, "step_sequence": handoff, "why": "Another driver picked it up."},
    )
    decides = len(models.m["decide"].seen)
    advance_to(company, check.due_at)
    asyncio.run(coord.run_due())
    case = store.load_case(MERCHANT, case_id)
    assert not case.is_open and f"company step {handoff}" in case.closure_reason
    assert models.m["read_decision_step"].seen[-1]["decision"] == BRANCH_PLAN
    assert len(models.m["decide"].seen) == decides  # judged by the step reader, no follow-up
    transcript(store, case_id)


@pytest.mark.parametrize("path", PATHS)
def test_branch_owned_plan_overdue_asks_the_driver_and_reports_anew(staff_case, path):
    company, store, number, models, coord, case_id, _ = branch_plan(staff_case, path)
    (check,) = decision_checks(store, case_id)
    before = transcript(store, case_id)
    question = "Did branch staff collect the parcel from you yesterday afternoon?"
    models.queue("decide", step("ask", ask=[ask("parcel_holder", question)]), step("wait"))
    advance_to(company, check.due_at)
    asyncio.run(coord.run_due())
    view = models.m["decide"].seen[-2]
    assert view["wake"]["reason"] == "decided_step_due_no_company_update"
    assert view["stage"] == "following_up"
    assert "manager_instruction" not in view  # M148: the task is over once the manager decided
    assert store.load_case(MERCHANT, case_id).is_open
    after = transcript(store, case_id)
    new = after[len(before) :]
    assert len(new) == 1 and new[0].startswith(f"To {HOLDER.recipient_reference}:")
    assert question in new[0]

    proposals = len(store.case_proposals(MERCHANT, case_id))
    reply = "Nobody from the branch came. I still have the parcel."
    models.queue("decide", step("report"))
    payload = dict(REPORT)
    payload.pop("record_and_rejection")
    models.queue(
        "write_report",
        payload
        | {
            "record_and_delay": "The company record still shows a delay.",
            "agreement": "None",
            "driver_account": f"The driver says: {reply}",
            "cause": "Branch staff did not collect the parcel as decided.",
            "suggestion": "Decide how the parcel reaches another driver.",
        },
    )
    asyncio.run(coord.receive(HOLDER, reply, dedupe_key="overdue-reply"))
    assert models.m["decide"].seen[-1]["stage"] == "following_up"
    assert models.m["write_report"].seen[-1]["earlier_decision"]["decision"] == BRANCH_PLAN
    *_, pending = store.case_proposals(MERCHANT, case_id)
    assert len(store.case_proposals(MERCHANT, case_id)) == proposals + 1
    assert pending.state == ProposalState.PENDING
    final = transcript(store, case_id)
    merchant = f"To {person('fixture-merchant-sender').recipient_reference}:"
    assert not any(line.startswith(merchant) for line in final[len(before) :])
    assert any(
        line.startswith(f"To {DELIVERY_MANAGER.recipient_reference}:")
        and "Decide how the parcel reaches another driver." in line
        for line in final[len(after) :]
    )


NUDGE = "Nobody has been asked to act on this decision"


@pytest.mark.parametrize("path", PATHS)
def test_a_watched_plan_follow_up_waits_without_the_who_acts_nudge(staff_case, path):
    # M149 (R198): the M32 nudge fired during the follow-up of a watched plan nobody acts on.
    company, store, number, models, coord, case_id, _ = branch_plan(staff_case, path)
    (check,) = decision_checks(store, case_id)
    question = "Did branch staff collect the parcel from you yesterday afternoon?"
    decides = len(models.m["decide"].seen)
    models.queue("decide", step("ask", ask=[ask("parcel_holder", question)]), step("wait"))
    advance_to(company, check.due_at)
    asyncio.run(coord.run_due())
    assert len(models.m["decide"].seen) == decides + 2  # the wait was accepted at once
    trace = store.case_trace(MERCHANT, case_id)
    assert not any(NUDGE in str(event.data) for event in trace)


@pytest.mark.parametrize("path", PATHS)
def test_unreachable_branch_staff_are_refused_with_what_to_do_instead(staff_case, path):
    # M151 (R200): the follow-up asked branch staff, who do not hold the parcel and have no
    # contact; the bare "No contact" refusal did not say what to do, and it was tried again.
    company, store, number, models, coord, case_id, _ = branch_plan(staff_case, path)
    (check,) = decision_checks(store, case_id)
    question = "Did branch staff collect the parcel from you yesterday afternoon?"
    decides = len(models.m["decide"].seen)
    models.queue(
        "decide",
        step("ask", ask=[ask("branch_staff", "Did you collect the parcel from the driver?")]),
        step("ask", ask=[ask("parcel_holder", question)]),
        step("wait"),
    )
    before = transcript(store, case_id)
    advance_to(company, check.due_at)
    asyncio.run(coord.run_due())
    views = models.m["decide"].seen[decides:]
    assert "branch_staff" not in views[0]["people"]
    refusal = views[1]["not_done"][0]
    assert refusal.startswith("No contact for branch_staff: they cannot be contacted")
    assert "in the report as unknown" in refusal
    new = transcript(store, case_id)[len(before) :]
    assert len(new) == 1 and new[0].startswith(f"To {HOLDER.recipient_reference}:")


def test_a_report_during_a_manager_task_is_refused_and_the_decision_is_read_after_it(staff_case):
    # M149 (R197): after telling the manager the task's answer, the decider reported again, so
    # the manager's decision was read on that report instead of after the task (M148).
    company, store, policy, number, models, messaging, coord, case = prepare(staff_case)
    report(models, "cannot_or_silent")
    asyncio.run(coord.receive(HOLDER, "I still have the parcel.", dedupe_key="driver"))
    assert store.load_case(MERCHANT, case.case_id).delay_report_required == "cannot_or_silent"

    def write(_):
        brief = models.m["write_message"].seen[-1]
        return {"text": brief["need"], "arabic_text": None if brief["language_known"] else "ترجمة"}

    models.m["write_message"].default = write
    models.queue(
        "read_decision",
        {
            "kind": "task",
            "quote": TASK_WORDS,
            "what_happens": None,
            "who_must_act": ["parcel_holder"],
            "task": TASK_WORDS,
            "question_to_manager": None,
        },
    )
    models.queue("decide", step("ask", ask=[ask("parcel_holder", TASK_QUESTION)]), step("wait"))
    asyncio.run(coord.receive(DELIVERY_MANAGER, TASK_WORDS, dedupe_key="task"))
    reports = len(models.m["write_report"].seen)
    models.queue(
        "decide",
        step(
            "tell",
            tell={
                "to": "branch_manager",
                "kind": "manager_update",
                "note": f"The driver said: {TASK_ANSWER}",
            },
        ),
        step("report", report_reason="cannot_or_silent"),
        step("wait"),
    )
    asyncio.run(coord.receive(HOLDER, TASK_ANSWER, dedupe_key="task-answer"))
    views = models.m["decide"].seen[-3:]
    assert all(view["manager_instruction"] == TASK_WORDS for view in views)
    assert all("report_required" not in view for view in views)
    assert any("Do not report again" in item for item in views[-1]["not_done"])
    assert len(models.m["write_report"].seen) == reports  # no second report
    (task,) = store.case_proposals(MERCHANT, case.case_id)
    assert task.decision_words == TASK_WORDS

    # So the manager's decision is read after the task and saved as its own record.
    decides = len(models.m["decide"].seen)
    read = {
        "kind": "change",
        "quote": BRANCH_PLAN,
        "what_happens": "Branch staff will collect the parcel from the driver this afternoon.",
        "who_must_act": [],
        "recipient_actions": [],
        "latest": None,
        "time_words": None,
    }
    models.queue("read_decision", read)
    asyncio.run(coord.receive(DELIVERY_MANAGER, BRANCH_PLAN, dedupe_key="decision"))
    assert len(models.m["decide"].seen) == decides
    trace = store.case_trace(MERCHANT, case.case_id)
    assert any(e.kind == "open_decision_after_task" for e in trace)
    _, decided = store.case_proposals(MERCHANT, case.case_id)
    assert decided.decision_words == BRANCH_PLAN


@pytest.mark.parametrize(
    "words",
    ["No, leave the order as it is.", "I'll handle this one myself."],
    ids=["decline", "manager-takes-over"],
)
@pytest.mark.parametrize("path", PATHS)
def test_decline_or_takeover_still_closes_at_once(staff_case, words, path):
    read = {
        "kind": "decline",
        "quote": words,
        "what_happens": "The Branch Manager will handle this.",
        "who_must_act": [],
        "recipient_actions": [],
    }
    _, store, _, _, _, case_id = decided_without_actors(staff_case, read, words, path)
    case = store.load_case(MERCHANT, case_id)
    assert not case.is_open and words in case.closure_reason
    assert not decision_checks(store, case_id)
    trace = store.case_trace(MERCHANT, case_id)
    assert not any(e.kind == "decision_watch_started" for e in trace)
    transcript(store, case_id)


def test_after_a_task_someone_who_must_act_is_asked_and_watched_on_the_yes(staff_case):
    # M148: a decision after a task asks the driver for a yes, as one on the report does.
    company = staff_case[0]
    day = company.state.now().astimezone(BEIRUT).date() + timedelta(days=1)
    advance_to(company, datetime.combine(day, time(8), BEIRUT))
    _, store, _, _, models, _, coord, case = prepare(staff_case)
    report(models)
    asyncio.run(coord.receive(HOLDER, "I still have the parcel.", dedupe_key="driver"))

    def write(_):
        brief = models.m["write_message"].seen[-1]
        return {"text": brief["need"], "arabic_text": None if brief["language_known"] else "ترجمة"}

    models.m["write_message"].default = write
    give_task(models, coord)
    decision, request = approve_return(models, coord, 9)
    _, decided = store.case_proposals(MERCHANT, case.case_id)
    assert decided.state == ProposalState.APPROVED and decided.decision_words == decision
    (commitment,) = store.case_commitments(MERCHANT, case.case_id)
    assert commitment.proposal_id == decided.proposal_id and commitment.state == "awaiting"
    sent = transcript(store, case.case_id)
    driver = [line for line in sent if line.startswith(f"To {HOLDER.recipient_reference}:")]
    assert request in driver[-1] and "Will you do this? Please reply." in driver[-1]
    assert store.load_case(MERCHANT, case.case_id).is_open
    assert not decision_checks(store, case.case_id)  # no watch before the yes

    confirm_return(models, coord, day, 9)
    assert models.m["read_follow_through"].seen[-1]["decision"] == decision
    trace = store.case_trace(MERCHANT, case.case_id)
    (started,) = [e for e in trace if e.kind == "decision_watch_started"]
    assert started.data["proposal_id"] == str(decided.proposal_id)
    (check,) = decision_checks(store, case.case_id)
    assert check.state == DeadlineState.PENDING
    assert check.due_at == datetime.combine(day, time(9, 30), BEIRUT)
    assert store.load_case(MERCHANT, case.case_id).is_open
    transcript(store, case.case_id)


def test_decision_after_task_record_is_saved_once_and_only_on_the_task(staff_case):
    # M148: the store keeps the task's record, saves the decision once, and refuses other records.
    _, store, _, _, _, case_id, _ = branch_plan(staff_case, "after-task")
    task, decided = store.case_proposals(MERCHANT, case_id)
    again = {
        "state": ProposalState.CHANGED,
        "decided_by": decided.decided_by,
        "decided_at_step": decided.decided_at_step,
        "at": decided.decided_at,
        "decision_words": decided.decision_words,
    }
    same = store.decide_after_task(
        MERCHANT, task.proposal_id, decision_message_id=decided.decision_message_id, **again
    )
    assert same == decided and len(store.case_proposals(MERCHANT, case_id)) == 2
    with pytest.raises(MemoryConflict, match="newer report"):
        store.decide_after_task(MERCHANT, task.proposal_id, decision_message_id=uuid4(), **again)
    with pytest.raises(MemoryConflict, match="not set aside"):
        store.decide_after_task(MERCHANT, decided.proposal_id, decision_message_id=uuid4(), **again)
