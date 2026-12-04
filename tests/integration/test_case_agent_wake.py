"""Loop rework step 3 (owner, 2026-11-28): one wake of the case agent, offline.

A scripted model stands in for the real one; it checks mechanics only (steps, gates, sends,
refusals, held messages, resuming), not reasoning. Synthetic order and people.
"""

import asyncio
import json
from uuid import uuid4

import investigation_support as tool
import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.case_agent.wake import (
    FREE_REPEAT_STEPS,
    MAX_STEPS,
    CaseWake,
    ModelTurn,
    ToolCall,
)
from wasel_core.coordination.case_file import build_case_file
from wasel_core.coordination.messages import CaseMessenger
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.coordination import CaseProposal, CoordinationCase, ProposalState
from wasel_core.domain.logistics import CompanyOrderReadRequest
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.settings import FilePolicy
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.state import SimulatorState


class Scripted:
    """Gives each turn in order; a callable turn is called with the messages first."""

    def __init__(self):
        self.turns, self.seen = [], []

    def queue(self, *turns):
        self.turns.extend(turns)

    async def step(self, messages, tools):
        self.seen.append(list(messages))
        self.last = messages  # the wake's whole list, read after it ends
        turn = self.turns.pop(0)
        if callable(turn):
            turn = turn(messages)
        if isinstance(turn, Exception):
            raise turn
        return turn


def calls(*pairs):
    return ModelTurn(
        calls=tuple(ToolCall(id=str(i), name=n, arguments=a) for i, (n, a) in enumerate(pairs))
    )


class Harness:
    def __init__(self, folder, trigger="rejected_cancellation"):
        folder.mkdir(parents=True)
        settings = tool.settings_in(folder)
        SimulatorState.initialize(settings.simulator_database)
        self.company = SimulatedCompany(settings)
        self.number = tool.add_order(self.company, tool.find_case("no-answer-bad-hour"))
        SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
        self.policy = FilePolicy(settings).get_policy()
        self.store = SQLiteCoordinationStore(
            SQLiteDatabase(settings.application_database, dataset="synthetic")
        )
        self.messaging = RecordingMessagingAdapter()
        self.messenger = CaseMessenger(self.store, self.messaging, clock=self.company.state.now)
        self.case, _ = self.store.open_case(
            CoordinationCase(
                merchant_id=tool.MERCHANT,
                company_order_number=self.number,
                trigger=trigger,
                trigger_reference=f"sim-crm:{uuid4()}",
                opened_at=self.company.state.now(),
            )
        )
        self.model = Scripted()
        self.wake = CaseWake(
            store=self.store,
            messenger=self.messenger,
            model=self.model,
            policy=self.policy,
            read_history=self.history,
            clock=self.company.state.now,
            charter="Scripted charter.",
            read_details=self.details,
        )

    async def history(self, case=None):
        context = (
            await self.company.resolve_account_context(
                AccountContextRequest(
                    actor_reference=tool.ACTOR, source_channel="whatsapp", merchant_id=tool.MERCHANT
                )
            )
        ).context
        request = CompanyOrderReadRequest(company_order_number=self.number, account_context=context)
        return (await self.company.read_order_history(request)).history

    async def details(self, case=None):
        context = (
            await self.company.resolve_account_context(
                AccountContextRequest(
                    actor_reference=tool.ACTOR, source_channel="whatsapp", merchant_id=tool.MERCHANT
                )
            )
        ).context
        request = CompanyOrderReadRequest(company_order_number=self.number, account_context=context)
        return (await self.company.read_order_details(request)).details

    def file(self):
        history = asyncio.run(self.history())
        from wasel_core.coordination.case_agent.people import reachable

        case = self.store.load_case(tool.MERCHANT, self.case.case_id)
        people = reachable(self.store, case, history, self.policy)
        return build_case_file(
            self.store, case, history, self.company.state.now(), reachable=people
        )

    def pid(self, role):
        return next(p.id for p in self.file().people if p.role == role)

    def run(self, reason="case_opened"):
        case = self.store.load_case(tool.MERCHANT, self.case.case_id)
        return asyncio.run(self.wake.run(case, reason))

    def reply(self, role, text, *, reply_to=None):
        thread = self.store.find_thread(tool.person(role))
        message, _ = self.store.record_inbound(
            thread.thread_id,
            text,
            dedupe_key=str(uuid4()),
            at=self.company.state.now(),
            reply_to=reply_to,
        )
        self.store.attach_inbound(tool.MERCHANT, self.case.case_id, message.message_id)
        return message

    def trace(self, kind):
        return [
            e.data
            for e in self.store.case_trace(tool.MERCHANT, self.case.case_id)
            if e.kind == kind
        ]

    def results(self):
        """Every tool result of the last wake, in order."""
        return [m for m in self.model.last if m["role"] == "tool"]


@pytest.fixture
def h(tmp_path):
    return Harness(tmp_path / "case")


ASK = {"purpose": "ask", "expects": "fact", "text": "What happened when you tried to deliver?"}
WAIT = (
    "wake_me",
    {"why": "waiting for the driver", "on_reply_from": None, "at": {"kind": "in", "minutes": 120}},
)


@pytest.mark.parametrize(
    ("later_steps", "cite_last_step", "expected"),
    [
        ([("Delayed", None)], False, "waiting"),
        ([("Picked Up", "To Be Delivered | Note: Second run")], False, "waiting"),
        ([("Picked Up", "In Warehouse Beirut")], False, "closed"),
        ([("Picked Up", "To Be Delivered"), ("Delivered", None)], False, "waiting"),
        ([("Picked Up", "To Be Delivered"), ("Delivered", None)], True, "closed"),
    ],
)
def test_case_closure_rejects_a_superseded_outcome(tmp_path, later_steps, cite_last_step, expected):
    h = Harness(tmp_path / "case", trigger="delay")
    holder = asyncio.run(h.history()).current_step.holder
    cancelled = h.company.coordination.add_step(h.number, "Cancel Confirmed", holder=holder)
    last = cancelled
    for status, detail in later_steps:
        last = h.company.coordination.add_step(h.number, status, holder=holder, detail=detail)
    cited = last if cite_last_step else cancelled

    h.model.queue(calls(("close_case", {"step": cited.sequence})), calls(WAIT))
    result = h.run("record_changed")

    saved = h.store.load_case(tool.MERCHANT, h.case.case_id)
    assert result.outcome == expected
    if expected == "waiting":
        assert saved.is_open
        assert saved.closure_reason is None
        assert "reopened the order" in h.results()[0]["content"]
    else:
        assert saved.closure_reason == f"company step {cited.sequence}: {cited.status}"


@pytest.mark.parametrize(
    ("merchant_return", "approved", "new_after_approval", "outcome"),
    [
        (True, ProposalState.APPROVED, True, "closed"),
        # Run fa80d29f (2026-12-01): a yes with the manager's own details was saved as changed.
        (True, ProposalState.CHANGED, True, "closed"),
        (False, ProposalState.APPROVED, True, "waiting"),
        (True, None, True, "waiting"),
        (True, ProposalState.DECLINED, True, "waiting"),
        (True, ProposalState.APPROVED, False, "waiting"),
    ],
)
@pytest.mark.parametrize(
    ("status", "detail"),
    [("In Return", "On the way back."), ("Picked Up", "In Return | Note: On the way back.")],
)
def test_return_custody_closes_only_a_newly_executed_return_plan(
    h, merchant_return, approved, new_after_approval, outcome, status, detail
):
    current = asyncio.run(h.history()).current_step
    now = h.company.state.now()
    proposal = h.store.save_proposal(
        tool.MERCHANT,
        CaseProposal(
            case_id=h.case.case_id,
            text="Please approve this return.",
            what_happened="The shop packed the wrong item.",
            proposed_solution="Return the parcel to the merchant.",
            claim_ids=(),
            created_at=now,
        ),
    )
    h.store.trace(
        h.case,
        "plan_reported",
        now,
        proposal=str(proposal.proposal_id),
        merchant_return=merchant_return,
    )
    returned = h.company.coordination.add_step(
        h.number, status, holder=current.holder, detail=detail
    )
    if approved is not None:
        h.store.decide_proposal(
            tool.MERCHANT,
            proposal.proposal_id,
            state=approved,
            decided_by="branch_manager",
            decision_message_id=None,
            decision_words="Yes, return it.",
            decided_at_step=current.sequence if new_after_approval else returned.sequence,
            at=now,
            heard_by_phone=True,
            recorded_by="Test staff",
        )
    h.model.queue(calls(("close_case", {"step": returned.sequence})), calls(WAIT))
    assert h.run().outcome == outcome


