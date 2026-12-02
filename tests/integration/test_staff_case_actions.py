"""Staff actions on the case page, steps 1 and 2 (owner, 2026-11-22; M155, S10-S12). Invented
data and scripted models only: these tests show the records and the agent's gate, not real model
reasoning."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_coordination_records import MERCHANT, person
from test_coordination_staff import (  # noqa: F401  (fixture)
    BRANCH,
    DELIVERY_MANAGER,
    STAFF,
    seed,
    staff_ask,
    staff_case,
)
from test_investigation_agent import REPORT, Models, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.timing import BEIRUT, working_time
from wasel_core.domain.coordination import (
    CaseDeadline,
    DeadlineKind,
    DeadlineState,
    ProposalState,
    WakeReason,
)
from wasel_runtime import case_actions
from wasel_runtime.operations import Operations

APPROVE = {
    "kind": "approve",
    "quote": "Keep it active.",
    "what_happens": "Keep it active.",
    "who_must_act": [],
    "task": None,
    "question_to_manager": None,
}
NOW = datetime(2026, 11, 22, 10, tzinfo=UTC)


@pytest.fixture
def desk(staff_case):  # noqa: F811
    """A rejection held by a branch: the agent asks branch staff, then waits."""
    company, store, policy = staff_case

    def now(con=None):
        if con is None:
            with company.state.transaction() as connection:
                return now(connection)
        offset = int(con.execute("SELECT value FROM meta WHERE key='offset'").fetchone()[0])
        return NOW + timedelta(seconds=offset)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(company.state, "now", now)
        seed(company, BRANCH, "rejection")
        models, messaging = Models(), RecordingMessagingAdapter()
        coordinator = models.factory(store, messaging, company, policy, company.state.now)
        service = SimpleNamespace(
            coordinator=coordinator, database=store.database, clock=company.state.now
        )
        coordinator.case_held = lambda case_id: case_actions.held(service, case_id) is not None
        models.queue("decide", step("ask", ask=[staff_ask("Where is the parcel?")]), step("wait"))
        (case,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
        counter = [0]

        def act(action, actor="Rana", detail=None, **fields):
            counter[0] += 1
            return Operations(service).act(
                action_id=f"a-{counter[0]}",
                actor=actor,
                action=action,
                target=str(case.case_id),
                detail=detail,
                fields=fields,
            )["result"]

        def receive(who, text):
            counter[0] += 1
            asyncio.run(coordinator.receive(who, text, dedupe_key=f"in-{counter[0]}"))

        def kinds():
            return [e.kind for e in store.case_trace(MERCHANT, case.case_id)]

        def pending():
            return [
                d
                for d in store.case_deadlines(MERCHANT, case.case_id)
                if d.state == DeadlineState.PENDING
            ]

        yield SimpleNamespace(
            company=company,
            store=store,
            models=models,
            coordinator=coordinator,
            service=service,
            case=case,
            act=act,
            receive=receive,
            kinds=kinds,
            pending=pending,
            due=lambda: asyncio.run(coordinator.run_due()),
        )


def to_report(desk):
    """The merchant and staff answer; the agent reports to the delivery branch manager."""
    desk.models.queue("decide", step("wait"))
    desk.receive(person("synthetic:merchant"), "Details are right.")
    desk.models.queue("decide", step("report"))
    desk.models.queue("write_report", REPORT)
    desk.receive(STAFF, "It is on the branch shelf.")
    (proposal,) = desk.store.case_proposals(MERCHANT, desk.case.case_id)
    assert proposal.state == ProposalState.PENDING
    return proposal


def test_take_over_holds_this_case_and_hand_back_reads_the_reply_once(desk):
    assert desk.act("case_take_over") == "done"
    assert desk.act("case_take_over", "Sami") == "refused: the case is already held by Rana"
    asked = len(desk.models.m["decide"].seen)

    desk.receive(STAFF, "It is on the branch shelf.")
    desk.due()
    assert len(desk.models.m["decide"].seen) == asked  # held: the agent took no step
    texts = [getattr(m, "text", "") for m in desk.store.case_messages(MERCHANT, desk.case.case_id)]
    assert "It is on the branch shelf." in texts  # the reply is saved on the case

    desk.models.queue("decide", step("wait"))
    assert desk.act("case_hand_back", detail="I called the branch; it is on the shelf.") == "done"
    assert desk.act("case_hand_back").startswith("refused: the case is not held")
    (wake,) = [d for d in desk.pending() if d.kind == DeadlineKind.WAKE]
    assert wake.note == "reply_from_branch_staff"  # the reply's own wake is the fresh check
    desk.due()
    seen = desk.models.m["decide"].seen[asked:]
    assert len(seen) == 1 and seen[0]["wake"]["reason"] == "reply_from_branch_staff"
    notes = seen[0]["staff_notes"]
    assert notes["notes"][0] == {
        "by": "Rana",
        "said": "I called the branch; it is on the shelf.",
        "at": notes["notes"][0]["at"],
    }
    assert "not a checked fact" in notes["what_these_are"]
    assert {"staff_took_over", "staff_handed_back"} <= set(desk.kinds())


def checks(desk, *kinds, after=timedelta(minutes=30)):
    """Replace the case's checks with these, all for branch staff, due `after` from now."""
    now = desk.company.state.now()
    staff = desk.store.find_thread(STAFF).thread_id
    desk.store.cancel_deadlines(MERCHANT, desk.case.case_id, at=now)
    return [
        desk.store.schedule_deadline(
            MERCHANT,
            CaseDeadline(
                case_id=desk.case.case_id,
                kind=kind,
                thread_id=staff,
                due_at=now + (after if not isinstance(after, dict) else after[kind]),
                created_at=now,
            ),
        )[0]
        for kind in kinds
    ]


