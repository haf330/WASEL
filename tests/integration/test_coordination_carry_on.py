"""G7 (owner, 2026-11-21): after staff resend a case message and it arrives, or mark it as
sent, the case carries on as if the first send had worked, with no model call: the reply
reminder and silence deadlines start from the staff action, a decision gets its follow-up
record, the agent's own records are made, and the send flag clears. Scripted model answers,
the local simulator, recorded messaging and real SQLite; no model or provider calls."""

import asyncio
import math

import investigation_support as tool
import pytest
from test_investigation_agent import REPORT, Models, ask, started, step
from test_operations_coordination import (
    Crash,
    ask_the_driver,
    break_sends_to,
    operations_for,
    to_driver,
)
from test_service_coordination import FIRST, HOLDER, world  # noqa: F401  (fixture)

from wasel_core.domain.coordination import (
    CommitmentState,
    DeadlineKind,
    DeadlineState,
    OutboundMessage,
)


def pending(store, case, thread_id):
    return {
        d.kind: d
        for d in store.case_deadlines(case.merchant_id, case.case_id)
        if d.state == DeadlineState.PENDING and d.thread_id == thread_id
    }


def the_case(world):  # noqa: F811
    store = world.service.coordinator.store
    thread = store.find_thread(HOLDER)
    [case] = store.open_cases_for_thread(thread.thread_id)
    return store, store.load_case(case.merchant_id, case.case_id), thread


def test_a_question_resent_by_staff_starts_the_reminder_and_counts_as_asked(world):  # noqa: F811
    ask_the_driver(world, OSError("invented outage"))
    store, case, thread = the_case(world)
    assert case.flag_reason == "send_outcome_unresolved"
    assert pending(store, case, thread.thread_id) == {}
    ops = operations_for(world)
    listed = ops.view()["unsent_coordination"]
    question = next(s for s in listed if FIRST in s["message"])
    details = next(s for s in listed if s is not question)
    sent = len(world.service.messaging.messages)
    assert ops.do("mark_sent", details["id"])["result"] == "done"
    assert len(world.service.messaging.messages) == sent  # marking sends nothing
    # One of the case's messages still waits for staff, so the case stays flagged.
    assert store.load_case(case.merchant_id, case.case_id).flag_reason == (
        "send_outcome_unresolved"
    )
    acted = world.service.clock()
    assert ops.do("resend_message", question["id"])["result"] == "done"
    case = store.load_case(case.merchant_id, case.case_id)
    assert case.flagged_at is None
    waiting = pending(store, case, thread.thread_id)
    assert set(waiting) == {DeadlineKind.REMINDER, DeadlineKind.PROPOSE_WITHOUT_ANSWER}
    assert all(d.created_at >= acted for d in waiting.values())
    kinds = [e.kind for e in store.case_trace(case.merchant_id, case.case_id)]
    assert "confirmation_sent" in kinds and "open_confirmation_sent" in kinds
    assert kinds.count("send_confirmed_by_staff") == 2
    [asked] = [
        e.data for e in store.case_trace(case.merchant_id, case.case_id) if e.kind == "open_asked"
    ]
    assert asked["question"] == FIRST and asked["to"] == "parcel_holder"
    assert asked["id"] == "Q1" and asked["thread_id"] == str(thread.thread_id)
    # When the reminder is due it goes out, with no new question from the agent.
    decides = len(world.models.m["decide"].seen)
    due = waiting[DeadlineKind.REMINDER].due_at
    world.company.state.advance(math.ceil((due - world.service.clock()).total_seconds()) + 1)
    world.service.coordinate_once()
    reminders = [m for m in to_driver(world) if m.dedupe_key.startswith("reminder:")]
    assert len(reminders) == 1 and reminders[0].state == "sent"
    assert len(world.models.m["decide"].seen) == decides
    # The driver answers: the agent sees the question as asked and no send issue left.
    world.models.queue("decide", step("wait"))
    world.send(HOLDER, "The customer did not answer.")
    seen = world.models.m["decide"].seen[-1]
    assert seen["send_issues"] == []
    assert [q["question"] for q in seen["questions_asked"]] == [FIRST]