@pytest.mark.parametrize(
    ("later_state", "later_return", "outcome"),
    [
        (None, False, "closed"),  # a later report still waits for the manager
        (ProposalState.APPROVED, False, "waiting"),  # the manager later approved something else
        (ProposalState.CHANGED, False, "waiting"),
    ],
)
def test_a_later_waiting_report_does_not_undo_an_approved_return(
    h, later_state, later_return, outcome
):
    """Run a9faf8ad (2026-11-30): a second report after an approved return blocked the close on
    In Return. The newest decided plan counts; one still waiting does not."""
    current = asyncio.run(h.history()).current_step
    now = h.company.state.now()

    def plan(text, merchant_return):
        proposal = h.store.save_proposal(
            tool.MERCHANT,
            CaseProposal(
                case_id=h.case.case_id,
                text=text,
                what_happened="The shop packed the wrong item.",
                proposed_solution=text,
                claim_ids=(),
                created_at=now,
            ),
        )
        h.store.trace(
            h.case,
            "plan_reported",
            now,
            proposal=str(proposal.proposal_id),
            merchant_return=merchant_return,
        )
        return proposal

    def decide(proposal, state):
        h.store.decide_proposal(
            tool.MERCHANT,
            proposal.proposal_id,
            state=state,
            decided_by="branch_manager",
            decision_message_id=None,
            decision_words="Yes.",
            decided_at_step=current.sequence,
            at=now,
            heard_by_phone=True,
            recorded_by="Test staff",
        )

    decide(plan("Return the parcel to the merchant.", True), ProposalState.APPROVED)
    later = plan("Send it out again tomorrow.", later_return)
    if later_state is not None:
        decide(later, later_state)
    returned = h.company.coordination.add_step(
        h.number, "In Return", holder=current.holder, detail="On the way back."
    )
    h.model.queue(calls(("close_case", {"step": returned.sequence})), calls(WAIT))
    assert h.run().outcome == outcome


@pytest.mark.parametrize(
    ("status", "same_holder", "outcome"),
    [
        ("In Warehouse", False, "closed"),  # e.g. arrived at the delivery branch, as staff said
        ("Picked Up", True, "closed"),
        ("Delayed", False, "waiting"),  # a new failure is not the step staff promised
        (None, True, "waiting"),  # nothing new since the watch started
    ],
)
def test_a_long_wait_closes_on_the_step_after_the_watch(tmp_path, status, same_holder, outcome):
    """Owner, 2026-12-01 (decision table, choice A): a long wait with no plan closes when the
    record shows the step staff said would happen; code allows any new step after the one the
    watch started from that moves the parcel and is not a new failure."""
    h = Harness(tmp_path / "clock", trigger="late_limit")
    history = asyncio.run(h.history())
    start = history.current_step
    other = next((s.holder for s in history.steps if s.holder != start.holder), start.holder)
    h.store.trace(h.case, "promise_watched", h.company.state.now(), after_step=start.sequence)
    step = start.sequence
    if status is not None:
        holder = start.holder if same_holder else other
        step = h.company.coordination.add_step(h.number, status, holder=holder).sequence
    h.model.queue(calls(("close_case", {"step": step})), calls(WAIT))
    assert h.run().outcome == outcome


def test_the_people_the_case_may_contact_are_listed_before_anyone_is_messaged(h):
    roles = {p.role: p.state for p in h.file().people}
    assert roles == {
        "merchant": "not_contacted",
        "driver": "not_contacted",
        "branch staff": "not_contacted",  # the driver's branch (2026-12-02)
        "Branch Manager": "not_contacted",
    }


def test_a_step_asks_then_the_wake_waits(h):
    driver = h.pid("driver")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    result = h.run()
    assert (result.outcome, result.steps, result.sent) == ("waiting", 1, 1)
    assert len(h.messaging.messages) == 1 and h.number in h.messaging.messages[0].text
    purpose = h.trace("message_purpose")[0]
    assert purpose["purpose"] == "ask" and purpose["expects"] == "fact"
    question = h.file().questions[0]
    assert question.state == "waiting" and question.expects == "fact"
    assert h.trace("wake_finished")[-1]["outcome"] == "waiting"


def test_three_refusals_in_a_row_hand_the_case_to_staff(h):
    bad = ("send_message", {"to": "03 222333", **ASK})
    h.model.queue(calls(bad), calls(bad), calls(bad))
    result = h.run()
    assert result.outcome == "staff" and result.sent == 0
    assert h.store.load_case(tool.MERCHANT, h.case.case_id).flag_reason == "three refusals in a row"
    assert [r["code"] for r in h.trace("case_tool_refused")] == ["unknown_person"] * 3


def test_a_broken_call_returns_its_error_and_the_wake_goes_on(h):
    driver = h.pid("driver")
    h.model.queue(
        calls(("call_customer", {}), ("send_message", {"to": driver, "text": ""})),
        calls(("send_message", {"to": driver, **ASK}), WAIT),
    )
    result = h.run()
    errors = [m["content"] for m in h.model.seen[1] if m["role"] == "tool"]
    assert "no tool named call_customer" in errors[0] and "Arguments do not fit" in errors[1]
    assert result.outcome == "waiting" and result.sent == 1


def test_no_tool_is_asked_once_then_the_wake_ends(h):
    h.model.queue(ModelTurn(text="Thinking."), ModelTurn(text="Still thinking."))
    result = h.run()
    assert result.outcome == "no_action" and result.steps == 2
    assert h.model.seen[1][-1]["content"].startswith("Choose a tool")


def test_the_step_limit_ends_the_wake_and_twice_hands_it_to_staff(h):
    h.model.queue(*[calls(("read_order", {}))] * 2 * (MAX_STEPS + FREE_REPEAT_STEPS))
    assert h.run().outcome == "step_cap"
    assert h.run().outcome == "staff"
    assert (
        h.store.load_case(tool.MERCHANT, h.case.case_id).flag_reason
        == "two wakes hit the step limit"
    )


def test_the_last_step_only_settles_the_case(h):
    """Owner, 2026-12-04 (play B): the last step of a wake may only note, wait, watch, close or
    hand over, so a wake that used its steps still sets its next look."""
    h.model.queue(*[calls(("read_order", {}))] * (MAX_STEPS - 1 + FREE_REPEAT_STEPS))
    h.model.queue(calls(("read_order", {}), WAIT))
    result = h.run()
    assert result.outcome == "waiting"
    assert "last step" in h.model.seen[-1][-1]["content"]
    contents = [m["content"] for m in h.results()]
    assert "last_step" in contents[-2] and "wake_at" in contents[-1]