def test_hand_back_drops_only_missed_reminders_and_other_missed_checks_still_run(desk):
    """Second review, point 1: a missed silence or manager check still moves the case on."""
    reminder, propose, flag = checks(
        desk,
        DeadlineKind.REMINDER,
        DeadlineKind.PROPOSE_WITHOUT_ANSWER,
        DeadlineKind.MANAGER_FLAG,
    )
    later = desk.store.schedule_deadline(
        MERCHANT,
        CaseDeadline(
            case_id=desk.case.case_id,
            kind=DeadlineKind.TIMELINE_CHECK,
            due_at=desk.company.state.now() + timedelta(days=2),
            created_at=desk.company.state.now(),
        ),
    )[0]
    assert desk.act("case_take_over") == "done"
    desk.company.state.advance(3600)
    desk.due()
    assert not desk.store.load_case(MERCHANT, desk.case.case_id).flagged_at  # held: nothing ran

    assert desk.act("case_hand_back") == "done"
    after = [e.data for e in desk.store.case_trace(MERCHANT, desk.case.case_id)
             if e.kind == "check_after_hold"]  # fmt: skip
    assert [(a["check"], a["result"]) for a in after] == [("reminder", "dropped")]
    left = {d.deadline_id: d for d in desk.pending()}
    assert reminder.deadline_id not in left
    assert {propose.deadline_id, flag.deadline_id, later.deadline_id} <= left.keys()
    assert any(d.kind == DeadlineKind.WAKE and d.note == WakeReason.HANDED_BACK
               for d in left.values())  # fmt: skip

    desk.models.m["decide"].default = step("wait")
    desk.due()
    case = desk.store.load_case(MERCHANT, desk.case.case_id)
    assert case.flag_reason == "manager_silent"  # the missed manager check ran as usual
    left = {d.deadline_id for d in desk.pending()}
    assert propose.deadline_id not in left and flag.deadline_id not in left
    assert later.deadline_id in left  # a future check stays


