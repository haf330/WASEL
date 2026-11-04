import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination import tools as tools_module
from wasel_core.coordination.agent import CaseCoordinator, ToolLoopAgent
from wasel_core.coordination.routing import ReplyRouter
from wasel_core.domain.coordination import CaseTrigger, CoordinationCase
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.geography.execution import DependencyFailure, GeographicLimits
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import InvalidMemory, SQLiteDatabase
from wasel_runtime.settings import FilePolicy, RuntimeSettings


@pytest.fixture(autouse=True)
def no_cause_minimum(monkeypatch):
    """Scripts here test other rules; the one test of this rule turns it back on."""
    monkeypatch.setattr(tools_module, "MIN_CAUSES_TO_ASK", 0)
    monkeypatch.setattr(tools_module, "CHECK_BEFORE_PROPOSING", False)
    monkeypatch.setattr(tools_module, "ASK_EVERYONE_FIRST", False)


MERCHANT = "fixture-merchant"
MERCHANT_CONTACT = "synthetic:merchant"
MANAGER = "synthetic:fixture-branch-manager"
DRIVER_REFERENCE = "driver-7"
DRIVER = f"synthetic:{DRIVER_REFERENCE}"
HOLDER = ParcelHolder(kind="person", reference=DRIVER_REFERENCE, display_name="Invented Driver")
LINE = ParcelHolder(kind="virtual", reference="transfer-line-3")
ACTOR = "fixture-coordination-sender"


def person(reference):
    return MessageRecipient(channel="whatsapp", recipient_reference=reference)


def act(tool, **fields):
    if tool == "tell_decision":
        fields.setdefault("asks_to_act", False)
    if tool == "message_person":
        fields.setdefault("what_answer_changes", "It separates the possible causes.")
    if tool in ("message_person", "propose_to_manager"):
        fields.setdefault("established", ["Scripted fact."])
        fields.setdefault("cause_tests", ["Cause 1: scripted."])
        fields.setdefault("does_not_fit", [])
    return {"thought": "scripted", "tool": tool, **fields}


class Script:
    """Scripted model: returns the listed actions, and records what it was shown."""

    def __init__(self, *actions):
        self.actions = []
        self.seen = []
        self.add(*actions)

    def add(self, *actions):
        for action in actions:
            if isinstance(action, dict) and action.get("tool") == "propose_to_manager":
                self.actions.append(act("update_theory", cause_description="A possible cause."))
            self.actions.append(action)

    async def complete(self, messages, context):
        self.seen.append(messages)
        if not self.actions:
            raise AssertionError("model called with no scripted action left")
        action = self.actions.pop(0)
        if isinstance(action, Exception):
            raise action
        return action if isinstance(action, str) else json.dumps(action, ensure_ascii=False)

    def observation(self):
        return json.loads(self.seen[-1][1]["content"])

    def results(self, index=-1):
        return [json.loads(m["content"]) for m in self.seen[index] if m["role"] == "user"][1:]


class Harness:
    def __init__(self, company, database, policy):
        self.company, self.database, self.policy = company, database, policy
        self.now = datetime(2026, 11, 2, 12, tzinfo=UTC)
        self.messaging = RecordingMessagingAdapter()
        self.model = Script()
        self.router_model = Script()
        self.reopen()

    def clock(self):
        return self.now

    def reopen(self, *, limits=None, max_steps=10, diagnostics=None):
        """Everything the agent holds is rebuilt, as after a restart."""
        self.store = SQLiteCoordinationStore(
            SQLiteDatabase(self.database.path, dataset="synthetic")
        )
        self.coordinator = CaseCoordinator(
            self.store,
            self.messaging,
            self.company,
            self.policy,
            lambda messenger: ToolLoopAgent(
                self.store,
                messenger,
                self.company,
                self.policy,
                self.model,
                limits=limits or GeographicLimits(model_attempts=24),
                diagnostics=diagnostics,
                clock=self.clock,
                max_steps=max_steps,
            ),
            actor_reference=ACTOR,
            router=ReplyRouter(self.router_model),
            clock=self.clock,
        )

    def order(self, *, holder=HOLDER, branch="fixture-branch", merchant=MERCHANT):
        """Invented timeline in the shape of pattern C, ending in a cancel request."""
        number = self.company.state.add_portal_order(merchant)
        steps = self.company.coordination
        steps.add_step(number, "In Warehouse", holder=LINE, branch_id=branch)
        steps.add_step(
            number, "Delayed", holder=holder, reason="will be delivered next time", branch_id=branch
        )
        steps.add_step(
            number, "Request Cancel", holder=holder, reason="Wrong Number", branch_id=branch
        )
        steps.set_delivery_branch(number, branch)
        return number

    def reject(self, number, reply="keep it, the customer is home", contact=MERCHANT_CONTACT):
        self.company.coordination.reject_cancellation(number, reply, contact)

    def open(self, *actions, merchant=MERCHANT):
        self.model.add(*actions)
        [case] = asyncio.run(self.coordinator.poll_rejections(merchant))
        return case

    def reply(self, reference, text, *actions, key=None):
        self.model.add(*actions)
        key = key or f"in:{len(self.store.thread_messages(self._thread(reference)))}:{text}"
        return asyncio.run(self.coordinator.receive(person(reference), text, dedupe_key=key))

    def _thread(self, reference):
        return self.store.find_thread(person(reference)).thread_id

    def due(self, *actions, hours=0, minutes=0):
        self.model.add(*actions)
        self.now += timedelta(hours=hours, minutes=minutes)
        return asyncio.run(self.coordinator.run_due())

    def sent(self, reference=None):
        return [
            m.text
            for m in self.messaging.messages
            if reference is None or m.recipient.recipient_reference == reference
        ]

    def load(self, case):
        return self.store.load_case(case.merchant_id, case.case_id)


@pytest.fixture
def run(company, database, simulator_settings):
    return Harness(company, database, FilePolicy(simulator_settings).get_policy())


def ask_driver(number):
    return act(
        "message_person",
        role="parcel_holder",
        text=f"Order {number}: did you reach the customer?",
        arabic_text=f"الطلب {number}: هل وصلت إلى الزبون؟",
    )


def ask_merchant(number):
    return act("message_person", role="merchant", text=f"Order {number}: what is the right phone?")


def propose(**fields):
    return act(
        "propose_to_manager",
        **{
            "what_happened": "The merchant says the customer is home.",
            "proposed_solution": "Re-deliver the order.",
            "claim_numbers": [1],
            "conflicts": ["The company reason says wrong number; the merchant disagrees."],
            "unknowns": [],
            **fields,
        },
    )


WAIT = act("wait", reason="waiting")


# Opening


def test_rejection_opens_one_case_with_the_reply_as_a_claim(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_driver(number), WAIT)
    assert case.trigger == "rejected_cancellation" and case.is_open
    [claim] = run.store.case_claims(MERCHANT, case.case_id)
    assert claim.statement.text == "keep it, the customer is home"
    assert claim.statement.actor_reference == MERCHANT_CONTACT and claim.source_message_id is None
    seen = run.model.observation()
    assert seen["wake"]["reason"] == "case_opened"
    assert seen["case"]["current_order"]["steps"][-1]["status"] == "Request Cancel"
    # A repeated event opens nothing and calls no model.
    assert asyncio.run(run.coordinator.poll_rejections(MERCHANT)) == ()


def test_model_addresses_roles_only_and_code_finds_the_driver(run):
    number = run.order()
    run.reject(number)
    run.open(ask_driver(number), WAIT)
    [text] = run.sent(DRIVER)
    assert number in text and "هل وصلت" in text and "did you reach" in text
    assert text.startswith("SIMULATED")


def test_unknown_language_needs_both_versions(run):
    number = run.order()
    run.reject(number)
    english_only = act(
        "message_person", role="parcel_holder", text=f"Order {number}: did you reach the customer?"
    )
    run.open(
        english_only,
        WAIT,
        act("wait", reason="x"),
        propose(),
    )
    assert run.sent(DRIVER) == []
    assert "language is unknown" in run.model.results()[0]["error"]


@pytest.mark.parametrize(
    "bad",
    [
        {"thought": "x", "tool": "message_person", "recipient": "+96170000000", "text": "hi"},
        {"thought": "x", "tool": "message_person", "role": "customer", "text": "hi"},
        {"thought": "x", "tool": "update_company_record"},
    ],
)
def test_model_cannot_widen_who_it_contacts_or_what_it_does(run, bad):
    number = run.order()
    run.reject(number)
    case = run.open(bad, bad, bad)
    assert run.sent() == []
    # Repeated invalid output is a failed wake kept for retry, never a send.
    assert any(e.kind == "wake_failed" for e in run.store.case_trace(MERCHANT, case.case_id))