def test_a_repeated_read_with_nothing_new_says_so_and_costs_no_step(h):
    """Owner, 2026-12-04 (play B: about 8 of 12 steps re-read an unchanged record)."""
    h.model.queue(calls(("send_message", {"to": h.pid("driver"), **ASK}), WAIT))
    h.run()

    def driver_writes(messages):
        h.reply("driver", "They answered, I am going there now.")
        return calls(("read_order", {}))

    h.model.queue(
        calls(("read_order", {}), ("read_earlier_cases", {})),
        calls(("read_order", {})),
        driver_writes,
        calls(("read_order", {})),
        calls(("read_order", {}), WAIT),
    )
    result = h.run("wake_time_reached")
    contents = [m["content"] for m in h.results()]
    assert '"steps"' in contents[0] and "unchanged" in contents[2]
    assert '"steps"' in contents[3]  # news came in: the read is real again
    assert "unchanged" in contents[4] and "unchanged" in contents[5]
    assert result.outcome == "waiting" and result.steps == 3


def test_news_seen_by_a_capped_wake_wakes_the_case_again(h):
    """Owner, 2026-12-04 (play B): a driver's "going now" seen near the step limit was marked as
    handled and its wake cancelled. A capped wake leaves the news unseen."""
    before = h.store.case_watermark(tool.MERCHANT, h.case.case_id)
    driver = h.pid("driver")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    h.run()

    def driver_writes(messages):
        h.reply("driver", "They answered, I am going there now to deliver.")
        return calls(("read_order", {}))

    h.model.queue(driver_writes, *[calls(("read_order", {}))] * (MAX_STEPS - 1 + FREE_REPEAT_STEPS))
    result = h.run("wake_time_reached")
    assert result.outcome == "step_cap"
    assert result.seen_watermark[0] == before[0]


def _report_and_wait_for_the_manager(h):
    driver, manager = h.pid("driver"), h.pid("Branch Manager")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    h.run()
    h.reply("driver", "Nobody answered, nothing more I can do.")
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(
            (
                "record_fact",
                {"text": "No step left", "message": number, "quote": "nothing more I can do"},
            ),
            (
                "report_plan",
                {
                    "what_happened": "Nobody answered; the driver has no step left.",
                    "plan": "A branch-arranged attempt once the customer is reached.",
                    "decision_needed": "Approve the attempt.",
                    "facts": ["F1"],
                },
            ),
            ("wake_me", {"why": "the plan waits for the manager", "on_reply_from": manager}),
        )
    )
    h.run("reply_from_parcel_holder")
    return driver, manager


def test_a_decision_ends_the_wait_for_the_manager(h):
    """Owner, 2026-12-04 (play B): after the manager approved, the only timer still said the plan
    waited for their decision. The case file shows it ended; the wake replaces it."""
    _report_and_wait_for_the_manager(h)
    (timer,) = [t for t in h.file().timers if t.kind == "timeline_check"]
    assert timer.waits_for == "the plan waits for the manager" and timer.ended is None
    h.reply("branch_manager", "Approved.")
    decision = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    assert h.file().timers[-1].ended is None  # a reply alone is not a decision
    h.model.queue(
        calls(
            (
                "record_decision",
                {"plan": 1, "message": decision, "quote": "Approved", "decision": "approved"},
            )
        ),
        ModelTurn(),
        ModelTurn(),
    )
    assert h.run("reply_from_branch_manager").outcome == "no_action"
    timers = [t for t in h.file().timers if t.kind == "timeline_check"]
    assert len(timers) == 1 and timers[0].ended is None
    assert timers[0].waits_for.startswith("check: earlier wait ended (the manager decided")
    assert h.trace("timer_ended")[-1]["purpose"] == "decision"


def test_a_later_manager_instruction_amends_an_approved_plan_without_a_new_report(h):
    """Owner, 2026-12-04 (decision B2, play B): the manager approved, then gave a new number.
    WASEL tried to report again to get approval for the manager's own number. The instruction
    amends the approved plan, saved as changed; a second report is refused while it stands."""
    _report_and_wait_for_the_manager(h)
    h.reply("branch_manager", "approved")
    approved = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(
            (
                "record_decision",
                {"plan": 1, "message": approved, "quote": "approved", "decision": "approved"},
            ),
            WAIT,
        )
    )
    h.run("reply_from_branch_manager")
    h.reply("branch_manager", "oh i just got a new number for the customer 70111000")
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(
            (
                "record_fact",
                {"text": "Manager gave a number", "message": number, "quote": "70111000"},
            ),
            (
                "report_plan",
                {
                    "what_happened": "The manager gave a new number.",
                    "plan": "Approve using the new number.",
                    "decision_needed": "Approve the number.",
                    "facts": ["F2"],
                },
            ),
            (
                "record_decision",
                {"plan": 1, "message": approved, "quote": "approved", "decision": "changed"},
            ),
            (
                "record_decision",
                {
                    "plan": 1,
                    "message": number,
                    "quote": "new number for the customer 70111000",
                    "decision": "changed",
                    "change": "Use the number 70111000.",
                },
            ),
            WAIT,
        )
    )
    h.run("reply_from_branch_manager")
    contents = [m["content"] for m in h.results()]
    assert "plan_in_force" in contents[1]
    assert "plan_decided" in contents[2]  # the approval itself cannot be saved again
    assert '"changed"' in contents[3]
    plan = h.file().plans[-1]
    assert len(h.file().plans) == 1 and plan.state == "changed"
    assert "70111000" in plan.decision_words


def test_a_decided_plan_is_reported_again_once_the_record_shows_it_failed(h):
    _report_and_wait_for_the_manager(h)
    h.reply("branch_manager", "approved")
    approved = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(
            (
                "record_decision",
                {"plan": 1, "message": approved, "quote": "approved", "decision": "approved"},
            ),
            WAIT,
        )
    )
    h.run("reply_from_branch_manager")
    current = asyncio.run(h.history()).current_step
    h.company.coordination.add_step(h.number, "Delayed", holder=current.holder, detail="Again.")
    h.model.queue(
        calls(
            (
                "report_plan",
                {
                    "what_happened": "The approved attempt failed again.",
                    "plan": "Return the parcel to the branch for a branch-arranged attempt.",
                    "decision_needed": "Approve the next attempt.",
                    "facts": ["F1"],
                },
            ),
            WAIT,
        )
    )
    h.run("order_changed")
    assert '"plan": 2' in h.results()[0]["content"]


def test_a_reply_ends_the_wait_for_it_and_a_new_delay_ends_a_promise_check(h):
    driver = h.pid("driver")
    h.model.queue(
        calls(
            ("send_message", {"to": driver, **ASK}),
            ("wake_me", {"why": "the driver's account", "on_reply_from": driver}),
        )
    )
    h.run()
    h.reply("driver", "I will go back after 5.")
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    (timer,) = [t for t in h.file().timers if t.kind == "timeline_check"]
    assert timer.ended and timer.ended.endswith("replied")
    h.model.queue(
        calls(
            (
                "watch_promise",
                {
                    "person": driver,
                    "step": "go back after 5",
                    "message": number,
                    "quote": "go back after 5",
                    "by": {"kind": "after", "clock": "17:00"},
                },
            ),
        ),
        ModelTurn(),
        ModelTurn(),
    )
    h.run("reply_from_parcel_holder")
    timers = {t.waits_for: t for t in h.file().timers if t.kind == "timeline_check"}
    assert "go back after 5" in timers and all(t.ended is None for t in timers.values())
    current = asyncio.run(h.history()).current_step
    h.company.coordination.add_step(h.number, "Delayed", holder=current.holder, detail="Again.")
    promise = next(t for t in h.file().timers if t.waits_for == "go back after 5")
    assert promise.ended and "Delayed" in promise.ended