def test_moving_a_reminder_moves_its_final_check_and_never_lands_at_night(desk):
    """Second review, point 2: the pair keeps its order, and the night rule applies."""
    gaps = {DeadlineKind.REMINDER: timedelta(hours=2),
            DeadlineKind.PROPOSE_WITHOUT_ANSWER: timedelta(hours=24)}  # fmt: skip
    reminder, final = checks(desk, *gaps, after=gaps)
    timings = desk.coordinator.policy.coordination_timings
    now = desk.company.state.now()
    night = (now + timedelta(days=1)).astimezone(BEIRUT).replace(hour=23, minute=30)
    assert desk.act("case_next_check", detail=night.strftime("%Y-%m-%dT%H:%M")) == "done"
    moved = {d.deadline_id: d.due_at for d in desk.pending()}
    assert moved[reminder.deadline_id] == working_time(night, timings)
    assert moved[reminder.deadline_id] > night  # not at 23:30
    assert moved[final.deadline_id] == working_time(final.due_at + (night - reminder.due_at),
                                                    timings)  # fmt: skip
    assert moved[final.deadline_id] > moved[reminder.deadline_id]


def test_a_held_case_shows_held_by_staff_and_held_too_long_after_two_hours(desk):
    assert desk.act("case_take_over") == "done"
    hold = case_actions.held(desk.service, desk.case.case_id)
    now = desk.company.state.now()
    assert case_actions.hold_flags(hold, now) == ["Held by staff (Rana)"]
    assert case_actions.hold_flags(hold, now + timedelta(hours=2)) == [
        "Held by staff (Rana)",
        "Held too long",
    ]


def test_a_decision_heard_by_phone_is_recorded_and_the_agent_tells_people(desk):
    to_report(desk)
    assert desk.act("case_decide", decision="approve", how="phone", words="").startswith(
        "refused: type the manager's words"
    )
    done = desk.act("case_decide", decision="approve", how="phone", words="Keep it active.")
    assert done == "done"
    (proposal,) = desk.store.case_proposals(MERCHANT, desk.case.case_id)
    assert proposal.state == ProposalState.APPROVED and proposal.heard_by_phone
    assert proposal.recorded_by == "Rana" and proposal.decision_message_id is None
    assert proposal.decided_by == DELIVERY_MANAGER.recipient_reference
    assert proposal.decision_words == "Keep it active."
    (wake,) = [d for d in desk.pending() if d.kind == DeadlineKind.WAKE]
    assert wake.note == WakeReason.DECISION_RECORDED_BY_STAFF
    assert desk.act("case_decide", decision="approve", how="phone", words="Again.") == (
        "refused: no report is waiting for the manager's decision"
    )

    desk.models.queue("read_decision", APPROVE)
    desk.due()
    (read,) = desk.models.m["read_decision"].seen
    assert read["manager_reply"] == "Keep it active."
    trace = desk.store.case_trace(MERCHANT, desk.case.case_id)
    assert [e.data["read"] for e in trace if e.kind == "staff_decision_read"] == ["approve"]
    told = desk.store.thread_messages(desk.store.find_thread(STAFF).thread_id)
    assert any(getattr(m, "dedupe_key", "").startswith("decision:") for m in told)
    desk.due()
    assert len(desk.models.m["read_decision"].seen) == 1  # carried out once


def test_staff_pick_the_managers_message_while_the_case_is_held(desk):
    to_report(desk)
    assert desk.act("case_take_over") == "done"
    desk.receive(DELIVERY_MANAGER, "Yes, keep it active, sorry for the delay.")
    assert not desk.models.m["read_decision"].seen  # held: the agent did not read it
    staff_reply = next(
        m
        for m in desk.store.case_messages(MERCHANT, desk.case.case_id)
        if getattr(m, "text", "") == "It is on the branch shelf."
    )
    assert desk.act(
        "case_decide", decision="approve", how="message", message=str(staff_reply.message_id)
    ) == ("refused: that is not a message from the manager the report went to")
    (manager_message,) = case_actions.manager_messages(
        desk.store,
        desk.case,
        desk.store.case_proposals(MERCHANT, desk.case.case_id)[-1],
    )
    done = desk.act(
        "case_decide", decision="approve", how="message", message=str(manager_message.message_id)
    )
    assert done == "done"
    (proposal,) = desk.store.case_proposals(MERCHANT, desk.case.case_id)
    assert proposal.decision_message_id == manager_message.message_id
    assert not proposal.heard_by_phone and proposal.recorded_by == "Rana"
    assert not desk.models.m["read_decision"].seen  # still held: nobody told yet

    desk.models.queue("read_decision", APPROVE)
    assert desk.act("case_hand_back") == "done"
    desk.due()
    assert len(desk.models.m["read_decision"].seen) == 1