# Sharing


def test_message_cannot_name_another_order(run):
    other = run.order()
    run.reject(other)
    run.open(propose())
    number = run.order()
    run.reject(number)
    wrong = act("message_person", role="merchant", text=f"Order {number} and {other}?")
    run.open(wrong, propose())
    assert all(other not in text for text in run.sent(MERCHANT_CONTACT))
    assert run.model.results()[0]["error"].startswith("The text names another order")


def test_manager_text_is_not_copied_to_the_merchant(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    words = "approve, but this merchant always complains so be careful"
    tell = act("tell_decision", role="merchant", text=f"Order {number}: {words}")
    run.reply(
        MANAGER,
        words,
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        tell,
        act(
            "tell_decision",
            role="merchant",
            text=f"Order {number}: the manager decided to re-deliver.",
        ),
        WAIT,
        WAIT,
    )
    assert any("copies the manager" in str(r) for r in run.model.results())
    assert [t for t in run.sent(MERCHANT_CONTACT) if "complains" in t] == []
    assert len(run.sent(MERCHANT_CONTACT)) == 1 and run.load(case).is_open


# Claims


def test_claim_quotes_must_be_exact_and_attributed_by_code(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_merchant(number), WAIT)
    run.reply(
        MERCHANT_CONTACT,
        "the right phone is 03 000000",
        act("save_claim", message_number=2, quote="the phone is 03 000000"),
        act("save_claim", message_number=1, quote="right phone"),
        act("save_claim", message_number=2, quote="the right phone is 03 000000"),
        act("save_claim", message_number=2, quote="the right phone is 03 000000"),
        propose(claim_numbers=[1, 2]),
    )
    results = run.model.results()
    assert "exact" in results[0]["error"] and "sent by WASEL" in results[1]["error"]
    assert results[2]["claim_number"] == results[3]["claim_number"] == 2
    claims = run.store.case_claims(MERCHANT, case.case_id)
    assert len(claims) == 2 and claims[1].statement.actor_reference == MERCHANT_CONTACT
    assert claims[1].role == "merchant" and claims[1].source_message_id is not None


# Proposal and manager decision


def test_proposal_has_fixed_sections_quotes_and_goes_to_the_branch_manager(run):
    number = run.order()
    run.reject(number, "لا تلغي، الزبون موجود")
    case = run.open(propose())
    [text] = run.sent(MANAGER)
    for section in (
        f"WASEL proposal for order {number}",
        "WASEL's conclusion (not a verified fact):",
        "Could not determine the cause.",
        "Still open:",
        "A possible cause.",
        "What was checked:",
        "Company record, every step:",
        "3. Request Cancel, holder Invented Driver, reason: Wrong Number",
        "What happened:",
        "Who said what (statements, not verified):",
        "لا تلغي، الزبون موجود",
        "Conflicts:",
        "The company reason says wrong number",
        "Unknown:",
        "Proposed solution:",
        "You apply any change",
    ):
        assert section in text
    [proposal] = run.store.case_proposals(MERCHANT, case.case_id)
    assert proposal.state == "pending" and proposal.text == text


def test_proposal_must_cite_a_claim_and_only_one_waits(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose(claim_numbers=[]), propose(claim_numbers=[9]), propose())
    errors = [r["error"] for r in run.model.results() if "error" in r]
    assert len(errors) == 2 and all("claim_numbers" in error for error in errors)
    assert len(run.sent(MANAGER)) == 1
    run.reply(MERCHANT_CONTACT, "any news?", propose(), WAIT)
    assert "already waiting" in run.model.results()[1]["error"]
    assert len(run.store.case_proposals(MERCHANT, case.case_id)) == 1


def test_no_branch_manager_flags_the_case_and_sends_nothing(run):
    number = run.order(branch="unstaffed-branch")
    run.reject(number)
    case = run.open(propose())
    assert run.sent() == []
    assert run.load(case).flag_reason == "no_branch_manager"


def test_approval_lets_the_agent_tell_and_the_case_stays_open_until_the_timeline(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    tell_merchant = act(
        "tell_decision", role="merchant", text=f"Order {number}: the manager decided to re-deliver."
    )
    tell_driver = act(
        "tell_decision",
        role="parcel_holder",
        text=f"Order {number}: re-deliver.",
        arabic_text=f"الطلب {number}: أعد التسليم.",
    )
    run.reply(
        MANAGER,
        "approve",
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        tell_merchant,
        tell_driver,
        tell_merchant,
        WAIT,
        WAIT,
    )
    assert "already told" in run.model.results()[3]["error"]
    assert len(run.sent(MERCHANT_CONTACT)) == 1 and len(run.sent(DRIVER)) == 1
    [proposal] = run.store.case_proposals(MERCHANT, case.case_id)
    assert (proposal.state, proposal.decided_by, proposal.decision_words) == (
        "approved",
        MANAGER,
        "approve",
    )
    assert run.load(case).is_open
    # No timeline change: the daily look makes no model call, and looks again later.
    assert run.due(hours=24) == 1
    assert run.load(case).is_open
    run.company.coordination.add_step(
        number, "Picked Up", holder=HOLDER, branch_id="fixture-branch"
    )
    run.due(
        act("close_case", basis="company_step", step_sequence=4, reason="Staff applied it"),
        hours=24,
    )
    closed = run.load(case)
    assert (
        not closed.is_open
        and closed.closed_by == "wasel:agent"
        and "step 4" in closed.closure_reason
    )


def test_agent_cannot_sleep_until_the_merchant_is_told(run):
    number = run.order()
    run.reject(number)
    run.open(propose())
    run.reply(
        MANAGER,
        "approve",
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        WAIT,
        act("tell_decision", role="merchant", text=f"Order {number}: the manager decided."),
        WAIT,
        WAIT,
    )
    assert "has not been told" in run.model.results()[1]["error"]
    assert len(run.sent(MERCHANT_CONTACT)) == 1


def test_identical_words_are_not_sent_to_a_person_twice(run):
    number = run.order()
    run.reject(number)
    run.open(ask_merchant(number), WAIT)
    run.reply(MERCHANT_CONTACT, "do it now", ask_merchant(number), propose())
    assert "exact words" in run.model.results()[0]["error"]
    assert len(run.sent(MERCHANT_CONTACT)) == 1


def test_agent_is_asked_who_acts_when_only_the_merchant_was_told(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    run.reply(
        MANAGER,
        "approve, re-deliver",
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        act("tell_decision", role="merchant", text=f"Order {number}: the manager decided."),
        WAIT,
        act(
            "tell_decision",
            role="parcel_holder",
            asks_to_act=True,
            text=f"Order {number}: the manager decided to re-deliver.",
            arabic_text=f"الطلب {number}: قرر المدير إعادة التسليم.",
        ),
        WAIT,
    )
    assert "Nobody has been asked to act" in run.model.results()[2]["error"]
    assert run.store.case_commitments(MERCHANT, case.case_id)[0].state == "awaiting"


def test_change_keeps_the_managers_words(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    run.reply(
        MANAGER,
        "change: return it to the merchant tomorrow",
        act(
            "record_decision",
            decision="change",
            message_number=2,
            quote="return it to the merchant tomorrow",
        ),
        act(
            "tell_decision",
            role="merchant",
            text=f"Order {number}: the manager decided to return it.",
        ),
        WAIT,
        WAIT,
    )
    [proposal] = run.store.case_proposals(MERCHANT, case.case_id)
    assert proposal.state == "changed"
    assert proposal.decision_words == "return it to the merchant tomorrow"


def test_decline_tells_nobody_and_needs_new_evidence_to_propose_again(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    run.reply(
        MANAGER,
        "decline",
        act("record_decision", decision="decline", message_number=2, quote="decline"),
        act("tell_decision", role="merchant", text=f"Order {number}: declined."),
        propose(),
        WAIT,
    )
    results = run.model.results()
    assert (
        "Nothing was approved" in results[1]["error"] and "no new evidence" in results[3]["error"]
    )
    assert run.sent(MERCHANT_CONTACT) == [] and run.load(case).is_open
    run.now += timedelta(minutes=5)
    run.reply(MERCHANT_CONTACT, "the customer called me, he is home now", propose())
    assert len(run.store.case_proposals(MERCHANT, case.case_id)) == 2


def test_only_the_managers_exact_words_decide(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_merchant(number), WAIT)
    run.reply(MERCHANT_CONTACT, "approve it please", propose())
    run.reply(
        MERCHANT_CONTACT,
        "approve",
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        WAIT,
    )
    assert "Only the Branch Manager" in str(run.model.results()[0])
    run.reply(
        MANAGER,
        "let me check first",
        act("record_decision", decision="approve", message_number=5, quote="approve"),
        WAIT,
        WAIT,
    )
    assert "exact deciding words" in run.model.results()[0]["error"]
    assert "use record_decision now" in run.model.results()[1]["error"]
    assert run.store.case_proposals(MERCHANT, case.case_id)[0].state == "pending"


def test_model_cannot_skip_recording_a_managers_reply_without_being_asked(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    run.reply(
        MANAGER,
        "decline",
        WAIT,
        act("record_decision", decision="decline", message_number=2, quote="decline"),
        WAIT,
    )
    assert "use record_decision now" in run.model.results()[0]["error"]
    assert run.store.case_proposals(MERCHANT, case.case_id)[0].state == "declined"


def test_manager_can_close_with_their_words(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    run.reply(
        MANAGER,
        "close this, handled by phone",
        act(
            "close_case",
            basis="manager",
            message_number=2,
            quote="close this",
            reason="The manager closed it",
        ),
    )
    closed = run.load(case)
    assert closed.closed_by == MANAGER and "close this" in closed.closure_reason


def test_case_cannot_close_on_an_old_step_or_a_merchants_word(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_merchant(number), WAIT)
    run.reply(
        MERCHANT_CONTACT,
        "close it",
        act("close_case", basis="company_step", step_sequence=3, reason="x"),
        act("close_case", basis="manager", message_number=2, quote="close it", reason="x"),
        act("close_case", reason="x"),
        propose(),
    )
    assert all("error" in result for result in run.model.results()[:3])
    assert run.load(case).is_open


# Silence


def test_reminder_is_fixed_and_silence_leads_to_a_proposal_listing_the_unknown(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_driver(number), WAIT)
    calls = len(run.model.seen)
    assert run.due(hours=1) == 0
    assert run.due(hours=1) == 1
    [_, reminder] = run.sent(DRIVER)
    assert reminder.startswith(f"Reminder about order {number}") and "did you reach" in reminder
    assert len(run.model.seen) == calls  # No model call for a reminder.
    run.due(propose(), hours=22)
    assert run.model.observation()["wake"]["reason"] == "no_answer"
    assert run.model.observation()["not_yet_answered_by"] == [
        {"role": "parcel_holder", "who": DRIVER}
    ]
    [text] = run.sent(MANAGER)
    assert "No answer from the person who held the parcel (Invented Driver)." in text
    assert len(run.sent(DRIVER)) == 2  # One question and one reminder, no more.
    assert run.load(case).is_open


def test_reply_cancels_that_persons_silence_deadlines(run):
    number = run.order()
    run.reject(number)
    run.open(ask_driver(number), WAIT)
    run.reply(DRIVER, "nobody answered the door", propose())
    calls = len(run.model.seen)
    run.due(hours=30)  # Only the manager's own wait remains.
    assert len(run.sent(DRIVER)) == 1 and len(run.model.seen) == calls


def test_silent_manager_gets_one_reminder_then_a_flag_and_nothing_is_decided(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    run.due(hours=2)
    assert len(run.sent(MANAGER)) == 2 and run.sent(MANAGER)[1].startswith("Reminder")
    calls = len(run.model.seen)
    run.due(hours=22)
    flagged = run.load(case)
    assert flagged.is_open and flagged.flag_reason == "manager_silent"
    assert len(run.model.seen) == calls and len(run.sent(MANAGER)) == 2
    assert run.store.case_proposals(MERCHANT, case.case_id)[0].state == "pending"
    assert run.sent(MERCHANT_CONTACT) == []
    run.due(hours=200)
    assert len(run.sent(MANAGER)) == 2
    # The manager coming back clears the flag and can still decide.
    run.reply(
        MANAGER,
        "approve",
        act("record_decision", decision="approve", message_number=3, quote="approve"),
        act("tell_decision", role="merchant", text=f"Order {number}: the manager decided."),
        WAIT,
        WAIT,
    )
    assert run.load(case).flagged_at is None


def test_one_question_at_a_time_per_person(run):
    number = run.order()
    run.reject(number)
    run.open(ask_merchant(number), ask_merchant(number), ask_driver(number), WAIT)
    assert "One message per person" in run.model.results()[1]["error"]
    assert len(run.sent(MERCHANT_CONTACT)) == 1 and len(run.sent(DRIVER)) == 1
    run.reply(DRIVER, "no answer at the door", ask_merchant(number), WAIT)
    assert "Still waiting" in run.model.results()[0]["error"]
    assert len(run.sent(MERCHANT_CONTACT)) == 1


# Wake and re-read (staff changes win)


def test_staff_change_found_at_a_deadline_replaces_the_reminder(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_driver(number), WAIT)
    run.company.coordination.add_step(
        number, "Picked Up", holder=HOLDER, branch_id="fixture-branch"
    )
    run.due(
        act("close_case", basis="company_step", step_sequence=4, reason="Back out for delivery"),
        hours=2,
    )
    seen = run.model.observation()
    assert seen["wake"]["reason"] == "order_changed"
    assert [s["status"] for s in seen["case"]["current_order"]["new_steps_since_last_wake"]] == [
        "Picked Up"
    ]
    assert len(run.sent(DRIVER)) == 1  # The old question was not repeated.
    closed = run.load(case)
    assert not closed.is_open and "Back out" in closed.closure_reason
    # Closing messages nobody and cancels the waits.
    assert run.sent(MERCHANT_CONTACT) == [] and run.sent(MANAGER) == []
    assert run.due(hours=48) == 0


def test_staff_change_found_on_a_reply_is_shown_as_new(run):
    number = run.order()
    run.reject(number)
    run.open(ask_merchant(number), WAIT)
    run.company.coordination.add_step(
        number, "Delivered", holder=HOLDER, branch_id="fixture-branch"
    )
    run.reply(MERCHANT_CONTACT, "the phone is fine", propose())
    new = run.model.observation()["case"]["current_order"]["new_steps_since_last_wake"]
    assert [step["status"] for step in new] == ["Delivered"]


def test_staff_change_during_a_wake_stops_the_old_plan(run):
    number = run.order()
    run.reject(number)

    class ChangesOrder(Script):
        async def complete(self, messages, context):
            if len(self.seen) == 0:
                run.company.coordination.add_step(
                    number, "Picked Up", holder=HOLDER, branch_id="fixture-branch"
                )
            return await super().complete(messages, context)

    run.model = ChangesOrder(propose(), propose(what_happened="Staff moved it."))
    run.reopen()
    [case] = asyncio.run(run.coordinator.poll_rejections(MERCHANT))
    assert "order changed just now" in run.model.results()[1]["error"]
    [text] = run.sent(MANAGER)
    assert "4. Picked Up" in text
    assert run.load(case).last_seen_step == 4


def test_virtual_holder_has_no_driver_to_contact(run):
    number = run.company.state.add_portal_order(MERCHANT)
    steps = run.company.coordination
    steps.add_step(number, "Request Cancel", holder=LINE, branch_id="fixture-branch")
    steps.set_delivery_branch(number, "fixture-branch")
    run.reject(number)
    run.open(ask_driver(number), propose())
    assert "No contact for parcel_holder" in run.model.results()[0]["error"]
    people = run.model.observation()["people"]
    assert (
        people["people_who_held_the_parcel"] == [] and people["current_holder"]["kind"] == "virtual"
    )
    assert len(run.sent(MANAGER)) == 1


# Restart


def test_saved_context_survives_a_restart_and_nothing_is_sent_twice(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_merchant(number), WAIT)
    run.reopen()
    run.reply(MERCHANT_CONTACT, "the phone is 03 000000", propose(), key="provider-1")
    seen = run.model.observation()
    assert [m["text"].splitlines()[-1] for m in seen["messages"]] == [
        f"Order {number}: what is the right phone?",
        "the phone is 03 000000",
    ]
    assert seen["claims"][0]["words"] == "keep it, the customer is home"
    run.reopen()
    repeat = run.coordinator.receive(
        person(MERCHANT_CONTACT), "the phone is 03 000000", dedupe_key="provider-1"
    )
    assert asyncio.run(repeat).status == "duplicate"
    assert len(run.sent(MERCHANT_CONTACT)) == 1 and len(run.sent(MANAGER)) == 1
    assert run.load(case).is_open


def test_crash_mid_wake_resumes_without_repeating_a_message(run):
    number = run.order()
    run.reject(number)

    class Stopped(BaseException):
        pass

    def crash():
        class Crash(Script):
            async def complete(self, messages, context):
                if self.actions and self.actions[0] == "CRASH":
                    raise Stopped
                return await super().complete(messages, context)

        return Crash(ask_merchant(number), "CRASH")

    run.model = crash()
    run.reopen()
    with pytest.raises(Stopped):
        asyncio.run(run.coordinator.poll_rejections(MERCHANT))
    assert len(run.sent(MERCHANT_CONTACT)) == 1
    run.model = Script()
    run.reopen()
    # The wake is still saved, so a due check resumes it; the person is not asked again.
    assert run.due(ask_merchant(number), WAIT) >= 1
    assert "Still waiting" in run.model.results()[0]["error"]
    assert len(run.sent(MERCHANT_CONTACT)) == 1


def test_proposal_saved_before_a_crash_is_sent_once_on_resume(run):
    number = run.order()
    run.reject(number)

    class Stopped(BaseException):
        pass

    class FailsOnce(RecordingMessagingAdapter):
        armed = True

        async def send_text(self, request):
            if self.armed and "WASEL proposal" in request.text:
                self.armed = False
                raise Stopped
            return await super().send_text(request)

    run.messaging = FailsOnce()
    run.model = Script(propose())
    run.reopen()
    with pytest.raises(Stopped):
        asyncio.run(run.coordinator.poll_rejections(MERCHANT))
    # The claim was saved before the send, so it is never repeated: nothing, not two.
    run.reopen()
    run.due(WAIT)
    assert run.sent(MANAGER) == []
    assert len(run.store.unresolved_outbound()) == 1


# Failures


def test_provider_outage_keeps_the_work_retries_and_then_flags(run):
    number = run.order()
    run.reject(number)
    outage = DependencyFailure("temporarily_unavailable", temporary=True)
    case = run.open(outage)
    assert run.sent() == [] and run.load(case).is_open and run.load(case).flagged_at is None
    assert [c.statement.text for c in run.store.case_claims(MERCHANT, case.case_id)] != []
    assert run.due(minutes=14) == 0
    run.due(outage, minutes=1)
    run.due(outage, minutes=15)
    assert run.load(case).flag_reason == "wake_failed"
    assert run.due(hours=5) == 0  # Stops retrying until something new happens.
    assert run.sent() == []


def test_retry_after_outage_works_and_still_sees_new_steps_as_new(run):
    number = run.order()
    run.reject(number)
    case = run.open(DependencyFailure("temporarily_unavailable", temporary=True))
    run.company.coordination.add_step(
        number, "Picked Up", holder=HOLDER, branch_id="fixture-branch"
    )
    run.due(propose(), minutes=15)
    assert len(run.sent(MANAGER)) == 1 and run.load(case).last_seen_step == 4


def test_reply_during_a_pending_retry_runs_now(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_merchant(number), DependencyFailure("x", temporary=True))
    assert run.reply(MERCHANT_CONTACT, "ok", propose()).status == "attached"
    assert len(run.sent(MANAGER)) == 1
    calls = len(run.model.seen)
    run.due(minutes=20)  # The retry was overtaken by that wake.
    assert len(run.model.seen) == calls and run.load(case).is_open


def test_company_read_failure_blocks_reminder_and_wake(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_merchant(number), WAIT)

    class Down:
        def __init__(self, company):
            self.company = company

        def __getattr__(self, name):
            return getattr(self.company, name)

        async def read_order_history(self, request):
            return await self.company.for_scenario("unavailable").read_order_history(request)

    healthy, run.company = run.company, Down(run.company)
    run.reopen()
    calls = len(run.model.seen)
    assert run.due(hours=2) == 0
    assert len(run.sent(MERCHANT_CONTACT)) == 1 and len(run.model.seen) == calls
    assert run.reply(MERCHANT_CONTACT, "hello").status == "attached"
    assert len(run.model.seen) == calls  # Saved, not acted on.
    run.company = healthy
    run.reopen()
    # Back up: the saved wake and the due reminder are both handled.
    assert run.due(propose(), minutes=15) >= 1
    assert run.load(case).is_open and len(run.sent(MANAGER)) == 1


def test_step_limit_flags_the_case(run):
    number = run.order()
    run.reject(number)
    run.reopen(max_steps=2)
    case = run.open(act("read_case"), act("read_order"))
    assert run.load(case).flag_reason == "agent_stalled"


def test_wait_with_nothing_to_wake_it_is_refused(run):
    number = run.order()
    run.reject(number)
    run.open(WAIT, propose())
    assert "Nothing would wake" in run.model.results()[0]["error"]


# Threads


def test_unknown_person_and_late_replies_wake_nothing(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    calls = len(run.model.seen)
    unknown = asyncio.run(
        run.coordinator.receive(person("synthetic:stranger"), "hi", dedupe_key="a")
    )
    assert unknown.status == "unknown_person"
    assert run.store.find_thread(person("synthetic:stranger")) is None
    run.store.close_case(MERCHANT, case.case_id, closed_by="m", reason="r", at=run.now)
    late = run.reply(MERCHANT_CONTACT, "still there?")
    assert late.status == "no_open_case" and len(run.model.seen) == calls
    assert run.store.thread_messages(run._thread(MERCHANT_CONTACT))[-1].text == "still there?"


def test_two_open_cases_ask_which_order_unless_one_is_named(run):
    first, second = run.order(), run.order()
    run.reject(first)
    run.reject(second)
    run.model.add(ask_merchant(first), WAIT, ask_merchant(second), WAIT)
    one, two = asyncio.run(run.coordinator.poll_rejections(MERCHANT))
    calls = len(run.model.seen)
    run.router_model.add({"unclear": True, "spans": []})
    assert run.reply(MERCHANT_CONTACT, "it is fine").status == "which_order"
    assert len(run.model.seen) == calls
    last = run.sent(MERCHANT_CONTACT)[-1]
    assert first in last and second in last
    run.router_model.add(
        {
            "unclear": False,
            "spans": [
                {
                    "case_id": str(two.case_id),
                    "order_number": second,
                    "exact_words": "it is fine",
                    "source": "held",
                }
            ],
        }
    )
    result = run.reply(MERCHANT_CONTACT, f"{second} is fine", propose())
    assert result.status == "attached" and result.case_ids == (two.case_id,)
    assert all(
        getattr(m, "text", "") != f"{second} is fine"
        for m in run.store.case_messages(MERCHANT, one.case_id)
    )
    assert "it is fine" in [
        m.text for m in run.store.case_messages(MERCHANT, two.case_id) if hasattr(m, "text")
    ]
    assert run.store.pending_hold(run._thread(MERCHANT_CONTACT)) is None


def test_one_open_case_does_not_claim_an_explicitly_different_order(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_merchant(number), WAIT)
    calls = len(run.model.seen)
    other = "SIM-T-999999"
    result = run.reply(MERCHANT_CONTACT, f"Order {other} is ready")
    assert result.status == "which_order" and not result.case_ids
    assert len(run.model.seen) == calls
    held = run.store.pending_hold(run._thread(MERCHANT_CONTACT))
    assert held is not None and held[0].text == f"Order {other} is ready"
    assert all(
        getattr(message, "text", "") != held[0].text
        for message in run.store.case_messages(MERCHANT, case.case_id)
    )


def test_one_open_case_holds_bare_known_other_order_number(run):
    number = run.order()
    run.reject(number)
    case = run.open(ask_merchant(number), WAIT)
    other = "987654"
    run.store.open_case(
        CoordinationCase(
            merchant_id="another-merchant",
            company_order_number=other,
            trigger=CaseTrigger.REJECTED_CANCELLATION,
            trigger_reference="synthetic:other-order",
            opened_at=run.now,
        )
    )
    result = run.reply(MERCHANT_CONTACT, f"{other} is ready")
    assert result.status == "which_order"
    assert run.store.pending_hold(run._thread(MERCHANT_CONTACT))[0].text == f"{other} is ready"
    assert all(
        getattr(message, "text", "") != f"{other} is ready"
        for message in run.store.case_messages(MERCHANT, case.case_id)
    )


def test_two_order_reply_wakes_each_case_with_only_its_own_words(run):
    first, second = run.order(), run.order()
    run.reject(first)
    run.reject(second)
    run.model.add(ask_merchant(first), WAIT, ask_merchant(second), WAIT)
    one, two = asyncio.run(run.coordinator.poll_rejections(MERCHANT))
    first_words = f"{first} is ready"
    second_words = f"{second} must wait"
    run.router_model.add(
        {
            "unclear": False,
            "spans": [
                {
                    "case_id": str(one.case_id),
                    "order_number": first,
                    "exact_words": first_words,
                    "source": "current",
                },
                {
                    "case_id": str(two.case_id),
                    "order_number": second,
                    "exact_words": second_words,
                    "source": "current",
                },
            ],
        }
    )
    result = run.reply(MERCHANT_CONTACT, f"{first_words}; {second_words}", propose(), propose())
    assert result.status == "attached" and result.case_ids == (one.case_id, two.case_id)
    first_view = [
        m.text for m in run.store.case_messages(MERCHANT, one.case_id) if hasattr(m, "text")
    ]
    second_view = [
        m.text for m in run.store.case_messages(MERCHANT, two.case_id) if hasattr(m, "text")
    ]
    assert first_words in first_view and second_words not in first_view
    assert second_words in second_view and first_words not in second_view


# Trace and cost


def test_trace_keeps_tool_calls_results_and_reported_cost(run):
    reports = []
    number = run.order()
    run.reject(number)

    class Priced(Script):
        async def complete(self, messages, context):
            context.record("model", reported_cost_usd="0.001")
            return await super().complete(messages, context)

    run.model = Priced()
    run.reopen(diagnostics=reports.append)
    case = run.open(ask_merchant(number), WAIT)
    trace = run.store.case_trace(MERCHANT, case.case_id)
    kinds = [event.kind for event in trace]
    assert kinds[0] == "wake_started" and kinds[-1] == "wake_finished" and "message" in kinds
    calls = [event for event in trace if event.kind == "tool_call"]
    assert calls[0].data["action"]["tool"] == "message_person"
    assert calls[0].data["result"] == {"sent": True}
    assert calls[0].data["model"][0]["reported_cost_usd"] == "0.001"
    assert trace[-1].data["reported_cost_usd"] == "0.002"
    assert reports[0]["operation"] == "coordination_wake" and reports[0]["status"] == "waiting"


# Records


def test_v7_database_upgrades_and_trace_is_append_only(tmp_path, run):
    path = tmp_path / "v7.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=7)
    with pytest.raises(InvalidMemory, match="explicit upgrade"):
        SQLiteDatabase(path, dataset="synthetic")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    assert SQLiteCoordinationStore(SQLiteDatabase(path, dataset="synthetic")) is not None
    number = run.order()
    run.reject(number)
    run.open(propose())
    import sqlite3

    with run.database.transaction() as con:
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            con.execute("UPDATE coordination_trace SET payload='{}'")


def test_settings_refuse_duplicate_managers_and_bad_timings(simulator_settings):
    from pydantic import ValidationError

    manager = simulator_settings.branch_managers[0].model_dump()
    with pytest.raises(ValidationError, match="duplicate branch managers"):
        RuntimeSettings.model_validate(
            simulator_settings.model_dump() | {"branch_managers": [manager, manager]}
        )
    with pytest.raises(ValidationError):
        RuntimeSettings.model_validate(
            simulator_settings.model_dump() | {"coordination_timings": {"reminder_hours": 0}}
        )


def test_limits_are_settings_driven(run):
    number = run.order()
    run.reject(number)
    run.reopen(limits=GeographicLimits(model_attempts=1))
    case = run.open(act("read_case"))
    assert run.load(case).flag_reason == "agent_stalled"


def test_live_coordinator_uses_its_own_ledger_and_records_cost(run, tmp_path, monkeypatch):
    import httpx

    from wasel_runtime.coordination_agent import live_coordinator
    from wasel_runtime.geography.usage import UsageLedger

    source = open("examples/coordination-luna.toml", encoding="utf-8").read()
    source = source.replace("../data/coordination-usage.sqlite3", "coordination-usage.sqlite3")
    source = source.replace("../logs/coordination-diagnostics.jsonl", "coordination.jsonl")
    settings = tmp_path / "coordination.toml"
    settings.write_text(source, encoding="utf-8")
    number = run.order()
    run.reject(number)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        live_coordinator(
            run.store, run.messaging, run.company, run.policy, settings, actor_reference=ACTOR
        )
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    UsageLedger.initialize(tmp_path / "coordination-usage.sqlite3", None)
    bodies = []
    actions = [ask_merchant(number), WAIT]

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-6-luna",
                "provider": "Azure",
                "choices": [{"message": {"content": json.dumps(actions.pop(0))}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0002},
            },
        )

    coordinator = live_coordinator(
        run.store,
        run.messaging,
        run.company,
        run.policy,
        settings,
        actor_reference=ACTOR,
        clock=run.clock,
        transport=httpx.MockTransport(handler),
    )
    [case] = asyncio.run(coordinator.poll_rejections(MERCHANT))
    assert len(run.sent(MERCHANT_CONTACT)) == 1
    assert bodies[0]["response_format"]["json_schema"]["name"] == "coordination_action"
    assert UsageLedger(tmp_path / "coordination-usage.sqlite3", None).reserved_usd > 0
    finished = run.store.case_trace(MERCHANT, case.case_id)[-1]
    assert finished.data["reported_cost_usd"] == "0.0004"
    report = json.loads((tmp_path / "coordination.jsonl").read_text().splitlines()[0])
    assert report["requested_model"] == "openai/gpt-6-luna" and report["status"] == "waiting"


# Holders anywhere in the flow (M30, M31)


CLERK = ParcelHolder(kind="person", reference="clerk-2", display_name="Invented Clerk")
BRANCH_HOLDER = ParcelHolder(kind="branch", reference="fixture-branch")


def flow_order(run, *holders):
    number = run.company.state.add_portal_order(MERCHANT)
    for status, holder in holders:
        run.company.coordination.add_step(
            number, status, holder=holder, reason="No Answer", branch_id="fixture-branch"
        )
    run.company.coordination.set_delivery_branch(number, "fixture-branch")
    return number


def test_driver_who_returned_it_can_be_asked_and_is_shown_as_not_holding_it(run):
    number = flow_order(
        run, ("Delayed", HOLDER), ("In Return", BRANCH_HOLDER), ("Request Cancel", BRANCH_HOLDER)
    )
    run.reject(number)
    run.open(ask_driver(number), WAIT)
    assert len(run.sent(DRIVER)) == 1
    people = run.model.observation()["people"]
    assert people["current_holder"]["kind"] == "branch"
    [former] = people["people_who_held_the_parcel"]
    assert former["holds_it_now"] is False and former["holder_step"] == 1


def test_holder_can_be_anyone_and_the_model_picks_by_step(run):
    number = flow_order(run, ("Delayed", HOLDER), ("Request Cancel", CLERK))
    run.reject(number)
    run.open(
        act("message_person", role="parcel_holder", holder_step=9, text=f"Order {number}?"),
        act(
            "message_person",
            role="parcel_holder",
            holder_step=1,
            text=f"Order {number}: what happened at the door?",
            arabic_text=f"الطلب {number}: ماذا حدث؟",
        ),
        act(
            "message_person",
            role="parcel_holder",
            holder_step=2,
            text=f"Order {number}: do you hold the parcel?",
            arabic_text=f"الطلب {number}: هل الطرد معك؟",
        ),
        WAIT,
    )
    assert "No contact" in run.model.results()[0]["error"]
    assert "what happened at the door" in run.sent(DRIVER)[0]
    assert "do you hold" in run.sent("synthetic:clerk-2")[0]
    people = run.model.observation()["people"]["people_who_held_the_parcel"]
    assert [(p["holder"]["reference"], p["holds_it_now"]) for p in people] == [
        ("driver-7", False),
        ("clerk-2", True),
    ]
    run.reply(DRIVER, "nobody answered", ask_driver(number), WAIT)
    assert "Give holder_step" in run.model.results()[0]["error"]


def test_warehouse_staff_are_not_called_a_driver_in_the_record_or_proposal(run):
    number = flow_order(run, ("Delayed", HOLDER), ("Request Cancel", CLERK))
    run.reject(number)
    ask = act(
        "message_person",
        role="parcel_holder",
        holder_step=2,
        text=f"Order {number}: where is it?",
        arabic_text=f"الطلب {number}: أين هو؟",
    )
    case = run.open(ask, WAIT)
    clerk = "synthetic:clerk-2"
    run.reply(
        clerk,
        "at the warehouse",
        act("save_claim", message_number=2, quote="at the warehouse"),
        propose(claim_numbers=[1, 2]),
    )
    [participant] = [
        p
        for p in run.store.participants(MERCHANT, case.case_id)
        if p.thread_id == run._thread(clerk)
    ]
    assert participant.role == "parcel_holder"
    assert run.store.case_claims(MERCHANT, case.case_id)[-1].role == "parcel_holder"
    [text] = run.sent(MANAGER)
    assert '[claim 2] person who held the parcel (Invented Clerk): "at the warehouse"' in text
    assert "driver (" not in text


def test_records_saved_with_the_old_role_name_still_load():
    from wasel_core.domain.coordination import CoordinationRole

    assert CoordinationRole("driver") == CoordinationRole.PARCEL_HOLDER
    assert CoordinationRole.PARCEL_HOLDER.label == "person who held the parcel"
    with pytest.raises(ValueError):
        CoordinationRole("customer")


def test_a_step_held_by_a_branch_has_no_contact(run):
    number = flow_order(run, ("Delayed", HOLDER), ("Request Cancel", BRANCH_HOLDER))
    run.reject(number)
    run.open(
        act("message_person", role="parcel_holder", holder_step=2, text=f"Order {number}?"),
        propose(),
    )
    assert "branch or virtual" in run.model.results()[0]["error"]
    assert len(run.sent(MANAGER)) == 1


def test_former_holder_is_told_a_decision_that_asks_them_to_act(run):
    number = flow_order(run, ("Delayed", HOLDER), ("Request Cancel", BRANCH_HOLDER))
    run.reject(number)
    case = run.open(propose())
    run.reply(
        MANAGER,
        "approve",
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        act("tell_decision", role="merchant", text=f"Order {number}: the manager decided."),
        act(
            "tell_decision",
            role="parcel_holder",
            asks_to_act=True,
            text=f"Order {number}: the manager decided you collect it again.",
            arabic_text=f"الطلب {number}: قرر المدير أن تستلمه مجددا.",
        ),
        WAIT,
    )
    assert "Will you do this?" in run.sent(DRIVER)[0]
    assert "Will you do this?" not in run.sent(MERCHANT_CONTACT)[0]
    [record] = run.store.case_commitments(MERCHANT, case.case_id)
    assert record.state == "awaiting" and record.role == "parcel_holder"


# Follow-through (M32-M34)


def decided_with_driver_asked(run, number=None):
    number = number or run.order()
    run.reject(number)
    case = run.open(propose())
    run.reply(
        MANAGER,
        "approve",
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        act("tell_decision", role="merchant", text=f"Order {number}: the manager decided."),
        act(
            "tell_decision",
            role="parcel_holder",
            asks_to_act=True,
            text=f"Order {number}: the manager decided to re-deliver.",
            arabic_text=f"الطلب {number}: قرر المدير إعادة التسليم.",
        ),
        WAIT,
    )
    return number, case


def test_tell_decision_must_say_whether_it_asks_to_act(run):
    number = run.order()
    run.reject(number)
    run.open(propose())
    no_flag = act("tell_decision", role="merchant", text=f"Order {number}: decided.")
    no_flag["asks_to_act"] = None
    run.reply(
        MANAGER,
        "approve",
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        no_flag,
        act("tell_decision", role="merchant", text=f"Order {number}: decided."),
        WAIT,
        WAIT,
    )
    assert "asks_to_act is required" in run.model.results()[1]["error"]


def test_will_apply_is_a_claim_and_does_not_close_the_case(run):
    number, case = decided_with_driver_asked(run)
    calls_before = len(run.sent(MANAGER))
    run.reply(
        DRIVER,
        "okay I will go tomorrow",
        act("record_follow_through", message_number=4, quote="made up", answer="will_apply"),
        act(
            "record_follow_through",
            message_number=5,
            quote="okay I will go tomorrow",
            answer="will_apply",
        ),
        WAIT,
    )
    [record] = run.store.case_commitments(MERCHANT, case.case_id)
    assert record.state == "will_apply" and record.words == "okay I will go tomorrow"
    claims = run.store.case_claims(MERCHANT, case.case_id)
    assert (
        claims[-1].statement.text == "okay I will go tomorrow"
        and claims[-1].role == "parcel_holder"
    )
    assert run.load(case).is_open and run.load(case).flagged_at is None
    assert len(run.sent(MANAGER)) == calls_before
    # Nothing further is asked of them.
    run.due(hours=30)
    assert len(run.sent(DRIVER)) == 1


def test_will_not_goes_to_the_manager_with_exact_words_and_flags(run):
    number, case = decided_with_driver_asked(run)
    words = "I can't, my motorcycle is broken"
    run.reply(
        DRIVER,
        words,
        act("record_follow_through", message_number=5, quote=words, answer="will_not"),
        WAIT,
    )
    assert run.store.case_commitments(MERCHANT, case.case_id)[0].state == "will_not"
    notice = run.sent(MANAGER)[-1]
    assert words in notice and "WASEL has not arranged anyone else" in notice and number in notice
    assert run.load(case).flag_reason == "follow_through_refused" and run.load(case).is_open
    # The manager replying clears the flag and wakes the agent.
    run.reply(MANAGER, "ok send someone else", propose(what_happened="The driver cannot go."))
    assert run.load(case).flagged_at is None
    assert len(run.store.case_proposals(MERCHANT, case.case_id)) == 2


def test_silence_gets_one_reminder_then_the_manager_is_told_without_a_model_call(run):
    number, case = decided_with_driver_asked(run)
    calls = len(run.model.seen)
    run.due(hours=2)
    [_, reminder] = run.sent(DRIVER)
    assert reminder.startswith(f"Reminder about order {number}")
    assert "Will you do this?" in reminder
    run.due(hours=22)
    assert len(run.model.seen) == calls
    [record] = run.store.case_commitments(MERCHANT, case.case_id)
    assert record.state == "no_answer"
    assert "person who held the parcel" in run.sent(MANAGER)[-1]
    assert "has not answered whether they will apply it" in run.sent(MANAGER)[-1]
    assert run.load(case).flag_reason == "follow_through_silent" and run.load(case).is_open
    assert len(run.sent(DRIVER)) == 2


def test_a_late_yes_after_silence_is_saved_clears_the_flag_and_tells_the_manager(run):
    number, case = decided_with_driver_asked(run)
    run.due(hours=24)
    run.reply(
        DRIVER,
        "sorry I will do it today",
        act(
            "record_follow_through",
            message_number=7,
            quote="sorry I will do it today",
            answer="will_apply",
        ),
        WAIT,
    )
    assert run.store.case_commitments(MERCHANT, case.case_id)[0].state == "will_apply"
    assert "now says they will apply it" in run.sent(MANAGER)[-1]
    assert run.load(case).flagged_at is None


def test_a_late_refusal_after_silence_also_reaches_the_manager(run):
    number, case = decided_with_driver_asked(run)
    run.due(hours=24)
    run.reply(
        DRIVER,
        "I cannot do it",
        act("record_follow_through", message_number=7, quote="I cannot do it", answer="will_not"),
        WAIT,
    )
    assert "I cannot do it" in run.sent(MANAGER)[-1]
    assert run.store.case_commitments(MERCHANT, case.case_id)[0].state == "will_not"


def test_only_the_manager_clears_a_flag(run):
    number = run.order()
    run.reject(number)
    case = run.open(propose())
    run.due(hours=24)
    assert run.load(case).flag_reason == "manager_silent"
    run.reply(MERCHANT_CONTACT, "any news?", WAIT)
    assert run.load(case).flag_reason == "manager_silent"


def test_a_reply_that_settles_nothing_keeps_the_wait_going(run):
    number, case = decided_with_driver_asked(run)
    run.reply(DRIVER, "what time?", WAIT, WAIT)
    assert "use record_follow_through now" in run.model.results()[0]["error"]
    assert run.store.case_commitments(MERCHANT, case.case_id)[0].state == "awaiting"
    run.due(hours=24)
    assert run.store.case_commitments(MERCHANT, case.case_id)[0].state == "no_answer"


def test_staff_step_during_the_wait_wakes_the_agent_instead(run):
    number, case = decided_with_driver_asked(run)
    run.company.coordination.add_step(
        number, "Picked Up", holder=HOLDER, branch_id="fixture-branch"
    )
    run.due(act("close_case", basis="company_step", step_sequence=4, reason="Applied"), hours=2)
    assert not run.load(case).is_open
    assert len(run.sent(DRIVER)) == 1


def test_only_someone_asked_can_answer_and_only_after_being_asked(run):
    number, case = decided_with_driver_asked(run)
    run.reply(
        MERCHANT_CONTACT,
        "I will apply it",
        act(
            "record_follow_through", message_number=5, quote="I will apply it", answer="will_apply"
        ),
        WAIT,
    )
    assert "not being asked" in run.model.results()[0]["error"]
    assert run.store.case_commitments(MERCHANT, case.case_id)[0].state == "awaiting"


def test_commitments_survive_a_restart_and_v8_upgrades(run, tmp_path):
    number, case = decided_with_driver_asked(run)
    before = run.store.case_commitments(MERCHANT, case.case_id)
    run.reopen()
    assert run.store.case_commitments(MERCHANT, case.case_id) == before
    path = tmp_path / "v8.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=8)
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    assert SQLiteCoordinationStore(SQLiteDatabase(path, dataset="synthetic")) is not None


# Investigating (M45-M50)


def with_details(run, number, *, current=None, submitted=None):
    base = {"customer_name": "Invented", "customer_phone": "03 111222", "address": "Invented st"}
    run.company.coordination.set_order_details(
        number, base | (current or {}), base | (submitted or current or {})
    )


def test_reading_details_saves_differences_as_evidence(run):
    number = run.order()
    with_details(run, number, submitted={"customer_phone": "03 112222"})
    run.reject(number)
    case = run.open(act("read_order_details"), propose())
    result = run.model.results()[0]
    assert result["differences"]["customer_phone"] == {
        "current": "03 111222",
        "originally_submitted": "03 112222",
    }
    [evidence] = run.store.case_evidence(MERCHANT, case.case_id)
    assert evidence.kind == "company_record" and "first submitted 03 112222" in evidence.summary


def test_order_with_no_details_is_reported_not_failed(run):
    number = run.order()
    run.reject(number)
    run.open(act("read_order_details"), propose())
    assert run.model.results()[0]["found"] is False


def test_compare_uses_code_and_only_known_numbers(run):
    number = run.order()
    with_details(run, number)
    run.reject(number, "the right number is 03 112222")
    case = run.open(
        act("compare_phones", first_value="03 111222", second_value="03 999999"),
        act("compare_phones", first_value="03 111222", second_value="03 112222"),
        propose(),
    )
    results = run.model.results()
    assert "Compare only numbers" in results[0]["error"]
    assert results[1]["relation"] == "near" and results[1]["evidence_number"] == 1
    summary = run.store.case_evidence(MERCHANT, case.case_id)[0].summary
    assert (
        "the current company record" in summary and "the merchant" in summary and "near" in summary
    )


def test_theory_needs_evidence_to_conclude_and_survives_a_restart(run):
    number = run.order()
    with_details(run, number, submitted={"customer_phone": "03 112222"})
    run.reject(number)
    case = run.open(
        act("read_order_details"),
        act("update_theory", cause_description="The record is wrong.", cause_state="supported"),
        act(
            "update_theory",
            cause_description="The record is wrong.",
            cause_state="supported",
            evidence_refs=["evidence:9"],
        ),
        act(
            "update_theory",
            cause_description="The record is wrong.",
            cause_state="supported",
            evidence_refs=["evidence:1", "step:3", "claim:1"],
        ),
        act("update_theory", cause_number=7, cause_state="open"),
        act(
            "update_theory",
            cause_description="The driver dialled wrongly.",
            cause_state="ruled_out",
            evidence_refs=["claim:1"],
        ),
        act(
            "propose_to_manager",
            what_happened="The record differs.",
            proposed_solution="Correct the record.",
            claim_numbers=[1],
            conflicts=[],
            unknowns=[],
            what_was_checked=["The order details"],
        ),
    )
    run.reopen()
    causes = run.store.case_causes(MERCHANT, case.case_id)
    assert [(c.number, c.state) for c in causes] == [
        (1, "supported"),
        (2, "ruled_out"),
        (3, "open"),
    ]
    [text] = run.sent(MANAGER)
    assert "Most likely cause:\n- The record is wrong. Evidence: " in text
    assert "first submitted 03 112222" in text and "company step 3; claim 1" in text
    assert "Ruled out:\n- The driver dialled wrongly." in text
    assert "What was checked:\n- The order details" in text


def test_theory_refuses_a_conclusion_without_valid_evidence(run):
    number = run.order()
    run.reject(number)
    run.open(
        act("update_theory", cause_description="A cause.", cause_state="supported"),
        act(
            "update_theory",
            cause_description="A cause.",
            cause_state="supported",
            evidence_refs=["evidence:9"],
        ),
        act("update_theory", cause_number=7, cause_state="open"),
        propose(),
    )
    results = run.model.results()
    assert "must cite evidence_refs" in results[0]["error"]
    assert "not evidence in this case" in results[1]["error"]
    assert "not in the working theory" in results[2]["error"]


def test_theory_refuses_a_new_cause_past_the_limit_but_allows_changes(run):
    number = run.order()
    run.reject(number)
    run.open(
        *(act("update_theory", cause_description=f"Cause {n}.") for n in range(1, 8)),
        act("update_theory", cause_number=6, note="Still possible."),
        propose(),
    )
    results = run.model.results()
    assert all(result["saved"] for result in results[:6])
    assert "already has 6 causes" in results[6]["error"]
    assert results[7]["saved"]


def test_proposal_needs_a_working_theory(run):
    number = run.order()
    run.reject(number)
    bare = {k: v for k, v in propose().items()}
    run.model.actions.append(json.dumps(bare))
    run.open(propose())
    assert "Save your working theory" in run.model.results()[0]["error"]
    assert len(run.sent(MANAGER)) == 1


def test_question_needs_a_reason_and_a_limit_per_person(run):
    number = run.order()
    run.reject(number)
    unexplained = act("message_person", role="merchant", text=f"Order {number}?")
    unexplained["what_answer_changes"] = None
    first = act("message_person", role="merchant", text=f"Order {number}: first?")
    case = run.open(unexplained, first, WAIT)
    assert "what_answer_changes" in run.model.results()[0]["error"]
    run.reply(
        MERCHANT_CONTACT,
        "one",
        act("message_person", role="merchant", text=f"Order {number}: second?"),
        WAIT,
    )
    run.reply(
        MERCHANT_CONTACT,
        "two",
        act("message_person", role="merchant", text=f"Order {number}: third?"),
        WAIT,
    )
    run.reply(
        MERCHANT_CONTACT,
        "three",
        act("message_person", role="merchant", text=f"Order {number}: fourth?"),
        propose(),
    )
    assert "Stop asking them" in run.model.results()[0]["error"]
    assert not any("fourth" in text for text in run.sent(MERCHANT_CONTACT))
    assert run.store.case_proposals(MERCHANT, case.case_id)


def test_question_limit_ends_once_the_manager_has_decided(run):
    number = run.order()
    run.reject(number)
    case = run.open(act("message_person", role="merchant", text=f"Order {number}: first?"), WAIT)
    for answer, question in (("one", "second"), ("two", "third")):
        run.reply(
            MERCHANT_CONTACT,
            answer,
            act("message_person", role="merchant", text=f"Order {number}: {question}?"),
            WAIT,
        )
    run.reply(MERCHANT_CONTACT, "three", propose())
    run.reply(
        MANAGER,
        "approve",
        act("record_decision", decision="approve", message_number=8, quote="approve"),
        act("message_person", role="merchant", text=f"Order {number}: after the decision?"),
        act("tell_decision", role="merchant", text=f"Order {number}: the manager decided."),
        WAIT,
        WAIT,
    )
    assert run.store.case_proposals(MERCHANT, case.case_id)[-1].state == "approved"
    assert run.model.results()[1]["sent"]
    assert any("after the decision" in text for text in run.sent(MERCHANT_CONTACT))


def test_someone_asked_to_act_can_be_answered_when_they_ask_something_back(run):
    number, case = decided_with_driver_asked(run)
    answer = f"Order {number}: any time this evening. Will you go?"
    run.reply(
        DRIVER,
        "What time should I go?",
        act("message_person", role="parcel_holder", text=answer, arabic_text=answer),
        act("message_person", role="parcel_holder", text=f"Order {number}: again?"),
        WAIT,
        WAIT,
    )
    results = run.model.results()
    assert results[0]["sent"]
    assert "One message per person" in results[1]["error"]
    assert any("any time this evening" in text for text in run.sent(DRIVER))
    run.reply(
        DRIVER,
        "Okay, I will go at 6.",
        act(
            "record_follow_through",
            message_number=7,
            quote="Okay, I will go at 6.",
            answer="will_apply",
        ),
        WAIT,
    )
    [commitment] = run.store.case_commitments(MERCHANT, case.case_id)
    assert commitment.state == "will_apply"


def test_questions_and_proposals_need_thinking_which_survives_to_the_next_wake(run):
    number = run.order()
    run.reject(number)
    question = act("message_person", role="merchant", text=f"Order {number}: which number?")
    unthought = {k: v for k, v in question.items() if k != "cause_tests"}
    thought = {**question, "cause_tests": ["Cause 1: confirmed if the numbers differ."]}
    run.open(unthought, thought, WAIT)
    assert "Think first" in run.model.results()[0]["error"]
    assert run.model.results()[1]["sent"]
    bare = {k: v for k, v in propose().items() if k != "established"}
    run.reply(MERCHANT_CONTACT, "03 111", bare, propose())
    assert "Think first" in run.model.results()[1]["error"]
    latest = run.model.observation()["your_latest_thinking"]
    assert latest["cause_tests"] == ["Cause 1: confirmed if the numbers differ."]


def test_conclusion_is_checked_once_before_anything_reaches_the_manager(run, monkeypatch):
    monkeypatch.setattr(tools_module, "CHECK_BEFORE_PROPOSING", True)
    number = run.order()
    run.reject(number)
    run.open(propose(), propose())
    results = run.model.results()
    assert "Check your conclusion once" in results[1]["error"]
    assert "A possible cause." in results[1]["error"]
    assert len(run.sent(MANAGER)) == 1


def test_first_wake_asks_once_whether_everyone_was_asked(run, monkeypatch):
    monkeypatch.setattr(tools_module, "ASK_EVERYONE_FIRST", True)
    number = run.order()
    run.reject(number)
    run.open(
        act("message_person", role="merchant", text=f"Order {number}: which number?"),
        WAIT,
        WAIT,
    )
    results = run.model.results()
    assert "You have not asked the person at holder_step" in results[1]["error"]
    assert "the merchant" not in results[1]["error"]
    assert not run.model.actions


def test_no_proposal_while_a_reply_is_awaited_until_the_silence_deadline(run):
    number = run.order()
    run.reject(number)
    run.open(
        act("message_person", role="merchant", text=f"Order {number}: which number?"),
        propose(),
        WAIT,
    )
    assert "Still waiting for a reply from merchant" in run.model.results()[2]["error"]
    assert not run.sent(MANAGER)
    run.due(hours=2)
    run.due(propose(), hours=22)
    assert len(run.sent(MANAGER)) == 1


def test_manager_is_not_questioned_before_a_proposal_unless_the_agent_insists(run):
    number = run.order()
    run.reject(number)
    question = act(
        "message_person",
        role="branch_manager",
        text=f"Order {number}: who wrote this?",
        arabic_text=f"الطلب {number}: من كتب هذا؟",
    )
    run.open(question, question, WAIT)
    results = run.model.results()
    assert "not part of the investigation" in results[0]["error"]
    assert results[1]["sent"]
    assert len(run.sent(MANAGER)) == 1


def test_first_question_needs_two_saved_causes(run, monkeypatch):
    monkeypatch.setattr(tools_module, "MIN_CAUSES_TO_ASK", 2)
    number = run.order()
    run.reject(number)
    question = act("message_person", role="merchant", text=f"Order {number}: which number?")
    run.open(
        act("update_theory", cause_description="The record is wrong."),
        question,
        act("update_theory", cause_description="The driver dialled wrongly."),
        question,
        WAIT,
    )
    results = run.model.results()
    assert "at least 2 separate" in results[1]["error"]
    assert results[3]["sent"]


def test_silence_wake_refuses_new_questions_and_leaves_a_proposal(run):
    number = run.order()
    run.reject(number)
    run.open(act("message_person", role="merchant", text=f"Order {number}: which number?"), WAIT)
    run.due(hours=2)
    run.due(
        act("message_person", role="parcel_holder", text=f"Order {number}: and you?"),
        propose(),
        hours=22,
    )
    assert "Do not ask more" in run.model.results()[0]["error"]
    assert len(run.sent(MANAGER)) == 1
    assert not run.sent(DRIVER)


def test_company_number_is_not_shown_until_they_have_given_it(run):
    number = run.order()
    with_details(run, number, submitted={"customer_phone": "03 112222"})
    run.reject(number)
    leading = act(
        "message_person",
        role="parcel_holder",
        text=f"Order {number}: did you call 03-111-222?",
        arabic_text=f"الطلب {number}: هل اتصلت؟",
    )
    fair = act(
        "message_person",
        role="parcel_holder",
        text=f"Order {number}: which number did you call?",
        arabic_text=f"الطلب {number}: بأي رقم اتصلت؟",
    )
    run.open(leading, fair, WAIT)
    assert "Do not show the company's phone number" in run.model.results()[0]["error"]
    assert all("111" not in text for text in run.sent(DRIVER))
    # Once they have said it themselves, it may be repeated back.
    run.reply(
        DRIVER,
        "I called 03 111222",
        act("message_person", role="parcel_holder", text=f"Order {number}: you called 03 111222?"),
        WAIT,
    )
    assert any("you called 03 111222" in text for text in run.sent(DRIVER))


def test_decision_may_share_the_number_it_needs(run):
    number = run.order()
    with_details(run, number)
    run.reject(number)
    run.open(propose())
    run.reply(
        MANAGER,
        "approve, call 03 111222",
        act("record_decision", decision="approve", message_number=2, quote="approve"),
        act("tell_decision", role="merchant", text=f"Order {number}: decided."),
        act(
            "tell_decision",
            role="parcel_holder",
            asks_to_act=True,
            text=f"Order {number}: the manager decided you call 03 111222.",
            arabic_text=f"الطلب {number}: قرر المدير.",
        ),
        WAIT,
    )
    assert "03 111222" in run.sent(DRIVER)[0]


def test_company_read_failure_during_a_check_sends_nothing_and_retries(run):
    number = run.order()
    with_details(run, number)
    run.reject(number)

    class Down:
        def __init__(self, company):
            self.company = company

        def __getattr__(self, name):
            return getattr(self.company, name)

        async def read_order_details(self, request):
            return await self.company.for_scenario("unavailable").read_order_details(request)

    run.company = Down(run.company)
    run.reopen()
    case = run.open(act("read_order_details"))
    assert run.sent() == []
    assert any(e.kind == "wake_failed" for e in run.store.case_trace(MERCHANT, case.case_id))


def test_earlier_cases_are_readable(run):
    number = run.order()
    run.reject(number)
    first = run.open(propose())
    run.store.close_case(MERCHANT, first.case_id, closed_by="m", reason="Applied", at=run.now)
    run.company.coordination.add_step(number, "Request Cancel", holder=HOLDER, branch_id="x")
    run.reject(number)
    run.open(act("read_earlier_cases"), propose())
    [earlier] = run.model.results()[0]["earlier_cases"]
    assert earlier["closure_reason"] == "Applied"
    assert earlier["causes"][0]["description"] == "A possible cause."


def test_v10_database_upgrades_and_evidence_is_append_only(tmp_path, run):
    import sqlite3

    path = tmp_path / "v10.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=10)
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    assert SQLiteCoordinationStore(SQLiteDatabase(path, dataset="synthetic")) is not None
    number = run.order()
    with_details(run, number)
    run.reject(number)
    run.open(act("read_order_details"), propose())
    with run.database.transaction() as con:
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            con.execute("UPDATE coordination_evidence SET payload='{}'")