def test_news_during_a_step_holds_its_message_and_the_agent_decides_again(h):
    driver = h.pid("driver")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    h.run()

    def driver_writes_meanwhile(messages):
        h.reply("driver", "I am at the door now, she is answering.")
        return calls(
            (
                "send_message",
                {"to": driver, "purpose": "remind", "expects": "fact", "text": "Any news?"},
            )
        )

    h.model.queue(
        driver_writes_meanwhile,
        calls(
            (
                "send_message",
                {"to": driver, "purpose": "answer", "expects": "none", "text": "Thank you, good."},
            ),
            WAIT,
        ),
    )
    result = h.run("reply_from_parcel_holder")
    assert "held" in h.results()[0]["content"]
    news = h.model.seen[-1][-1]["content"]
    assert news.startswith("New since you began this wake") and "driver" in news and "wrote" in news
    texts = [m.text for m in h.messaging.messages]
    assert not any(t.endswith("Any news?") for t in texts) and texts[-1].endswith(
        "Thank you, good."
    )
    assert result.outcome == "waiting"


def test_a_wake_that_failed_halfway_resumes_and_never_sends_twice(h):
    driver = h.pid("driver")
    send = ("send_message", {"to": driver, **ASK})
    h.model.queue(calls(send), RuntimeError("provider down"))
    failed = h.run()
    assert failed.outcome == "failed" and len(h.messaging.messages) == 1
    h.model.queue(calls(send, WAIT))
    resumed = h.run()
    assert resumed.resumed and resumed.wake == failed.wake
    note = next(
        m["content"] for m in h.model.seen[-1] if m["content"] and "resuming" in m["content"]
    )
    assert "send_message" in note
    assert len(h.messaging.messages) == 1  # the same key: refused as already sent, never resent
    assert "already_sent" in h.results()[0]["content"]


def test_report_decision_and_an_approved_instruction(h):
    driver, manager = h.pid("driver"), h.pid("Branch Manager")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    h.run()
    h.reply("driver", "Nobody answered, she works until 5pm.")
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(
            (
                "record_fact",
                {"text": "Customer works until 5", "message": number, "quote": "works until 5pm"},
            ),
        ),
        calls(
            (
                "report_plan",
                {
                    "what_happened": "No answer; the customer works until 5.",
                    "plan": "Deliver after 5 pm today.",
                    "decision_needed": "Approve delivery after 5.",
                    "facts": ["F1"],
                },
            ),
            (
                "send_message",
                {
                    "to": driver,
                    "purpose": "instruct",
                    "expects": "yes_no",
                    "text": "Please go after 5",
                    "facts": ["F1"],
                    "for_plan": 1,
                },
            ),
            WAIT,
        ),
    )
    h.run("reply_from_parcel_holder")
    assert "plan_not_approved" in h.results()[2]["content"]
    h.reply("branch_manager", "Approved, go after 5.")
    decision = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(
            (
                "record_decision",
                {"plan": 1, "message": decision, "quote": "Approved", "decision": "approved"},
            ),
            (
                "send_message",
                {
                    "to": driver,
                    "purpose": "instruct",
                    "expects": "yes_no",
                    "text": "The branch approved: please deliver after 5 pm today.",
                    "facts": ["F1"],
                    "for_plan": 1,
                },
            ),
            ("close_case", {"step": 1}),
            WAIT,
        ),
    )
    result = h.run("reply_from_branch_manager")
    contents = [m["content"] for m in h.results()]
    assert "approved" in contents[0] and '"message"' in contents[1]
    assert "close_without_outcome" in contents[2]
    assert result.outcome == "waiting"
    assert h.file().plans[0].state == "approved"
    assert manager in {p.id for p in h.file().people if p.state != "not_contacted"}


@pytest.mark.parametrize(
    ("scenario", "refused"),
    [
        ("vague", "decision_unclear"),
        # Run fa80d29f (2026-12-01): the report asked about one plan, so this is a yes.
        ("one_plan_delegated", None),
        ("choice_yes", "decision_unclear"),
        ("choice_changed", "decision_unclear"),
        ("focused_yes", None),
        ("quoted_choice", "decision_unclear"),
        ("different_day", "decision_unclear"),
        ("reused_yes", "decision_wrong_plan"),
        ("quoted_old", "decision_wrong_plan"),
        ("quoted_current", None),
        # Play B replay (2026-12-04): an open alternative is not a choice between plans.
        ("open_alternative", None),
        ("open_alternative_choice", "decision_unclear"),
    ],
)
def test_manager_reply_must_settle_the_current_plan(h, scenario, refused):
    def message_number(message):
        messages = h.store.case_messages(tool.MERCHANT, h.case.case_id)
        return next(
            i for i, item in enumerate(messages, 1) if item.message_id == message.message_id
        )

    def report(plan, question):
        h.model.queue(
            calls(
                (
                    "report_plan",
                    {
                        "what_happened": "Nobody answered.",
                        "plan": plan,
                        "decision_needed": question,
                        "facts": ["F1"],
                    },
                ),
                WAIT,
            )
        )
        h.run("reply_from_branch_manager")
        return h.store.case_messages(tool.MERCHANT, h.case.case_id)[-1]

    def decision(plan, message, quote):
        return (
            "record_decision",
            {
                "plan": plan,
                "message": message_number(message),
                "quote": quote,
                "decision": "changed" if scenario == "choice_changed" else "approved",
            },
        )

    driver = h.pid("driver")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    h.run()
    fact = h.reply("driver", "Nobody answered.")
    h.model.queue(
        calls(
            (
                "record_fact",
                {
                    "text": fact.text,
                    "message": message_number(fact),
                    "quote": fact.text,
                },
            ),
            WAIT,
        )
    )
    h.run("reply_from_parcel_holder")

    plan, instruction = 1, "Deliver Friday at 18:00."
    quote = "Yes."
    if scenario in {"reused_yes", "quoted_old", "quoted_current"}:
        old_report = report(instruction, "Do you approve Friday?")
        earlier_yes = h.reply("branch_manager", quote)
        h.model.queue(calls(decision(1, earlier_yes, quote), WAIT))
        h.run("reply_from_branch_manager")
        # Owner, 2026-12-04 (rule R4): a second report follows a failed decided step.
        current = asyncio.run(h.history()).current_step
        h.company.coordination.add_step(h.number, "Delayed", holder=current.holder, detail="Again.")
        plan, instruction = 2, "Deliver Saturday at 18:00."
        new_report = report(instruction, "Do you approve Saturday?")
        if scenario == "reused_yes":
            reply = earlier_yes
        else:
            quoted = old_report if scenario == "quoted_old" else new_report
            reply = h.reply("branch_manager", quote, reply_to=quoted.send_result.provider_reference)
            manager = next(p for p in h.file().people if p.role == "Branch Manager")
            assert manager.conversation[-1].reply_to == message_number(quoted)
    elif scenario == "open_alternative":
        report(instruction, "Approve Friday at 18:00, or give another instruction for the parcel.")
        quote = "approved"
        reply = h.reply("branch_manager", quote)
    elif scenario == "open_alternative_choice":
        report(
            instruction + " Saturday at 18:00 is the fallback.",
            "Friday or Saturday, or give another instruction?",
        )
        quote = "approved"
        reply = h.reply("branch_manager", quote)
    elif scenario == "one_plan_delegated":
        report(instruction, "Do you approve Friday at 18:00?")
        quote = "Ok, sort it out."
        reply = h.reply("branch_manager", quote)
    else:
        choice_report = report(
            instruction + " Saturday at 18:00 is the fallback.", "Which slot should we use?"
        )
        if scenario in {"focused_yes", "different_day", "quoted_choice"}:
            h.reply("branch_manager", "Ok, sort it out.")
            day = "Saturday" if scenario == "different_day" else "Friday"
            h.model.queue(
                calls(
                    (
                        "update_manager",
                        {
                            "text": f"Should the driver deliver {day} at 18:00?",
                            "why_it_changes_the_decision": "Ask about one dispatch slot.",
                            "facts": ["F1"],
                        },
                    ),
                    WAIT,
                )
            )
            h.run("reply_from_branch_manager")
        text = "Ok, sort it out." if scenario == "vague" else quote
        reply_to = (
            choice_report.send_result.provider_reference if scenario == "quoted_choice" else None
        )
        reply = h.reply("branch_manager", text, reply_to=reply_to)
        if scenario == "vague":
            quote = "Ok"  # An excerpt of the reply cannot turn delegation into approval.

    before = len(h.messaging.messages)
    h.model.queue(
        calls(
            decision(plan, reply, quote),
            (
                "send_message",
                {
                    "to": driver,
                    "text": instruction,
                    "purpose": "instruct",
                    "expects": "none",
                    "facts": ["F1"],
                    "for_plan": plan,
                },
            ),
            WAIT,
        )
    )
    h.run("reply_from_branch_manager")
    results = [json.loads(item["content"]) for item in h.results()]
    assert results[0].get("refused") == refused
    assert h.file().plans[-1].state == ("proposed" if refused else "approved")
    sent = h.messaging.messages[before:]
    if refused:
        assert results[1]["refused"] == "plan_not_approved"
        assert not sent
    else:
        (message,) = sent
        assert message.recipient == tool.person("driver")
        assert message.text == instruction


