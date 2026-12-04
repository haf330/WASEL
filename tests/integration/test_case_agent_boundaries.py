"""Offline regression tests for case-agent quiet watch, verified reads, and wake dedupe.

Uses synthetic orders and scripted models only (zero provider calls, zero story files).
"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import uuid4

import investigation_support as tool
import pytest
from test_case_agent_wake import Scripted, calls

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.case_agent.plug import CaseAgentCoordinator, CaseAgentLoop
from wasel_core.coordination.timing import BEIRUT
from wasel_core.domain.coordination import (
    CaseTrigger,
    CoordinationTrigger,
    DeadlineKind,
    DeadlineState,
)
from wasel_core.domain.logistics import (
    CompanyOrderDetailsResult,
    CompanyOrderHistoryResult,
    LogisticsReadStatus,
)
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.settings import FilePolicy
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.state import SimulatorState


def _env(tmp_path, name="case"):
    folder = tmp_path / name
    folder.mkdir(parents=True)
    settings = tool.settings_in(folder)
    SimulatorState.initialize(settings.simulator_database)
    company = SimulatedCompany(settings)
    SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
    policy = FilePolicy(settings).get_policy()
    store = SQLiteCoordinationStore(
        SQLiteDatabase(settings.application_database, dataset="synthetic")
    )
    messaging = RecordingMessagingAdapter()
    return company, policy, store, messaging


def _add_delay_order(company: SimulatedCompany, reason: str) -> str:
    number = company.state.add_portal_order(tool.MERCHANT)
    company.coordination.set_delivery_branch(number, tool.BRANCH)
    company.coordination.set_order_details(
        number,
        tool.BASE_DETAILS | {"customer_name": "Synthetic Customer", "customer_phone": "03 111222"},
        tool.BASE_DETAILS | {"customer_name": "Synthetic Customer", "customer_phone": "03 111222"},
    )
    company.coordination.add_step(
        number,
        "Picked Up",
        holder=tool.HOLDERS["driver"],
        detail="To Be Delivered",
        branch_id=tool.BRANCH,
    )
    company.state.advance(3600)
    company.coordination.add_step(
        number,
        "Delayed",
        holder=tool.HOLDERS["driver"],
        reason=reason,
        branch_id=tool.BRANCH,
    )
    return number


def _add_rejected_order(company: SimulatedCompany) -> str:
    return tool.add_order(company, tool.find_case("no-answer-bad-hour"))


def _coord(store, messaging, company, policy, model, reader=None):
    return CaseAgentCoordinator(
        store,
        messaging,
        company,
        policy,
        lambda m: CaseAgentLoop(
            store, m, company, policy, model, clock=company.state.now, reader=reader
        ),
        actor_reference=tool.ACTOR,
        clock=company.state.now,
    )


@pytest.fixture(autouse=True)
def fixed_beirut_time(monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 3, 10, 14, tzinfo=BEIRUT).astimezone(tz)

    monkeypatch.setattr("wasel_runtime.simulator.state.datetime", FixedClock)

    def advance_to(company, day, hour, minute=0):
        target = datetime(2026, 12, day, hour, minute, tzinfo=BEIRUT)
        company.state.advance(int((target - company.state.now()).total_seconds()))
        assert company.state.now() == target

    return advance_to


def _ask_for_a_new_time(messages):
    view = json.loads(messages[1]["content"])
    driver = next(p for p in view["people"] if p["role"] == "driver")
    return calls(
        (
            "send_message",
            {
                "to": driver["id"],
                "text": "When can you next try?",
                "purpose": "ask",
                "expects": "fact",
            },
        ),
        ("wake_me", {"on_reply_from": driver["id"], "why": "waiting for a time"}),
    )


@pytest.mark.parametrize("delivered_overnight", [False, True])
def test_clock_jump_defers_the_timed_follow_up_to_opening(
    tmp_path, fixed_beirut_time, delivered_overnight
):
    company, policy, store, messaging = _env(tmp_path)
    number = _add_delay_order(company, "No Answer لم يرد")
    model = Scripted()
    model.queue(calls(("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "check"})))
    coord = _coord(store, messaging, company, policy, model)
    try:
        case = asyncio.run(coord.poll_delays(tool.MERCHANT))[0]
        opening = datetime(2026, 12, 4, 8, tzinfo=BEIRUT)
        fixed_beirut_time(company, 4, 1, 14)
        assert asyncio.run(coord.run_due()) == 0
        assert asyncio.run(coord.run_due()) == 0
        pending = [
            d for d in store.case_deadlines(tool.MERCHANT, case.case_id) if d.state == "pending"
        ]
        assert len(pending) == 1 and pending[0].due_at == opening
        assert len(model.seen) == 1 and not messaging.messages

        if delivered_overnight:
            company.coordination.add_step(
                number, "Delivered", holder=tool.HOLDERS["driver"], branch_id=tool.BRANCH
            )

        def morning(messages):
            view = json.loads(messages[1]["content"])
            last = view["steps"][-1]
            if delivered_overnight:
                assert last["status"] == "Delivered"
                return calls(("close_case", {"step": last["number"]}))
            return _ask_for_a_new_time(messages)

        model.queue(morning)
        fixed_beirut_time(company, 4, 8)
        assert asyncio.run(coord.run_due()) == 1
        assert asyncio.run(coord.run_due()) == 0
        assert len(model.seen) == 2
        assert len(messaging.messages) == (0 if delivered_overnight else 1)
        assert store.load_case(tool.MERCHANT, case.case_id).is_open is not delivered_overnight
    finally:
        coord.close()


def test_overnight_no_action_clock_waits_for_opening(tmp_path, fixed_beirut_time):
    # Moustafa, 2026-12-03: a +1 day Playground jump to 02:23 made the 72-hour no-action
    # clock overdue, and the case messaged people at 02:23 because the alarm was handled
    # like a new company event.
    company, policy, store, messaging = _env(tmp_path)
    _add_delay_order(company, "No Answer لم يرد")
    model = Scripted()
    model.queue(
        calls(
            (
                "wake_me",
                {"at": {"day": "2026-12-08", "kind": "by", "clock": "12:00"}, "why": "check"},
            )
        )
    )
    coord = _coord(store, messaging, company, policy, model)
    try:
        case = asyncio.run(coord.poll_delays(tool.MERCHANT))[0]
        fixed_beirut_time(company, 7, 2, 23)
        asyncio.run(coord.check_clocks(tool.MERCHANT))
        triggers = store.case_triggers(tool.MERCHANT, case.case_id)
        assert [t.trigger for t in triggers][-1] == CaseTrigger.NO_ACTION_LIMIT
        assert asyncio.run(coord.run_due()) == 0
        assert len(model.seen) == 1 and not messaging.messages
        (alarm,) = [
            d
            for d in store.case_deadlines(tool.MERCHANT, case.case_id)
            if d.state == "pending" and d.kind == DeadlineKind.WAKE
        ]
        assert alarm.scheduled_follow_up
        assert alarm.due_at == datetime(2026, 12, 7, 8, tzinfo=BEIRUT)

        model.queue(_ask_for_a_new_time)
        fixed_beirut_time(company, 7, 8)
        assert asyncio.run(coord.run_due()) == 1
        assert len(model.seen) == 2 and len(messaging.messages) == 1
    finally:
        coord.close()


@pytest.mark.parametrize("new_company_event", [False, True])
def test_follow_up_crossing_closing_is_held_before_claim(
    tmp_path, fixed_beirut_time, new_company_event
):
    company, policy, store, messaging = _env(tmp_path)
    number = _add_delay_order(company, "No Answer لم يرد")

    def after_closing(messages):
        fixed_beirut_time(company, 3, 21)
        return _ask_for_a_new_time(messages)

    model = Scripted()
    model.queue(
        calls(("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "check"})),
        after_closing,
        _ask_for_a_new_time,
    )
    coord = _coord(store, messaging, company, policy, model)
    try:
        case = asyncio.run(coord.poll_delays(tool.MERCHANT))[0]
        fixed_beirut_time(company, 3, 20, 59)
        asyncio.run(coord.run_due())
        assert not store.case_messages(tool.MERCHANT, case.case_id)
        assert not messaging.messages
        pending = [
            d for d in store.case_deadlines(tool.MERCHANT, case.case_id) if d.state == "pending"
        ]
        assert len(pending) == 1 and pending[0].kind == DeadlineKind.WAKE
        assert pending[0].scheduled_follow_up
        assert pending[0].due_at == datetime(2026, 12, 4, 8, tzinfo=BEIRUT)

        coord.close()
        coord = _coord(store, messaging, company, policy, model)
        if new_company_event:
            company.coordination.add_step(
                number,
                "Picked Up",
                holder=tool.HOLDERS["driver"],
                detail="To Be Delivered",
                branch_id=tool.BRANCH,
            )
            assert asyncio.run(coord.wake_for_order_change(tool.MERCHANT, number))
        else:
            fixed_beirut_time(company, 4, 8)
        asyncio.run(coord.run_due())
        assert len(messaging.messages) == 1 and len(model.seen) == 3
    finally:
        coord.close()


@pytest.mark.parametrize(
    "reason",
    ["Transfer تحويل لمنطقة اخرى", "Request Postpone طلب تأجيل"],
)
def test_low_risk_first_delay_starts_quiet_watch_without_model_call(tmp_path, reason):
    company, policy, store, messaging = _env(tmp_path)
    _add_delay_order(company, reason)
    model = Scripted()
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_delays(tool.MERCHANT))
        cid = opened[0].case_id
        case = store.load_case(tool.MERCHANT, cid)
        kinds = [e.kind for e in store.case_trace(tool.MERCHANT, cid)]
        assert len(model.seen) == 0
        assert case.delay_watch is not None and case.delay_watch.quiet is True
        assert "quiet_watch_started" in kinds
    finally:
        coord.close()


def test_high_risk_first_delay_calls_case_agent_immediately(tmp_path):
    company, policy, store, messaging = _env(tmp_path)
    _add_delay_order(company, "No Answer لم يرد")
    model = Scripted()
    model.queue(calls(("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "wait"})))
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_delays(tool.MERCHANT))
        case = store.load_case(tool.MERCHANT, opened[0].case_id)
        assert len(model.seen) == 1
        assert case.delay_watch is None
    finally:
        coord.close()


@pytest.mark.parametrize("closing_status", ["Delivered", "Delivered & Return"])
def test_quiet_watch_closes_in_code_on_delivery_without_model_call(tmp_path, closing_status):
    company, policy, store, messaging = _env(tmp_path)
    number = _add_delay_order(company, "Transfer تحويل لمنطقة اخرى")
    model = Scripted()
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_delays(tool.MERCHANT))
        cid = opened[0].case_id
        company.state.advance(2 * 3600)
        company.coordination.add_step(
            number, closing_status, holder=tool.HOLDERS["driver"], branch_id=tool.BRANCH
        )
        assert asyncio.run(coord.wake_for_order_change(tool.MERCHANT, number)) is True
        case = store.load_case(tool.MERCHANT, cid)
        kinds = [e.kind for e in store.case_trace(tool.MERCHANT, cid)]
        assert len(model.seen) == 0
        assert not case.is_open
        assert "quiet_watch_closed" in kinds
    finally:
        coord.close()


def test_quiet_watch_extends_once_on_new_attempt_and_wakes_agent_at_72h(tmp_path):
    company, policy, store, messaging = _env(tmp_path)
    number = _add_delay_order(company, "Request Postpone طلب تأجيل")
    model = Scripted()
    model.queue(calls(("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "investigate"})))
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_delays(tool.MERCHANT))
        cid = opened[0].case_id
        company.state.advance(12 * 3600)
        company.coordination.add_step(
            number,
            "Picked Up",
            holder=tool.HOLDERS["driver"],
            detail="To Be Delivered",
            branch_id=tool.BRANCH,
        )
        company.state.advance(36 * 3600 + 60)
        asyncio.run(coord.run_due())
        kinds_48 = [e.kind for e in store.case_trace(tool.MERCHANT, cid)]
        assert "quiet_watch_extended" in kinds_48
        assert len(model.seen) == 0

        company.state.advance(24 * 3600 + 60)
        asyncio.run(coord.run_due())
        kinds_72 = [e.kind for e in store.case_trace(tool.MERCHANT, cid)]
        assert "quiet_watch_ended" in kinds_72
        assert len(model.seen) == 1
    finally:
        coord.close()


@pytest.mark.parametrize("interrupt_status", ["Delayed", "Request Cancel"])
def test_quiet_watch_ends_and_wakes_case_agent_on_new_delay_or_cancel(tmp_path, interrupt_status):
    company, policy, store, messaging = _env(tmp_path)
    number = _add_delay_order(company, "Transfer تحويل لمنطقة اخرى")
    model = Scripted()
    model.queue(calls(("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "investigate"})))
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_delays(tool.MERCHANT))
        cid = opened[0].case_id
        company.state.advance(3 * 3600)
        company.coordination.add_step(
            number,
            interrupt_status,
            holder=tool.HOLDERS["driver"],
            reason="No Answer لم يرد",
            branch_id=tool.BRANCH,
        )
        asyncio.run(coord.wake_for_order_change(tool.MERCHANT, number))
        case = store.load_case(tool.MERCHANT, cid)
        kinds = [e.kind for e in store.case_trace(tool.MERCHANT, cid)]
        assert "quiet_watch_ended" in kinds
        assert case.delay_watch is None
        assert len(model.seen) == 1
    finally:
        coord.close()


@pytest.mark.parametrize("timer_kind", ["promise", "wake"])
def test_own_timers_block_when_company_is_down_and_recover_to_close(tmp_path, timer_kind):
    company, policy, store, messaging = _env(tmp_path)
    number = _add_rejected_order(company)

    def wake_1(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": "What happened on the attempt?",
                    "purpose": "ask",
                    "expects": "fact",
                },
            ),
            ("wake_me", {"on_reply_from": driver["id"], "why": "waiting"}),
        )

    def wake_2(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        if timer_kind == "promise":
            return calls(
                (
                    "watch_promise",
                    {
                        "person": driver["id"],
                        "step": "Deliver in 60m",
                        "message": driver["conversation"][-1]["number"],
                        "quote": "I will deliver in 60 minutes.",
                        "by": {"kind": "in", "minutes": 60},
                    },
                ),
                ("wake_me", {"on_reply_from": driver["id"], "why": "watching"}),
            )
        return calls(("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "check later"}))

    seen_reasons = []

    def wake_3(messages):
        view = json.loads(messages[1]["content"])
        seen_reasons.append(view["woken_because"])
        latest = view["steps"][-1]
        assert latest["status"] == "Delivered"
        return calls(("close_case", {"step": latest["number"]}))

    model = Scripted()
    model.queue(wake_1, wake_2, wake_3)
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_rejections(tool.MERCHANT))
        cid = opened[0].case_id
        asyncio.run(
            coord.receive(
                tool.person("driver"),
                "I will deliver in 60 minutes.",
                dedupe_key=str(uuid4()),
            )
        )
        company.state.advance(2 * 3600)
        now = company.state.now()
        company.coordination.set_outages(
            [(now - timedelta(minutes=10), now + timedelta(minutes=10))]
        )

        handled_outage = asyncio.run(coord.run_due())
        case_outage = store.load_case(tool.MERCHANT, cid)
        kinds_outage = [e.kind for e in store.case_trace(tool.MERCHANT, cid)]
        pending_check = [
            d
            for d in store.case_deadlines(tool.MERCHANT, cid)
            if d.state == DeadlineState.PENDING and (d.note or "").startswith(f"{timer_kind}:")
        ]
        assert handled_outage == 0
        assert case_outage.flag_reason == "company_unreachable"
        assert "deadline_blocked" in kinds_outage
        assert "deadline_fired" not in kinds_outage
        assert len(pending_check) == 1

        company.state.advance(15 * 60)
        company.coordination.add_step(
            number, "Delivered", holder=tool.HOLDERS["driver"], branch_id=tool.BRANCH
        )
        handled_recover = asyncio.run(coord.run_due())
        case_recover = store.load_case(tool.MERCHANT, cid)
        kinds_recover = [e.kind for e in store.case_trace(tool.MERCHANT, cid)]
        assert handled_recover == 1
        assert "company_back" in kinds_recover
        assert "deadline_fired" in kinds_recover
        assert seen_reasons == [f"{timer_kind}_time_reached"]
        assert case_recover.flag_reason is None
        assert not case_recover.is_open
    finally:
        coord.close()


def test_mid_wake_company_read_failure_does_not_act_on_stale_history_and_recovers(tmp_path):
    company, policy, store, messaging = _env(tmp_path)
    _add_rejected_order(company)
    orig_history = company.read_order_history
    orig_details = company.read_order_details
    outage = {"active": False, "history_calls": 0}

    async def guarded_history(request):
        outage["history_calls"] += 1
        # Call 1 is CaseCoordinator._wake_traced's initial read; fail starting at call 2.
        if outage["active"] or outage["history_calls"] == 2:
            return CompanyOrderHistoryResult(
                company_order_number=request.company_order_number,
                input_fingerprint=request.fingerprint(),
                evaluated_at=company.state.now(),
                status=LogisticsReadStatus.TEMPORARILY_UNAVAILABLE,
                reason="mid-wake outage",
                history=None,
            )
        return await orig_history(request)

    async def mismatched_details(request):
        if outage["history_calls"] == 1:
            return CompanyOrderDetailsResult(
                company_order_number=request.company_order_number,
                input_fingerprint=request.fingerprint(),
                evaluated_at=company.state.now(),
                status=LogisticsReadStatus.TEMPORARILY_UNAVAILABLE,
                reason="details outage",
                details=None,
            )
        return await orig_details(request)

    company.read_order_history = guarded_history
    company.read_order_details = mismatched_details

    def step_1(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            ("read_order", {}),
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": "What happened on this trip?",
                    "purpose": "ask",
                    "expects": "fact",
                },
            ),
            ("wake_me", {"on_reply_from": driver["id"], "why": "waiting"}),
        )

    model = Scripted()
    model.queue(step_1, step_1)
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_rejections(tool.MERCHANT))
        cid = opened[0].case_id
        case_after_fail = store.load_case(tool.MERCHANT, cid)
        assert len(messaging.messages) == 0
        assert len(model.seen) == 0  # initial CaseWake._file failed before model was called
        assert case_after_fail.flag_reason == "company_unreachable"

        # Repeated read failures keep retrying past 3 attempts without giving up.
        outage["active"] = True
        for _i in range(4):
            company.state.advance(60 * 60)
            asyncio.run(coord.run_due())
        assert store.load_case(tool.MERCHANT, cid).flag_reason == "company_unreachable"
        assert len(messaging.messages) == 0

        # Recovery resumes the same wake id and now reads & sends cleanly.
        outage["active"] = False
        company.state.advance(60 * 60)
        asyncio.run(coord.run_due())
        case_recovered = store.load_case(tool.MERCHANT, cid)
        starts = [
            e.data for e in store.case_trace(tool.MERCHANT, cid) if e.kind == "case_wake_started"
        ]
        assert case_recovered.flag_reason is None
        assert len(messaging.messages) == 1
        assert len(starts) == 2 and starts[0]["wake"] == starts[1]["wake"] and starts[1]["resumed"]
    finally:
        coord.close()


def test_mid_wake_read_failure_after_step_1_prevents_stale_action(tmp_path):
    company, policy, store, messaging = _env(tmp_path)
    _add_rejected_order(company)
    orig_history = company.read_order_history
    state = {"calls": 0, "fail_after_first_step": True}

    async def fail_mid_wake(request):
        state["calls"] += 1
        # Call 1: _wake_traced; Call 2: initial CaseWake._file; Call 3+: fail during step 1.
        if state["fail_after_first_step"] and state["calls"] >= 3:
            return CompanyOrderHistoryResult(
                company_order_number=request.company_order_number,
                input_fingerprint=request.fingerprint(),
                evaluated_at=company.state.now(),
                status=LogisticsReadStatus.TEMPORARILY_UNAVAILABLE,
                reason="mid-step outage",
                history=None,
            )
        return await orig_history(request)

    company.read_order_history = fail_mid_wake

    def send_ask(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": "What happened on this trip?",
                    "purpose": "ask",
                    "expects": "fact",
                },
            ),
            ("wake_me", {"on_reply_from": driver["id"], "why": "waiting"}),
        )

    model = Scripted()
    model.queue(send_ask, send_ask)
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_rejections(tool.MERCHANT))
        cid = opened[0].case_id
        assert len(messaging.messages) == 0
        assert store.load_case(tool.MERCHANT, cid).flag_reason == "company_unreachable"

        state["fail_after_first_step"] = False
        company.state.advance(15 * 60)
        asyncio.run(coord.run_due())
        assert store.load_case(tool.MERCHANT, cid).flag_reason is None
        assert len(messaging.messages) == 1
    finally:
        coord.close()


@pytest.mark.parametrize("via_receive", [False, True])
def test_mid_wake_inbound_reply_consumed_by_case_wake_does_not_rewake(tmp_path, via_receive):
    company, policy, store, messaging = _env(tmp_path)
    _add_rejected_order(company)
    state = {"cid": None}

    def wake_1(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": "What happened on this trip?",
                    "purpose": "ask",
                    "expects": "fact",
                },
            ),
            ("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "check later"}),
        )

    def wake_2_step_1_reply_arrives(messages):
        cid = state["cid"]
        if via_receive:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(
                    asyncio.run,
                    coord.receive_attributed(
                        tool.person("driver"),
                        "Nobody answered at 10.",
                        dedupe_key=str(uuid4()),
                    ),
                ).result()
        else:
            thread = store.find_thread(tool.person("driver"))
            inbound, _ = store.record_inbound(
                thread.thread_id,
                "Nobody answered at 10.",
                dedupe_key=str(uuid4()),
                at=company.state.now(),
            )
            store.attach_inbound(tool.MERCHANT, cid, inbound.message_id)
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": "Checking in again.",
                    "purpose": "remind",
                    "expects": "fact",
                },
            )
        )

    def wake_2_step_2_answers(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": "Thank you for the update.",
                    "purpose": "answer",
                    "expects": "none",
                },
            ),
            ("wake_me", {"on_reply_from": driver["id"], "why": "waiting"}),
        )

    model = Scripted()
    model.queue(wake_1, wake_2_step_1_reply_arrives, wake_2_step_2_answers)
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_rejections(tool.MERCHANT))
        cid = opened[0].case_id
        state["cid"] = cid
        company.state.advance(65 * 60)
        asyncio.run(coord.run_due())
        starts = [
            e.data for e in store.case_trace(tool.MERCHANT, cid) if e.kind == "case_wake_started"
        ]
        assert [s["reason"] for s in starts] == ["case_opened", "wake_time_reached"]
        assert len(model.seen) == 3
        assert not any("Checking in again." in m.text for m in messaging.messages)
        assert any("Thank you for the update." in m.text for m in messaging.messages)
        pending_wakes = [
            d
            for d in store.case_deadlines(tool.MERCHANT, cid)
            if d.state == DeadlineState.PENDING and str(d.kind) == "wake"
        ]
        assert pending_wakes == []
    finally:
        coord.close()


def test_reply_arriving_on_final_step_is_not_swallowed(tmp_path):
    company, policy, store, messaging = _env(tmp_path)
    _add_rejected_order(company)
    state = {"cid": None}

    def wake_1(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": "What happened?",
                    "purpose": "ask",
                    "expects": "fact",
                },
            ),
            ("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "check"}),
        )

    def wake_2_final_step_also_waits(messages):
        thread = store.find_thread(tool.person("driver"))
        inbound, _ = store.record_inbound(
            thread.thread_id,
            "She asked for 18:00.",
            dedupe_key=str(uuid4()),
            at=company.state.now(),
        )
        store.attach_inbound(tool.MERCHANT, state["cid"], inbound.message_id)
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        # wake_me ends the wake on this step, so no next model.step sees the reply -> must rewoke!
        return calls(("wake_me", {"on_reply_from": driver["id"], "why": "waiting"}))

    def wake_3_sees_reply(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        assert view["woken_because"] == "reply"
        return calls(("wake_me", {"on_reply_from": driver["id"], "why": "done"}))

    model = Scripted()
    model.queue(wake_1, wake_2_final_step_also_waits, wake_3_sees_reply)
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_rejections(tool.MERCHANT))
        state["cid"] = opened[0].case_id
        company.state.advance(65 * 60)
        asyncio.run(coord.run_due())
        starts = [
            e.data
            for e in store.case_trace(tool.MERCHANT, state["cid"])
            if e.kind == "case_wake_started"
        ]
        assert [s["reason"] for s in starts] == ["case_opened", "wake_time_reached", "reply"]
    finally:
        coord.close()


def test_fourth_mid_wake_reply_beyond_news_limit_triggers_fresh_wake(tmp_path):
    company, policy, store, messaging = _env(tmp_path)
    _add_rejected_order(company)
    state = {"cid": None, "n": 0}

    def add_reply():
        state["n"] += 1
        thread = store.find_thread(tool.person("driver"))
        inbound, _ = store.record_inbound(
            thread.thread_id,
            f"Reply {state['n']}",
            dedupe_key=str(uuid4()),
            at=company.state.now(),
        )
        store.attach_inbound(tool.MERCHANT, state["cid"], inbound.message_id)

    def wake_1(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {"to": driver["id"], "text": "What happened?", "purpose": "ask", "expects": "fact"},
            ),
            ("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "check"}),
        )

    def send_and_add_reply(messages):
        add_reply()
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": f"Follow up {state['n']}",
                    "purpose": "remind",
                    "expects": "fact",
                },
            )
        )

    def fourth_reply_then_wait(messages):
        # 4th news in this wake: exceeds NEWS_PER_WAKE=3, so CaseWake does not consume it.
        add_reply()
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(("wake_me", {"on_reply_from": driver["id"], "why": "wait"}))

    def fresh_wake_for_fourth(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(("wake_me", {"on_reply_from": driver["id"], "why": "done"}))

    model = Scripted()
    model.queue(
        wake_1,
        send_and_add_reply,
        send_and_add_reply,
        send_and_add_reply,
        fourth_reply_then_wait,
        fresh_wake_for_fourth,
    )
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_rejections(tool.MERCHANT))
        state["cid"] = opened[0].case_id
        company.state.advance(65 * 60)
        asyncio.run(coord.run_due())
        starts = [
            e.data
            for e in store.case_trace(tool.MERCHANT, state["cid"])
            if e.kind == "case_wake_started"
        ]
        assert [s["reason"] for s in starts] == ["case_opened", "wake_time_reached", "reply"]
    finally:
        coord.close()


def test_mid_wake_trigger_is_not_swallowed_even_when_reply_is_consumed(tmp_path):
    company, policy, store, messaging = _env(tmp_path)
    number = _add_delay_order(company, "No Answer لم يرد")
    state = {"cid": None}

    def wake_1(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {"to": driver["id"], "text": "What happened?", "purpose": "ask", "expects": "fact"},
            ),
            ("wake_me", {"at": {"kind": "in", "minutes": 60}, "why": "check"}),
        )

    def wake_2_reply_and_new_trigger(messages):
        thread = store.find_thread(tool.person("driver"))
        inbound, _ = store.record_inbound(
            thread.thread_id,
            "No answer at door.",
            dedupe_key=str(uuid4()),
            at=company.state.now(),
        )
        store.attach_inbound(tool.MERCHANT, state["cid"], inbound.message_id)
        store.accept_trigger(
            CoordinationTrigger(
                merchant_id=tool.MERCHANT,
                company_order_number=number,
                trigger=CaseTrigger.REJECTED_CANCELLATION,
                trigger_reference=f"sim-crm:{uuid4()}",
                step_sequence=3,
                occurred_at=company.state.now(),
                recorded_at=company.state.now(),
                data={},
            )
        )
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "send_message",
                {
                    "to": driver["id"],
                    "text": "Still checking?",
                    "purpose": "remind",
                    "expects": "fact",
                },
            )
        )

    def wake_2_wait(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(("wake_me", {"on_reply_from": driver["id"], "why": "waiting"}))

    def wake_3_trigger(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(("wake_me", {"on_reply_from": driver["id"], "why": "done"}))

    model = Scripted()
    model.queue(wake_1, wake_2_reply_and_new_trigger, wake_2_wait, wake_3_trigger)
    coord = _coord(store, messaging, company, policy, model)
    try:
        opened = asyncio.run(coord.poll_delays(tool.MERCHANT))
        state["cid"] = opened[0].case_id
        company.state.advance(65 * 60)
        asyncio.run(coord.run_due())
        starts = [
            e.data
            for e in store.case_trace(tool.MERCHANT, state["cid"])
            if e.kind == "case_wake_started"
        ]
        assert len(starts) == 3
        assert starts[-1]["reason"] == "trigger_received"
    finally:
        coord.close()


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        ({"kind": "any_time", "day": "tomorrow"}, (4, 13, 6)),
        ({"kind": "by", "day": "tomorrow", "clock": "15:00"}, (4, 15, 30)),
        ({"kind": "after", "day": "tomorrow", "clock": "17:00"}, (5, 8, 0)),
        ({"kind": "by", "day": "tomorrow", "part_of_day": "morning"}, (4, 12, 30)),
    ],
)
def test_promise_check_uses_the_named_day_if_no_time_was_given(
    tmp_path, fixed_beirut_time, when, expected
):
    company, policy, store, messaging = _env(tmp_path)
    _add_delay_order(company, "No Answer لم يرد")
    fixed_beirut_time(company, 3, 13, 6)
    reply = "I will be in the area tomorrow and can deliver if the customer answers."

    def watch(messages):
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return calls(
            (
                "watch_promise",
                {
                    "person": driver["id"],
                    "step": "Attempt delivery if the customer answers.",
                    "message": driver["conversation"][-1]["number"],
                    "quote": reply,
                    "by": when,
                },
            )
        )

    model = Scripted()
    model.queue(_ask_for_a_new_time, watch)
    coordinator = _coord(store, messaging, company, policy, model)
    try:
        (case,) = asyncio.run(coordinator.poll_delays(tool.MERCHANT))
        asyncio.run(coordinator.receive(tool.person("driver"), reply, dedupe_key=str(uuid4())))
        (check,) = [
            deadline
            for deadline in store.case_deadlines(tool.MERCHANT, case.case_id)
            if deadline.state == DeadlineState.PENDING
            and (deadline.note or "").startswith("promise:")
        ]
        day, hour, minute = expected
        assert check.due_at == datetime(2026, 12, day, hour, minute, tzinfo=BEIRUT)
    finally:
        coordinator.close()