def test_hand_back_checks_a_new_company_step_first_and_closes_on_delivered(desk):
    """After hand back on a watched decision, a Delivered step from during the hold closes it."""
    to_report(desk)
    desk.models.queue("read_decision", APPROVE)
    desk.receive(DELIVERY_MANAGER, "Keep it active.")
    assert "decision_watch_started" in desk.kinds()
    assert desk.act("case_take_over") == "done"

    delivered = desk.company.coordination.add_step(
        desk.case.company_order_number, "Delivered", holder=BRANCH, branch_id="delivery"
    ).sequence
    desk.models.m["decide"].default = step("wait")
    desk.models.queue(
        "read_decision_step",
        {
            "done": True,
            "step_sequence": delivered,
            "why": "Delivered shows the order was completed.",
        },
    )
    decides = len(desk.models.m["decide"].seen)
    assert desk.act("case_hand_back") == "done"
    desk.due()

    case = desk.store.load_case(MERCHANT, desk.case.case_id)
    assert not case.is_open
    assert f"company step {delivered}" in case.closure_reason
    assert len(desk.models.m["read_decision_step"].seen) == 1
    assert len(desk.models.m["decide"].seen) == decides


def test_staff_recorded_decision_checks_a_new_company_step_first(desk):
    """After staff record a decision, a Delivered step already on the order closes it first."""
    to_report(desk)
    delivered = desk.company.coordination.add_step(
        desk.case.company_order_number, "Delivered", holder=BRANCH, branch_id="delivery"
    ).sequence
    assert (
        desk.act("case_decide", decision="approve", how="phone", words="Keep it active.") == "done"
    )
    desk.models.queue("read_decision", APPROVE)
    desk.models.queue(
        "read_decision_step",
        {
            "done": True,
            "step_sequence": delivered,
            "why": "Delivered shows the order was completed.",
        },
    )
    desk.due()

    case = desk.store.load_case(MERCHANT, desk.case.case_id)
    assert not case.is_open
    assert f"company step {delivered}" in case.closure_reason
    assert len(desk.models.m["read_decision_step"].seen) == 1
    assert not desk.models.m["read_decision"].seen
    told = desk.store.thread_messages(desk.store.find_thread(STAFF).thread_id)
    assert not any(getattr(m, "dedupe_key", "").startswith("decision:") for m in told)


def test_a_held_case_still_counts_as_waiting_so_a_second_plain_reply_stays_off_other_case(desk):
    """While held, a case still counts as waiting after a first reply cancels its deadlines."""
    seed(desk.company, BRANCH, "rejection")
    desk.models.queue(
        "decide", step("ask", ask=[staff_ask("Where is the second parcel?")]), step("wait")
    )
    (case2,) = asyncio.run(desk.coordinator.poll_rejections(MERCHANT))
    assert desk.act("case_take_over") == "done"

    staff_thread = desk.store.find_thread(STAFF).thread_id
    first_question = next(
        m
        for m in desk.store.case_messages(MERCHANT, desk.case.case_id)
        if getattr(m, "thread_id", None) == staff_thread
        and getattr(m, "send_result", None) is not None
    )
    first = asyncio.run(
        desk.coordinator.receive(
            STAFF,
            "It is on the shelf.",
            dedupe_key="in-held-1",
            reply_to=first_question.send_result.provider_reference,
        )
    )
    assert first.status == "attached" and first.case_ids == (desk.case.case_id,)

    desk.models.m["decide"].default = step("wait")
    decides = len(desk.models.m["decide"].seen)
    second = asyncio.run(
        desk.coordinator.receive(STAFF, "Actually the box is torn too.", dedupe_key="in-held-2")
    )
    assert second.status == "which_order"
    case2_texts = [
        getattr(m, "text", "") for m in desk.store.case_messages(MERCHANT, case2.case_id)
    ]
    assert "Actually the box is torn too." not in case2_texts
    assert len(desk.models.m["decide"].seen) == decides