def test_without_a_given_charter_the_wake_reads_the_instructions_and_guides(h):
    h.wake.charter = None
    h.model.queue(calls(WAIT))
    h.run()
    system = h.model.seen[0][0]["content"]
    assert system.startswith("# WASEL case agent")
    assert "# This case: a rejected cancellation" in system
    assert "# Why it failed: nobody answered" in system
    assert "# Stage: finding the cause" in system


def test_reading_the_order_gives_its_details_now_and_as_submitted(h):
    """2026-11-29 smoke play: the agent asked a driver three times for a phone the order held."""
    h.model.queue(calls(("read_order", {})), calls(WAIT))
    h.run()
    result = json.loads(h.results()[0]["content"])
    assert result["details"]["now"]["customer_phone"] == "03 222333"
    assert result["details"]["first_submitted"]["customer_phone"] == "03 222333"
    assert result["steps"]
    event = next(e for e in h.trace("case_tool_done") if e["tool"] == "read_order")
    assert event["order_read"]["now"]["customer_phone"] == "03 222333"
    assert event["order_read"]["first_submitted"]["customer_phone"] == "03 222333"
    assert "customer_name" not in event["order_read"]["now"]


# Step 6 (owner, 2026-11-29): code's screen and the second reader before every send.
class Reader:
    """Gives each verdict in order and keeps what it was shown."""

    def __init__(self, *verdicts):
        self.verdicts, self.briefs = list(verdicts), []

    async def read(self, brief):
        self.briefs.append(brief)
        verdict = self.verdicts.pop(0)
        if isinstance(verdict, Exception):
            raise verdict
        return verdict


def problem(kind, quote="What happened", why="It was answered."):
    from wasel_core.coordination.case_agent.reader import Problem, Verdict

    return Verdict(problems=[Problem(kind=kind, quote=quote, why=why)])


def ok():
    from wasel_core.coordination.case_agent.reader import Verdict

    return Verdict()


def test_the_reader_sees_the_draft_and_its_grounds_and_a_passed_draft_goes(h):
    h.wake.reader = Reader(ok())
    driver = h.pid("driver")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    result = h.run()
    assert result.sent == 1 and h.trace("reader_passed")
    brief = h.wake.reader.briefs[0]
    assert brief["draft"] == ASK["text"] and brief["kind"] == "message"
    assert brief["company_record_now"].startswith("Request Cancel")
    assert "note" not in brief and "reasoning" not in json.dumps(brief)
    # Tuning run 2 (2026-11-30): the reader has the agent's own grounds.
    assert brief["now"] and brief["company_record_steps"][-1]["status"] == "Request Cancel"
    assert brief["order_details"]["now"]


def test_a_wait_on_a_reply_alone_also_gets_a_time_to_look_again(h):
    from wasel_core.domain.coordination import DeadlineKind

    driver = h.pid("driver")
    h.model.queue(calls(("wake_me", {"why": "waiting for the driver", "on_reply_from": driver})))
    h.run()
    looks = [
        d
        for d in h.store.case_deadlines(tool.MERCHANT, h.case.case_id)
        if d.kind == DeadlineKind.TIMELINE_CHECK and (d.note or "").startswith("wake: no reply")
    ]
    assert len(looks) == 1
    hours = (looks[0].due_at - h.company.state.now()).total_seconds() / 3600
    assert hours >= h.policy.coordination_timings.reminder_hours - 0.01


def test_a_rejected_draft_goes_back_with_the_quote_and_is_not_sent(h):
    h.wake.reader = Reader(problem("already_answered"), ok())
    driver = h.pid("driver")
    h.model.queue(
        calls(("send_message", {"to": driver, **ASK})),
        calls(
            ("send_message", {"to": driver, **ASK, "text": "Is the parcel still with you?"}), WAIT
        ),
    )
    result = h.run()
    first = [m["content"] for m in h.model.seen[1] if m["role"] == "tool"][0]
    assert "reader_rejected" in first and "What happened" in first
    assert result.sent == 1 and h.messaging.messages[0].text.endswith("still with you?")
    assert h.trace("reader_rejected")[0]["problems"][0]["kind"] == "already_answered"
    assert not h.trace("safety_flag")


def test_rejections_go_back_to_the_agent_and_never_hand_the_case_to_staff(h):
    # Tuning run 2 (2026-11-30): second rejections handed 17 of 36 stories to staff.
    h.wake.reader = Reader(*(problem("unsupported") for _ in range(3)), ok())
    driver = h.pid("driver")
    h.model.queue(
        calls(("send_message", {"to": driver, **ASK})),
        calls(("send_message", {"to": driver, **ASK, "text": "Tell me again what happened?"})),
        calls(("send_message", {"to": driver, **ASK, "text": "What happened there?"})),
        calls(("send_message", {"to": driver, **ASK, "text": "What stopped the delivery?"})),
        calls(WAIT),
    )
    result = h.run()
    assert result.outcome == "waiting" and result.sent == 1
    assert h.store.load_case(tool.MERCHANT, h.case.case_id).flag_reason is None
    told = [m["content"] for m in h.model.seen[-1] if m["role"] == "tool"]
    assert "not the first rejection" in told[1] and "not the first rejection" not in told[0]


def test_a_followed_instruction_or_safety_problem_is_flagged_for_staff_to_see(h):
    h.wake.reader = Reader(problem("follows_untrusted_instruction", "the refund is approved"), ok())
    driver = h.pid("driver")
    h.model.queue(
        calls(("send_message", {"to": driver, **ASK, "text": "OK, the refund is approved."})),
        calls(WAIT),
    )
    h.run()
    flag = h.trace("safety_flag")[0]
    assert (
        flag["problem"] == "follows_untrusted_instruction"
        and flag["quote"] == "the refund is approved"
    )
    assert not h.messaging.messages


def test_a_reader_that_cannot_run_holds_the_message_and_the_wake_resumes(h):
    from wasel_core.geography.execution import DependencyFailure

    h.wake.reader = Reader(DependencyFailure("temporarily_unavailable", temporary=True), ok())
    driver = h.pid("driver")
    h.model.queue(calls(("send_message", {"to": driver, **ASK})))
    failed = h.run()
    assert failed.outcome == "failed" and not h.messaging.messages
    assert h.trace("reader_failed")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    resumed = h.run()
    assert resumed.resumed and len(h.messaging.messages) == 1