def test_a_question_cut_off_by_a_crash_and_resent_is_recorded_as_asked(world):  # noqa: F811
    ask_the_driver(world, Crash())
    world.build()
    world.service.coordinate_once()
    store, case, thread = the_case(world)
    assert not any(e.kind == "open_asked" for e in store.case_trace(case.merchant_id, case.case_id))
    ops = operations_for(world)
    [stuck] = ops.view()["unsent_coordination"]
    acted = world.service.clock()
    assert ops.do("resend_message", stuck["id"])["result"] == "done"
    [asked] = [
        e.data for e in store.case_trace(case.merchant_id, case.case_id) if e.kind == "open_asked"
    ]
    assert asked["question"] == FIRST
    # The reminder counts from the resend, not from an earlier message.
    reminder = pending(store, case, thread.thread_id)[DeadlineKind.REMINDER]
    assert reminder.created_at >= acted


def test_a_resend_that_does_not_arrive_starts_nothing(world):  # noqa: F811
    ask_the_driver(world, "failed")
    store, case, thread = the_case(world)
    ops = operations_for(world)
    question = next(s for s in ops.view()["unsent_coordination"] if FIRST in s["message"])
    restore = break_sends_to(world, HOLDER, OSError("invented outage"))
    assert ops.do("resend_message", question["id"])["result"].startswith("failed")
    restore()
    assert pending(store, case, thread.thread_id) == {}
    assert not any(
        e.kind in ("open_asked", "send_confirmed_by_staff")
        for e in store.case_trace(case.merchant_id, case.case_id)
    )
    # Marking the lost resend as sent carries the case on, once.
    [resent] = [s for s in ops.view()["unsent_coordination"] if s["resend_of"] == question["id"]]
    assert ops.do("mark_sent", resent["id"])["result"] == "done"
    assert DeadlineKind.REMINDER in pending(store, case, thread.thread_id)
    kinds = [e.kind for e in store.case_trace(case.merchant_id, case.case_id)]
    assert kinds.count("open_asked") == 1 and kinds.count("send_confirmed_by_staff") == 1


# --- The report and a decision, in the investigator's own harness. ---


@pytest.fixture
def models():
    return Models()


def unknown_to(play, role):
    who = tool.person(role)
    original = play.messaging.send_text

    async def send_text(request):
        if request.recipient == who:
            raise OSError("invented outage")
        return await original(request)

    play.messaging.send_text = send_text
    return lambda: setattr(play.messaging, "send_text", original)


def outbound(play, role, prefix):
    thread = play.store.find_thread(tool.person(role))
    return [
        m
        for m in play.store.thread_messages(thread.thread_id)
        if isinstance(m, OutboundMessage) and m.dedupe_key.startswith(prefix)
    ]


def reported(tmp_path, models):
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    return play


def test_a_report_resent_by_staff_starts_the_manager_deadline(tmp_path, models):
    play = reported(tmp_path, models)
    restore = unknown_to(play, "branch_manager")
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    restore()
    assert "proposal_not_sent" in play.status()
    [report] = outbound(play, "branch_manager", "proposal:")
    assert report.state == "unknown"
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    manager = play.store.find_thread(tool.person("branch_manager"))
    assert pending(play.store, case, manager.thread_id) == {}
    sent = asyncio.run(play._coordinator().resend_message(report))
    assert sent.state == "sent"
    assert play.status() == "Case: open"
    assert set(pending(play.store, case, manager.thread_id)) == {
        DeadlineKind.REMINDER,
        DeadlineKind.MANAGER_FLAG,
    }


def test_a_decision_marked_as_sent_gets_its_follow_up(tmp_path, models):
    play = reported(tmp_path, models)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": "the driver will come back at 6pm",
            "what_happens": "The driver will come back at 6pm.",
            "who_must_act": ["parcel_holder"],
            "task": None,
            "question_to_manager": None,
        },
    )
    restore = unknown_to(play, "driver")
    asyncio.run(play.reply("manager", "approved, the driver will come back at 6pm"))
    restore()
    [decision] = outbound(play, "driver", "decision:")
    assert decision.state == "unknown"
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    driver = play.store.find_thread(tool.person("driver"))
    commitments = lambda: [  # noqa: E731
        c
        for c in play.store.case_commitments(tool.MERCHANT, play.case_id)
        if c.thread_id == driver.thread_id
    ]
    assert commitments() == []
    sent = len(play.messaging.messages)
    play._coordinator().mark_message_sent(decision, actor="Fixture Staff")
    assert len(play.messaging.messages) == sent
    [commitment] = commitments()
    assert commitment.state == CommitmentState.AWAITING
    assert commitment.decision_message_id == decision.message_id
    assert set(pending(play.store, case, driver.thread_id)) == {
        DeadlineKind.REMINDER,
        DeadlineKind.FOLLOW_THROUGH_SILENT,
    }