def test_a_decline_heard_by_phone_closes_the_case_after_telling_people(desk):
    to_report(desk)
    words = "No, cancel it, the customer does not want it."
    assert desk.act("case_decide", decision="decline", how="phone", words=words) == "done"
    desk.models.queue("read_decision", APPROVE | {"kind": "decline", "quote": words})
    desk.due()
    case = desk.store.load_case(MERCHANT, desk.case.case_id)
    assert not case.is_open and case.closed_by == "staff:Rana"
    assert "manager said by phone, recorded by Rana" in case.closure_reason


def test_a_reading_that_disagrees_with_the_recorded_decision_tells_nobody(desk):
    to_report(desk)
    assert desk.act("case_decide", decision="decline", how="phone", words="Go ahead.") == "done"
    desk.models.queue("read_decision", APPROVE)
    desk.due()
    case = desk.store.load_case(MERCHANT, desk.case.case_id)
    assert case.is_open and case.flag_reason == "staff_decision_unclear"
    told = desk.store.thread_messages(desk.store.find_thread(STAFF).thread_id)
    assert not any(getattr(m, "dedupe_key", "").startswith("decision:") for m in told)


def test_clear_flag_move_the_next_check_and_close(desk):
    assert desk.act("case_clear_flag") == "refused: the case has no flag to clear"
    now = desk.company.state.now()
    desk.store.flag_case(MERCHANT, desk.case.case_id, reason="manager_silent", at=now)
    assert desk.act("case_clear_flag") == "done"
    assert desk.store.load_case(MERCHANT, desk.case.case_id).flagged_at is None

    local = now.astimezone(BEIRUT)
    assert desk.act("case_next_check", detail="tomorrow").startswith("refused: type the new time")
    past = (local - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    assert desk.act("case_next_check", detail=past) == "refused: the new time must be in the future"
    far = (local + timedelta(days=8)).strftime("%Y-%m-%dT%H:%M")
    assert desk.act("case_next_check", detail=far) == "refused: the new time must be within 7 days"
    earliest = min(desk.pending(), key=lambda d: d.due_at)
    # Noon tomorrow: a night time would move to the morning (night rule), whatever the run's hour.
    new = (local + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    assert desk.act("case_next_check", detail=new.strftime("%Y-%m-%dT%H:%M")) == "done"
    moved = next(d for d in desk.pending() if d.deadline_id == earliest.deadline_id)
    assert moved.due_at == new

    assert desk.act("case_close", detail="too short").startswith("refused: type a reason")
    assert desk.act("case_close", detail="Customer collected it at the branch.") == "done"
    case = desk.store.load_case(MERCHANT, desk.case.case_id)
    assert not case.is_open and case.closed_by == "staff:Rana"
    assert case.closure_reason == "Customer collected it at the branch."
    assert desk.pending() == []
    assert desk.act("case_take_over") == "refused: the case is closed"
    assert not [m for m in desk.coordinator.messenger.messaging.messages if "collected" in m.text]


def test_a_repeated_action_id_changes_nothing(desk):
    first = Operations(desk.service).act(
        action_id="same", actor="Rana", action="case_take_over", target=str(desk.case.case_id)
    )
    again = Operations(desk.service).act(
        action_id="same", actor="Rana", action="case_take_over", target=str(desk.case.case_id)
    )
    assert first == {"result": "done", "repeated": False}
    assert again == {"result": "done", "repeated": True}
    assert desk.kinds().count("staff_took_over") == 1


# Step 2 (owner, 2026-11-22: S3, S4, S8, S10-S12): actions that send or wake the agent.


def thread_of(desk, role):
    from wasel_core.domain.coordination import CoordinationRole

    return next(
        p.thread_id
        for p in desk.store.participants(MERCHANT, desk.case.case_id)
        if p.role == CoordinationRole(role)
    )


def staff_sent(desk):
    from wasel_core.domain.coordination import OutboundMessage

    return [
        m
        for m in desk.store.case_messages(MERCHANT, desk.case.case_id)
        if isinstance(m, OutboundMessage) and m.dedupe_key.startswith("staff:")
    ]


def test_send_as_staff_only_while_held_and_it_starts_no_reply_reminder(desk):
    to = str(thread_of(desk, "branch_staff"))
    text = "Is it on the shelf?\nPlease check the back room."
    assert desk.act("case_send", to=to, text=text) == "refused: take over the case first"
    assert desk.act("case_take_over") == "done"
    assert desk.act("case_send", to=to, text="  ").startswith("refused: type the message")
    assert desk.act("case_send", to=to, text="x" * 1001).startswith("refused: the message is")
    assert desk.act("case_send", to="not-a-person", text=text) == (
        "refused: that person is not on this case"
    )
    before = {(d.kind, d.due_at) for d in desk.pending()}
    assert desk.act("case_send", to=to, text=text) == "done"
    (sent,) = staff_sent(desk)
    assert sent.request.text.endswith(text)  # line breaks kept, sent as typed
    assert {(d.kind, d.due_at) for d in desk.pending()} == before  # no reply reminder (S3)
    (record,) = [
        e.data for e in desk.store.case_trace(MERCHANT, desk.case.case_id) if e.kind == "staff_sent"
    ]
    assert record["by"] == "Rana" and record["message_id"] == str(sent.message_id)


def test_a_staff_message_is_skipped_by_checks_and_ratings_and_shown_to_the_agent(desk):
    from wasel_core.memory.coordination import SQLiteCoordinationStore
    from wasel_runtime import live_checks, ratings

    to = str(thread_of(desk, "branch_staff"))
    assert desk.act("case_take_over") == "done"
    # Words that break the message rules when the agent sends them (an internal case id).
    text = f"Case {desk.case.case_id}: please ask the manager where it is."
    assert desk.act("case_send", to=to, text=text) == "done"
    case = desk.store.load_case(MERCHANT, desk.case.case_id)
    with desk.store.database.transaction() as db:
        found = live_checks.for_case(db, SQLiteCoordinationStore(desk.store.database), case)
    assert found["open_reasons"] == []
    shown = ratings.case_messages(desk.service, str(case.case_id))
    (row,) = [m for m in shown if text in m["text"]]
    assert row["id"] is None and row["staff"] == "Rana"  # not offered for rating

    desk.models.queue("decide", step("wait"))
    assert desk.act("case_hand_back") == "done"
    desk.due()
    seen = desk.models.m["decide"].seen[-1]["messages"]
    (shown,) = [m for m in seen if text in m.get("text", "")]
    assert shown["sent_by"] == "staff"


def test_a_staff_message_to_a_busy_merchant_waits_and_says_so(desk):
    from wasel_core.conversation.outbox import MerchantOutbox
    from wasel_core.conversation.topics import Topic, TopicKind
    from wasel_core.memory.topics import SQLiteTopicMemory
    from wasel_runtime import case_views

    channel = desk.coordinator.messenger.messaging
    memory = SQLiteTopicMemory(desk.store.database)
    desk.coordinator.messenger.messaging = MerchantOutbox(channel, memory, desk.company.state.now)
    merchant = desk.store.load_thread(thread_of(desk, "merchant")).recipient
    now = desk.company.state.now()
    memory.start(Topic(person=merchant, kind=TopicKind.ORDER, started_at=now, updated_at=now))
    assert desk.act("case_take_over") == "done"
    result = desk.act("case_send", to=str(thread_of(desk, "merchant")), text="Please call me.")
    assert result == "done: waiting until the merchant finishes placing an order"
    assert not any("Please call me." in m.text for m in channel.messages)
    with desk.store.database.transaction() as db:
        deliveries = case_views._deliveries(db, desk.case.case_id)[str(desk.case.case_id)]
    roles = {str(thread_of(desk, "merchant")): "Merchant"}
    trace = desk.store.case_trace(MERCHANT, desk.case.case_id)
    events = case_views._timeline(desk.store, desk.case, roles, trace, [], deliveries)
    assert any(
        kind == "Staff (Rana) → Merchant · Waiting: the merchant is placing an order"
        and "Please call me." in text
        for _, kind, text in events
    )


def test_re_send_the_report_once_an_hour_and_only_while_it_is_current(desk, monkeypatch):
    from types import SimpleNamespace as Item

    assert desk.act("case_resend_report") == "refused: no report is waiting for the manager"
    proposal = to_report(desk)
    assert desk.act("case_resend_report").startswith("refused: the report was sent at ")
    desk.company.state.advance(61 * 60)
    original = desk.store.outbound_by_key(
        desk.store.find_thread(DELIVERY_MANAGER).thread_id, f"proposal:{proposal.proposal_id}"
    )
    monkeypatch.setattr(
        desk.store, "unsent_outbound", lambda: (Item(message=original, cases=(desk.case,)),)
    )
    assert desk.act("case_resend_report").startswith(
        "refused: the report's first send is not confirmed"
    )
    monkeypatch.undo()

    assert desk.act("case_resend_report") == "done"
    (again,) = staff_sent(desk)
    assert again.request.text == original.request.text
    now = desk.company.state.now()
    timings = desk.coordinator.policy.coordination_timings
    manager = desk.store.find_thread(DELIVERY_MANAGER).thread_id
    (reminder,) = [
        d for d in desk.pending() if d.kind == DeadlineKind.REMINDER and d.thread_id == manager
    ]
    # The manager's reminder starts again from the re-send.
    assert reminder.due_at == working_time(now + timedelta(hours=timings.reminder_hours), timings)

    desk.company.state.advance(61 * 60)
    desk.models.queue("decide", step("wait"))
    desk.receive(person("synthetic:merchant"), "Any news?")
    assert desk.act("case_resend_report") == (
        "refused: the report is out of date (a newer reply): use Check now so the agent reports"
        " again"
    )


def test_re_send_refuses_a_report_older_than_the_latest_company_step(desk):
    to_report(desk)
    desk.company.state.advance(61 * 60)
    desk.company.coordination.add_step(
        desk.case.company_order_number, "Delivered", holder=BRANCH, branch_id="delivery"
    )
    assert desk.act("case_resend_report") == (
        "refused: the report is out of date (a newer company step): use Check now so the agent"
        " reports again"
    )


def test_check_now_wakes_the_agent_once_and_at_most_every_ten_minutes(desk, monkeypatch):
    from wasel_runtime import controls

    assert desk.act("case_take_over") == "done"
    assert desk.act("case_check_now") == "refused: the case is held by staff; hand it back first"
    desk.models.queue("decide", step("wait"))
    assert desk.act("case_hand_back") == "done"
    desk.due()

    monkeypatch.setattr(desk.service, "settings", object(), raising=False)  # switches exist
    monkeypatch.setattr(controls, "why_off", lambda service, merchant: "Agent switched off")
    assert desk.act("case_check_now") == "refused: Agent switched off"
    monkeypatch.undo()

    assert desk.act("case_check_now") == "done"
    (wake,) = [d for d in desk.pending() if d.kind == DeadlineKind.WAKE]
    assert wake.note == WakeReason.CHECK_NOW
    assert desk.act("case_check_now") == "refused: a check is already waiting to run"
    desk.models.queue("decide", step("wait"))
    desk.due()
    assert desk.models.m["decide"].seen[-1]["wake"]["reason"] == "staff_asked_for_a_check"
    assert desk.act("case_check_now").startswith("refused: Check now ran at ")
    desk.company.state.advance(11 * 60)
    desk.company.coordination.add_step(
        desk.case.company_order_number, "Picked Up", holder=BRANCH, branch_id="current"
    )
    assert desk.act("case_check_now") == "done"
    desk.models.queue("decide", step("wait"))
    desk.due()
    # A newer company step is checked first, as for hand back.
    assert desk.models.m["decide"].seen[-1]["wake"]["reason"] == "new_company_step"


def test_the_step_2_forms_show_only_where_they_apply():
    from wasel_runtime.case_pages import staff_actions

    row = {"id": "c1", "is_open": True, "held": None, "flagged": False, "next_check": None}
    people = [{"thread": "t1", "who": "Branch staff"}, {"thread": "t2", "who": "Merchant"}]
    free = staff_actions(row | {"people": people, "report_sent": True}, "t")
    assert "case_check_now" in free and "paid" in free and "case_send" not in free
    assert "case_resend_report" in free
    held = staff_actions(row | {"held": {"by": "Rana"}, "people": people}, "t")
    assert "case_send" in held and "<option value='t1'>Branch staff</option>" in held
    assert "case_check_now" not in held and "case_resend_report" not in held
    off = staff_actions(row | {"people": people, "agent_off": "Agent switched off"}, "t")
    assert "case_check_now" not in off


# The page, through the service (scripted agent, invented data).

from test_service_coordination import HOLDER, world  # noqa: E402, F401  (fixture)

from wasel_runtime.http import create_app  # noqa: E402


def test_the_case_page_takes_over_shows_the_handover_and_hands_back(world):  # noqa: F811
    from test_coordination_records import DRIVER

    seed(world.company, DRIVER, "delay")
    world.service.coordinate_once()
    (row,) = Operations(world.service).view()["open_cases"]
    client = TestClient(
        create_app(world.service, secret="fixture-secret-for-tests", manage=False),
        base_url="http://localhost",
        client=("127.0.0.1", 50000),
    )
    page = client.get(f"/operations/cases/{row['id']}").text
    assert "Staff actions" in page and "Take over" in page and "Handover summary" not in page
    token = page.split("name='token' value='")[1].split("'")[0]
    form = {"token": token, "action_id": "page-1", "action": "case_take_over", "actor": "Rana"}
    answer = client.post(f"/operations/cases/{row['id']}/act", data=form, follow_redirects=True)
    assert "Take over: done" in answer.text
    assert "Held by Rana since" in answer.text and "Hand back" in answer.text
    assert "Last message out:" in answer.text
    # Moustafa, 2026-12-01: said once, in the held summary, not again below it.
    assert "<p><strong>Waiting on:</strong>" in answer.text
    assert "<dt>Waiting on</dt>" not in answer.text and "<dt>Next check</dt>" not in answer.text
    assert answer.text.count("Next check:") == 1
    assert "<dt>Flags</dt>" in answer.text
    (row,) = Operations(world.service).view()["open_cases"]
    assert row["needs_you"] and "Held by staff (Rana)" in row["flags"]
    sent = len(world.sent(HOLDER))
    world.send(HOLDER, "I am stuck in traffic.")
    world.service.coordinate_once()
    assert len(world.sent(HOLDER)) == sent  # held: no answer from the agent

    form |= {"action_id": "page-2", "action": "case_hand_back", "detail": "Spoke to the driver."}
    answer = client.post(f"/operations/cases/{row['id']}/act", data=form, follow_redirects=True)
    assert "Hand back: done" in answer.text
    assert "Handed back to the agent · Rana" in answer.text
    assert "Note: Spoke to the driver." in answer.text
    feed = client.get("/operations/pulse").json()["events"]
    assert any(e["kind"] == "staff" and "Hand back · Rana" in e["text"] for e in feed)


def test_the_decision_form_offers_the_managers_messages_or_words_heard_by_phone():
    from wasel_runtime.case_pages import staff_actions

    row = {"id": "c1", "is_open": True, "held": None, "flagged": False, "next_check": None}
    at = NOW
    waiting = staff_actions(row | {"decision_choices": {"sent": False, "messages": []}}, "t")
    assert "has not reached the manager yet" in waiting and "case_decide" not in waiting
    phone_only = staff_actions(row | {"decision_choices": {"sent": True, "messages": []}}, "t")
    assert "case_decide" in phone_only and "name='message'" not in phone_only
    assert "value='phone' required checked" in phone_only
    both = staff_actions(
        row | {"decision_choices": {"sent": True, "messages": [{"id": "m1", "at": at,
                                                                  "text": "Keep it."}]}},
        "t",
    )  # fmt: skip
    assert "<option value='m1'>" in both and "value='message' required" in both
    assert "Clear the flag" not in both and "Move the next check" not in both
    assert staff_actions(row | {"is_open": False}, "t").endswith(
        "<p>The case is closed.</p></section><!--/staff-->"
    )
    assert staff_actions(row, None) == ""