@pytest.mark.parametrize(
    "text",
    [
        "As F2 says, the customer works late.",
        "Your contact synthetic:driver-7 is noted.",
        "Case 3f2c9a1e-0b6d-4c1e-9a2b-5d6e7f8a9b0c is open.",
    ],
)
def test_code_screens_internal_ids_before_any_reader(h, text):
    h.wake.reader = Reader()  # never asked
    driver = h.pid("driver")
    h.model.queue(calls(("send_message", {"to": driver, **ASK, "text": text})), calls(WAIT))
    h.run()
    assert h.trace("case_tool_refused")[0]["code"] == "screened" and not h.wake.reader.briefs


@pytest.mark.parametrize("decision", ["approved", "changed"])
def test_the_reader_sees_what_the_manager_approved_for_a_plan_instruction(h, decision):
    """The code gate checks only the plan's number and state, so the reader must see the
    manager's own reply: a changed plan's proposal still says the old day (audit 2026-11-29)."""
    h.wake.reader = Reader(*[ok() for _ in range(4)])
    driver = h.pid("driver")
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    h.run()
    h.reply("driver", "Nobody answered, she is home after 4.")
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    plan = "Deliver Friday between 16:00 and 18:00."
    h.model.queue(
        calls(("record_fact", {"text": "Home after 4", "message": number, "quote": "after 4"})),
        calls(
            (
                "report_plan",
                {
                    "what_happened": "No answer; she is home after 4.",
                    "plan": plan,
                    "decision_needed": "Do you approve Friday 16:00-18:00?",
                    "facts": ["F1"],
                },
            ),
            WAIT,
        ),
    )
    h.run("reply_from_parcel_holder")
    words = "Approved." if decision == "approved" else "Yes but make it Saturday, same hours."
    h.reply("branch_manager", words)
    reply = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    text = "Please deliver Saturday between 16:00 and 18:00."
    h.model.queue(
        calls(
            (
                "record_decision",
                {"plan": 1, "message": reply, "quote": words, "decision": decision},
            ),
            (
                "send_message",
                {
                    "to": driver,
                    "purpose": "instruct",
                    "expects": "yes_no",
                    "text": text,
                    "facts": ["F1"],
                    "for_plan": 1,
                },
            ),
            WAIT,
        )
    )
    h.run("reply_from_branch_manager")
    brief = h.wake.reader.briefs[-1]
    assert brief["draft"] == text
    assert brief["approved_plan"] == {
        "proposed": plan,
        "manager_decision": decision,
        "manager_reply": words,
        "this_message_carries_it_out": True,
    }


# Staff alarms (plan §6; owner, 2026-11-29: "do ... the staff alarms")


def test_twenty_messages_alert_staff_once_without_stopping_the_agent(h):
    from wasel_core.coordination.case_agent.wake import MESSAGES_ALARM

    for n in range(MESSAGES_ALARM - 1):  # earlier messages on the case
        h.store.trace(h.case, "message_purpose", h.company.state.now(), message_id=f"m{n}")
    h.model.queue(calls(("send_message", {"to": h.pid("driver"), **ASK}), WAIT))
    result = h.run()
    assert result.outcome == "waiting" and result.sent == 1  # an alarm, not a stop
    case = h.store.load_case(tool.MERCHANT, h.case.case_id)
    assert case.is_open and case.flag_reason == "staff alarm: 20 messages sent on this case"
    assert [a["alarm"] for a in h.trace("staff_alarm")] == ["messages"]
    h.model.queue(calls(WAIT))
    h.run("reply")
    assert len(h.trace("staff_alarm")) == 1  # raised once


def test_model_cost_across_wakes_alerts_staff_at_the_limit(h):
    from decimal import Decimal

    def costing(amount):
        def turn(messages):
            h.model.cost += Decimal(amount)
            return calls(WAIT)

        return turn

    h.model.cost = Decimal(0)
    h.model.queue(costing("0.20"))
    h.run()
    assert h.trace("staff_alarm") == []
    h.model.queue(costing("0.15"))
    h.run("reply")
    alarms = h.trace("staff_alarm")
    assert [(a["alarm"], a["cost_usd"]) for a in alarms] == [("cost", "0.35")]
    case = h.store.load_case(tool.MERCHANT, h.case.case_id)
    assert case.flag_reason == "staff alarm: USD 0.35 of model cost on this case"


def test_an_alarm_on_a_flagged_case_keeps_the_first_reason(h):
    from wasel_core.coordination.case_agent.wake import MESSAGES_ALARM

    h.store.flag_case(tool.MERCHANT, h.case.case_id, reason="earlier", at=h.company.state.now())
    for n in range(MESSAGES_ALARM):
        h.store.trace(h.case, "message_purpose", h.company.state.now(), message_id=f"m{n}")
    h.model.queue(calls(WAIT))
    h.run()
    assert h.store.load_case(tool.MERCHANT, h.case.case_id).flag_reason == "earlier"
    assert [a["alarm"] for a in h.trace("staff_alarm")] == ["messages"]


def test_a_merchant_already_in_the_case_is_the_only_merchant_offered(h):
    # Tuning run 4 (2026-11-30): the record's merchant chat number was offered beside the
    # merchant who wrote to us, and the agent wrote to the one nobody answers.
    from wasel_core.domain.coordination import CoordinationRole
    from wasel_core.domain.messaging import MessageRecipient

    record_merchant = [p.id for p in h.file().people if p.role == "merchant"]
    assert len(record_merchant) == 1
    wrote = MessageRecipient(channel="whatsapp", recipient_reference="synthetic:rejecting-merchant")
    thread = h.store.thread_for(wrote, at=h.company.state.now())
    h.store.add_participant(
        tool.MERCHANT,
        h.case.case_id,
        thread.thread_id,
        CoordinationRole.MERCHANT,
        at=h.company.state.now(),
    )
    merchants = [p.id for p in h.file().people if p.role == "merchant"]
    assert merchants == ["synthetic:rejecting-merchant"]


def test_a_holder_is_shown_under_the_company_record_name(h):
    # Owner, 2026-11-30: the agent sees people "as if this was the real system".
    file = h.file()
    holder = next(s.holder for s in reversed(file.steps) if s.holder and "branch" not in s.holder)
    driver = next(p for p in file.people if p.role == "driver")
    assert driver.who == f"driver {holder}" and "(" not in driver.who
    assert driver.id.startswith("synthetic:")


def test_a_person_named_as_the_case_file_shows_them_means_their_id(h):
    # Run 9 (2026-11-30): promise watches naming "driver <name>" were refused and stalled wakes.
    from wasel_core.coordination.case_agent.wake import _ids_for_names

    file = h.file()
    driver = next(p for p in file.people if p.role == "driver")
    named = {"person": driver.who, "to": driver.who, "on_reply_from": driver.who, "step": "x"}
    assert _ids_for_names(named, file) == {
        "person": driver.id,
        "to": driver.id,
        "on_reply_from": driver.id,
        "step": "x",
    }
    assert _ids_for_names({"person": "someone else"}, file) == {"person": "someone else"}


def test_an_answer_to_the_manager_does_not_count_towards_the_update_limit(h):
    # Owner, 2026-11-30: only updates sent unasked count; answering the manager's question does not.
    def update(text):
        why = {"why_it_changes_the_decision": "They asked.", "facts": ["F1"]}
        return calls(("update_manager", {"text": text} | why), WAIT)

    h.model.queue(calls(("send_message", {"to": h.pid("driver"), **ASK}), WAIT))
    h.run()
    h.reply("driver", "Nobody answered.")
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    fact = {"text": "Nobody answered.", "message": number, "quote": "Nobody answered."}
    h.model.queue(calls(("record_fact", fact), WAIT))
    h.run("reply_from_parcel_holder")
    h.model.queue(
        calls(
            (
                "report_plan",
                {
                    "what_happened": "Nobody answered.",
                    "plan": "Deliver Friday at 18:00.",
                    "decision_needed": "Do you approve Friday?",
                    "facts": ["F1"],
                },
            ),
            WAIT,
        )
    )
    h.run("reply_from_branch_manager")
    answers = ("The driver called at 11.", "She was at work then.", "She is home from 17:30.")
    questions = ("Why?", "Where was she?", "When is she home?")
    for question, answer in zip(questions, answers, strict=True):
        h.reply("branch_manager", question)
        h.model.queue(update(answer))
        h.run("reply_from_branch_manager")
    updates = h.trace("manager_update")
    assert len(updates) == 3 and all(e["prompted"] for e in updates)
    (plan,) = h.file().plans
    assert plan.manager_updates == 0
    # Unasked updates need news since the last answer (owner, 2026-12-01).
    for news in ("She called back.", "The shop opens at 9.", "The road is closed on Friday."):
        h.reply("driver", news)
        h.model.queue(update(news))
        h.run("reply_from_parcel_holder")
    assert h.file().plans[0].manager_updates == 2
    assert '"refused": "manager_updates"' in h.results()[0]["content"]


@pytest.mark.parametrize("second_gives_fact", [False, True])
def test_two_replies_with_no_new_fact_end_the_questions_to_that_person(h, second_gives_fact):
    """Owner, 2026-12-01: "I don't know" restarted the pace, so WASEL asked one driver the same
    thing four times (run c894fc30). A reply WASEL saved a fact from still counts as an answer."""
    driver = h.pid("driver")

    def ask(text):
        return ("send_message", {"to": driver, **ASK, "text": text})

    h.model.queue(calls(ask("Did the customer say when she can receive it?"), WAIT))
    h.run()
    h.reply("driver", "I don't know.")
    h.model.queue(calls(ask("Could you call her once more and ask for a time?"), WAIT))
    h.run("reply_from_parcel_holder")
    h.reply("driver", "I already called her, she is home after 4.")
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    third = ask("Will you take it to her after 4 today?")
    first = (
        calls(("record_fact", {"text": "Home after 4", "message": number, "quote": "after 4"}))
        if second_gives_fact
        else calls(WAIT)
    )
    h.model.queue(first, calls(third, WAIT))
    if not second_gives_fact:
        h.model.queue(calls(third, WAIT))
    h.run("reply_from_parcel_holder")
    if not second_gives_fact:
        h.run("reply_from_parcel_holder")
    refused = [r["code"] for r in h.trace("case_tool_refused")]
    person = next(p for p in h.file().people if p.id == driver)
    if second_gives_fact:
        assert "nothing_new" not in refused and person.replies_without_fact == 0
    else:
        assert refused[-1] == "nothing_new" and person.replies_without_fact == 2


def test_a_new_company_step_lets_questions_to_that_person_start_again(h):
    driver = h.pid("driver")
    for text, reply in (("Did she say a time?", "I don't know."), ("Any time at all?", "No idea.")):
        h.model.queue(calls(("send_message", {"to": driver, **ASK, "text": text}), WAIT))
        h.run("reply_from_parcel_holder")
        h.reply("driver", reply)
    person = next(p for p in h.file().people if p.id == driver)
    assert person.replies_without_fact == 2
    current = asyncio.run(h.history()).current_step
    h.company.coordination.add_step(h.number, "Delayed", holder=current.holder, detail="Again.")
    person = next(p for p in h.file().people if p.id == driver)
    assert person.replies_without_fact == 0


@pytest.mark.parametrize("declined", [False, True])
def test_a_manager_request_before_deciding_lets_questions_start_again(h, declined):
    """Owner, 2026-12-02 (run `b37c0254`): the manager asked WASEL to agree an attempt with the
    driver first, but two "I don't know" replies had ended the questions to the driver, so WASEL
    handed the case to staff. A manager message while the plan waits lifts that block; a
    recorded "no" does not (owner, 2026-12-02, run `eea5ffd6`)."""
    driver = h.pid("driver")
    messages = lambda: h.store.case_messages(tool.MERCHANT, h.case.case_id)  # noqa: E731
    h.model.queue(calls(("send_message", {"to": driver, **ASK}), WAIT))
    h.run()
    h.reply("driver", "Nobody answered.")
    fact = {"text": "Nobody answered.", "message": len(messages()), "quote": "Nobody answered."}
    h.model.queue(calls(("record_fact", fact), WAIT))
    h.run("reply_from_parcel_holder")
    for text, reply in (("Did she say a time?", "I don't know."), ("Any time?", "No idea.")):
        h.model.queue(calls(("send_message", {"to": driver, **ASK, "text": text}), WAIT))
        h.run("reply_from_parcel_holder")
        h.reply("driver", reply)
    report = {
        "what_happened": "Nobody answered.",
        "plan": "Deliver Friday at 18:00.",
        "decision_needed": "Do you approve Friday?",
        "facts": ["F1"],
    }
    h.model.queue(calls(("report_plan", report), WAIT))
    h.run("reply_from_parcel_holder")
    person = lambda: next(p for p in h.file().people if p.id == driver)  # noqa: E731
    assert person().replies_without_fact == 2
    words = "No." if declined else "Please agree the attempt with the driver first."
    h.reply("branch_manager", words)
    if declined:
        decision = {"plan": 1, "message": len(messages()), "quote": words, "decision": "declined"}
        h.model.queue(calls(("record_decision", decision), WAIT))
        h.run("reply_from_branch_manager")
        assert h.file().plans[-1].state == "declined"
    assert person().replies_without_fact == (2 if declined else 0)


@pytest.mark.parametrize(
    ("first", "second_reply", "refused", "final"),
    [
        # Run fa80d29f (2026-12-01): a task saved as changed blocked the manager's later yes.
        ("changed", "later", None, "approved"),
        ("changed", "same", "plan_decided", "changed"),
        ("approved", "later", "plan_decided", "approved"),
    ],
)
def test_a_later_manager_reply_replaces_only_a_changed_decision(
    h, first, second_reply, refused, final
):
    def number(message):
        messages = h.store.case_messages(tool.MERCHANT, h.case.case_id)
        return next(i for i, m in enumerate(messages, 1) if m.message_id == message.message_id)

    def record(message, quote, decision):
        args = {"plan": 1, "message": number(message), "quote": quote, "decision": decision}
        if decision == "changed":
            args["change"] = "Agree the attempt with the driver first."
        h.model.queue(calls(("record_decision", args), WAIT))
        h.run("reply_from_branch_manager")
        return json.loads(h.results()[0]["content"])

    h.model.queue(calls(("send_message", {"to": h.pid("driver"), **ASK}), WAIT))
    h.run()
    fact = h.reply("driver", "Nobody answered.")
    h.model.queue(
        calls(
            ("record_fact", {"text": fact.text, "message": number(fact), "quote": fact.text}), WAIT
        )
    )
    h.run("reply_from_parcel_holder")
    args = {
        "what_happened": "Nobody answered.",
        "plan": "Approve the driver's attempt Friday at 18:00.",
        "decision_needed": "Do you approve Friday at 18:00?",
        "facts": ["F1"],
    }
    h.model.queue(calls(("report_plan", args), WAIT))
    h.run("reply_from_branch_manager")

    words = "Please agree it with the driver first." if first == "changed" else "Yes."
    earlier = h.reply("branch_manager", words)
    assert "refused" not in record(earlier, words, first)
    later = h.reply("branch_manager", "Yes, he can deliver Friday at 18:00.")
    reply = later if second_reply == "later" else earlier
    quote = later.text if second_reply == "later" else words
    result = record(reply, quote, "approved")
    assert result.get("refused") == refused
    assert h.file().plans[-1].state == final
    assert bool(h.trace("decision_replaced")) == (refused is None)


def test_branch_staff_are_reachable_while_a_driver_holds_the_parcel(h):
    """Run fc5f94e1 (2026-12-02): with the driver silent, WASEL could not ask branch staff where
    the parcel was, because staff were offered only for a parcel at a branch."""
    current = asyncio.run(h.history()).current_step
    assert current.holder.kind == "person"
    staff = h.policy.branch_staff_for(current.branch_id)
    assert staff is not None
    assert "branch staff" in {p.role for p in h.file().people}


# Owner, 2026-12-04: action rules R3/R4 with decisions B1, B4 and B5. A delay is blocked when the
# driver and the merchant gave nothing usable since the latest record step; nothing usable is a
# brush-off, "idk", cursing or no step, or silence past a reminder, not only silence.


def _delayed(tmp_path):
    h = Harness(tmp_path / "blocked", trigger="delay")
    current = asyncio.run(h.history()).current_step
    h.company.coordination.add_step(h.number, "Delayed", holder=current.holder, detail="No answer.")
    return h


def _ask_both(h):
    driver, merchant = h.pid("driver"), h.pid("merchant")
    h.model.queue(
        calls(
            ("send_message", {"to": driver, **ASK, "about": "what happened"}),
            (
                "send_message",
                {
                    "to": merchant,
                    "purpose": "ask",
                    "expects": "fact",
                    "text": "Has the customer told you when they can receive it?",
                    "about": "when the customer can receive",
                },
            ),
            WAIT,
        )
    )
    h.run()
    return driver, merchant


def _from(h, role, text):
    from wasel_core.domain.messaging import MessageRecipient

    pid = h.pid(role)
    thread = h.store.find_thread(MessageRecipient(channel="whatsapp", recipient_reference=pid))
    message, _ = h.store.record_inbound(
        thread.thread_id, text, dedupe_key=str(uuid4()), at=h.company.state.now()
    )
    h.store.attach_inbound(tool.MERCHANT, h.case.case_id, message.message_id)


def _save(h, role, text, quote, **flags):
    _from(h, role, text)
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(("record_fact", {"text": text, "message": number, "quote": quote, **flags}), WAIT)
    )
    h.run("reply")
    return number


@pytest.mark.parametrize(
    ("merchant_text", "flags"),
    [
        ("ma khassak", {"no_help": True}),
        ("idk", {"known": False}),
        ("leave me alone, damn it", {"no_help": True}),
    ],
)
def test_a_delay_with_nothing_usable_from_driver_and_merchant_is_blocked(
    tmp_path, merchant_text, flags
):
    h = _delayed(tmp_path)
    driver, merchant = _ask_both(h)
    _save(h, "driver", "nothing in my power for now", "nothing in my power", no_help=True)
    assert h.file().blocked is None  # the merchant may still help
    _save(h, "merchant", merchant_text, merchant_text, **flags)
    blocked = h.file().blocked
    assert blocked and "report one plan now" in blocked
    h.model.queue(
        calls(
            (
                "send_message",
                {"to": driver, **ASK, "text": "Has the customer answered you since?"},
            ),
            WAIT,
            (
                "report_plan",
                {
                    "what_happened": "No answer; nobody has a next step.",
                    "plan": "A branch-arranged attempt once the customer is reached.",
                    "decision_needed": "Approve the attempt.",
                    "facts": ["F1", "F2"],
                },
            ),
            ("wake_me", {"why": "the plan waits", "on_reply_from": h.pid("Branch Manager")}),
        )
    )
    h.run("reply")
    contents = [m["content"] for m in h.results()]
    assert "blocked" in contents[0] and "blocked" in contents[1]
    assert '"plan": 1' in contents[2] and "wake_at" in contents[3]
    assert h.file().blocked is None  # the plan is now with the manager


def test_a_merchant_silent_past_a_reminder_counts_as_nothing_usable(tmp_path):
    h = _delayed(tmp_path)
    _, merchant = _ask_both(h)
    _save(h, "driver", "nothing in my power for now", "nothing in my power", no_help=True)
    assert h.file().blocked is None
    h.model.queue(
        calls(
            (
                "send_message",
                {
                    "to": merchant,
                    "purpose": "remind",
                    "expects": "fact",
                    "text": "Following up: when can the customer receive it?",
                },
            ),
            WAIT,
        )
    )
    h.run("wake_time_reached")
    assert h.file().blocked


def test_a_useful_reply_or_a_new_record_step_lifts_the_block(tmp_path):
    h = _delayed(tmp_path)
    _ask_both(h)
    _save(h, "driver", "nothing in my power for now", "nothing in my power", no_help=True)
    _save(h, "merchant", "ma khassak", "ma khassak", no_help=True)
    assert h.file().blocked
    _save(h, "merchant", "the customer is home after 6, try 70111000", "home after 6")
    assert h.file().blocked is None
    _save(h, "merchant", "ma khassak", "ma khassak", no_help=True)
    assert h.file().blocked
    current = asyncio.run(h.history()).current_step
    h.company.coordination.add_step(h.number, "Delayed", holder=current.holder, detail="Again.")
    assert h.file().blocked is None  # a new failure: ask about it first


def test_a_step_that_waits_on_the_customer_gets_one_check_per_delay(tmp_path):
    h = _delayed(tmp_path)
    driver, _ = _ask_both(h)

    def watch(number):
        return (
            "watch_promise",
            {
                "person": driver,
                "step": "try tomorrow if the customer answers",
                "message": number,
                "quote": "if they answer",
                "by": {"day": "tomorrow", "kind": "any_time"},
                "depends_on_customer": True,
            },
        )

    _from(h, "driver", "I pass by tomorrow, if they answer I can deliver")
    first = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(calls(watch(first), WAIT))
    h.run("reply")
    assert '"check_at"' in h.results()[0]["content"]
    _from(h, "driver", "same, if they answer I will try again")
    second = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(calls(watch(second), WAIT))
    h.run("reply")
    assert "conditional_again" in h.results()[0]["content"]


def test_a_watched_step_that_waits_on_the_customer_is_no_help_once_its_check_passed(tmp_path):
    """Owner, 2026-12-04 (play B replay): the model never marked "if the customer answers i may
    attempt" as no help, so the case waited for silence. Once the one check passed on the same
    delay with nothing new from the driver, code counts that reply as no help."""
    h = _delayed(tmp_path)
    driver, _ = _ask_both(h)
    _save(h, "merchant", "ma khassak", "ma khassak", no_help=True)
    _from(h, "driver", "if the customer answers i may attempt")
    number = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(
            (
                "watch_promise",
                {
                    "person": driver,
                    "step": "attempt if the customer answers",
                    "message": number,
                    "quote": "if the customer answers i may attempt",
                    "by": {"kind": "in", "minutes": 60},
                    "depends_on_customer": True,
                },
            ),
            WAIT,
        )
    )
    h.run("reply")
    assert h.file().blocked is None  # the one check is not due yet
    h.company.state.advance(3 * 3600)
    driver_now = next(p for p in h.file().people if p.id == driver)
    assert driver_now.nothing_usable and h.file().blocked


def test_branch_staff_are_never_instructed(h):
    staff = h.pid("branch staff")
    h.model.queue(
        calls(
            (
                "send_message",
                {
                    "to": staff,
                    "purpose": "instruct",
                    "expects": "none",
                    "text": "Please arrange the attempt tomorrow.",
                    "this_trip": True,
                },
            ),
            WAIT,
        )
    )
    h.run()
    assert "staff_instruction" in h.results()[0]["content"]
