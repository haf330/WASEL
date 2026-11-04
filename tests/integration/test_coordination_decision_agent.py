"""The one-decision agent: code prepares the case file, and the existing rules still decide."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.agent import CaseCoordinator
from wasel_core.coordination.decision import DecisionAgent
from wasel_core.coordination.review import Reviewer
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.geography.execution import DependencyFailure, GeographicLimits
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.settings import FilePolicy

MERCHANT = "fixture-merchant"
MERCHANT_CONTACT = "synthetic:merchant"
DRIVER_CONTACT = "synthetic:driver-7"
DETAILS = {
    "customer_name": "Invented Customer",
    "customer_phone": "03 000111",
    "address": "Invented street 5, Beirut",
    "order_price": "30",
}
HOLDER = ParcelHolder(kind="person", reference="driver-7", display_name="Invented Driver")


def cause(description, **fields):
    return {
        "number": None,
        "description": description,
        "state": "open",
        "evidence": [],
        "deciding_fact": "Scripted fact.",
        "who_knows": None,
        "who_knows_holder_step": None,
        "fact_status": "not_asked",
        **fields,
    }


TWO_CAUSES = [cause("The parcel never left the warehouse."), cause("The customer was out.")]
BEST = cause("The customer was out.", number=2, state="supported", evidence=["claim:1"])


def decision(next_step, **fields):
    return {
        "thinking": "Scripted thinking.",
        "causes": TWO_CAUSES,
        "next": next_step,
        "questions": [],
        "proposal": None,
        "closing": None,
        "wait_reason": None,
        **fields,
    }


def question(role, number, text="do you physically have the parcel?", **fields):
    return {
        "role": role,
        "holder_step": None,
        "text": f"Order {number}: {text}",
        "arabic_text": f"الطلب {number}: هل الطرد معك؟",
        "what_answer_changes": "It separates the causes.",
        **fields,
    }


def draft(**fields):
    return {
        "conclusion": "best_explanation",
        "why_undetermined": None,
        "what_happened": "The merchant says the customer is home.",
        "proposed_solution": "Re-deliver the order, because the customer is home.",
        "conflicts": [],
        "unknowns": [],
        "what_was_checked": ["Order details."],
        **fields,
    }


class Script:
    def __init__(self):
        self.decisions = []
        self.seen = []

    async def complete(self, messages, context):
        self.seen.append(messages)
        reply = self.decisions.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)

    def case_file(self, index=-1):
        content = json.loads(self.seen[index][-1]["content"])
        return content.get("case_file", content)


class Harness:
    def __init__(self, company, database, policy, *, reviewed=False):
        self.company = company
        self.blind_model, self.compare_model = Script(), Script()
        reviewer = Reviewer(self.blind_model, self.compare_model) if reviewed else None
        self.now = datetime(2026, 11, 2, 12, tzinfo=UTC)
        self.messaging = RecordingMessagingAdapter()
        self.model = Script()
        self.store = SQLiteCoordinationStore(SQLiteDatabase(database.path, dataset="synthetic"))
        self.coordinator = CaseCoordinator(
            self.store,
            self.messaging,
            company,
            policy,
            lambda messenger: DecisionAgent(
                self.store,
                messenger,
                company,
                policy,
                self.model,
                limits=GeographicLimits(model_attempts=24),
                clock=lambda: self.now,
                reviewer=reviewer,
            ),
            actor_reference="fixture-coordination-sender",
            clock=lambda: self.now,
        )

    def order(self, *, current=None, submitted=None):
        number = self.company.state.add_portal_order(MERCHANT)
        steps = self.company.coordination
        steps.add_step(number, "Delayed", holder=HOLDER, reason="later", branch_id="fixture-branch")
        steps.add_step(
            number, "Request Cancel", holder=HOLDER, reason="No Answer", branch_id="fixture-branch"
        )
        steps.set_delivery_branch(number, "fixture-branch")
        if current is not None:
            steps.set_order_details(number, current, submitted or current)
        self.company.coordination.reject_cancellation(number, "keep it", MERCHANT_CONTACT)
        return number

    def open(self, *decisions):
        self.model.decisions.extend(decisions)
        [case] = asyncio.run(self.coordinator.poll_rejections(MERCHANT))
        return case

    def reply(self, reference, text, *decisions):
        self.model.decisions.extend(decisions)
        recipient = MessageRecipient(channel="whatsapp", recipient_reference=reference)
        return asyncio.run(
            self.coordinator.receive(recipient, text, dedupe_key=f"{reference}:{text}")
        )

    def due(self, *decisions, hours):
        self.model.decisions.extend(decisions)
        self.now += timedelta(hours=hours)
        return asyncio.run(self.coordinator.run_due())

    def sent(self, reference):
        return [
            m.text for m in self.messaging.messages if m.recipient.recipient_reference == reference
        ]


@pytest.fixture
def run(company, database, simulator_settings):
    return Harness(company, database, FilePolicy(simulator_settings).get_policy())


@pytest.fixture
def reviewed(company, database, simulator_settings):
    return Harness(company, database, FilePolicy(simulator_settings).get_policy(), reviewed=True)


def ask_everyone(number):
    return decision(
        "ask",
        questions=[
            question("merchant", number, "when can the customer be reached?"),
            question("parcel_holder", number),
        ],
    )


def test_one_decision_asks_everyone_and_ends_the_wake(run):
    number = run.order()
    case = run.open(ask_everyone(number))
    assert len(run.model.seen) == 1
    assert len(run.sent(MERCHANT_CONTACT)) == 1 and len(run.sent(DRIVER_CONTACT)) == 1
    causes = run.store.case_causes(MERCHANT, case.case_id)
    assert [c.description for c in causes] == [c["description"] for c in TWO_CAUSES]
    assert causes[0].note.startswith("Deciding fact: Scripted fact.")


def test_the_case_file_arrives_with_order_details_read(run):
    number = run.order(current=DETAILS)
    run.open(ask_everyone(number))
    seen = run.model.case_file(0)
    assert seen["order_details"]["found"] is True
    assert seen["order_details"]["current"]["customer_phone"] == "03 000111"
    assert seen["earlier_cases"] == []
    assert "your_latest_thinking" not in seen


def test_every_reply_becomes_a_claim_and_a_phone_is_compared_without_the_model(run):
    number = run.order(current=DETAILS)
    case = run.open(ask_everyone(number))
    run.reply(DRIVER_CONTACT, "I dialled 03 000112, no answer.", decision("wait"))
    claims = run.store.case_claims(MERCHANT, case.case_id)
    assert claims[-1].statement.text == "I dialled 03 000112, no answer."
    assert claims[-1].source_message_id is not None
    assert len(run.store.case_claims(MERCHANT, case.case_id)) == 2
    evidence = run.store.case_evidence(MERCHANT, case.case_id)
    assert any(item.kind == "comparison" for item in evidence)
    assert any(item["kind"] == "comparison" for item in run.model.case_file()["evidence"])


def test_the_next_wake_remembers_the_thinking_and_deciding_facts(run):
    number = run.order()
    run.open(ask_everyone(number))
    run.reply(DRIVER_CONTACT, "I have it.", decision("wait"))
    last = run.model.case_file()["your_last_decision"]
    assert last["thinking"] == "Scripted thinking."
    assert last["causes"][0]["deciding_fact"] == "Scripted fact."


def test_a_refusal_goes_back_and_a_correction_is_not_saved_twice(run):
    number = run.order()
    bad = decision("ask", questions=[question("parcel_holder", number, holder_step=999)])
    case = run.open(bad, ask_everyone(number))
    assert len(run.model.seen) == 2
    assert "No contact" in " ".join(json.loads(run.model.seen[1][-1]["content"])["not_done"])
    assert len(run.store.case_causes(MERCHANT, case.case_id)) == 2


def test_repeated_corrections_do_not_grow_what_the_model_is_sent(run):
    number = run.order()
    bad = decision("ask", questions=[question("parcel_holder", number, holder_step=999)])
    run.open(bad, bad, ask_everyone(number))
    assert [len(messages) for messages in run.model.seen] == [2, 3, 3]


def test_code_adds_the_order_number_when_a_question_leaves_it_out(run):
    number = run.order()
    plain = {**question("merchant", number), "text": "When can the customer be reached?"}
    run.open(decision("ask", questions=[plain, question("parcel_holder", number)]))
    assert len(run.model.seen) == 1
    assert f"Order {number}: When can the customer" in run.sent(MERCHANT_CONTACT)[0]


def test_it_cannot_propose_while_a_reply_is_awaited(run):
    number = run.order()
    case = run.open(ask_everyone(number))
    run.reply(
        DRIVER_CONTACT,
        "I have it.",
        decision("propose", proposal=draft(), causes=[BEST]),
        decision("wait", causes=[]),
    )
    assert run.store.case_proposals(MERCHANT, case.case_id) == ()
    assert "Still waiting" in " ".join(json.loads(run.model.seen[-1][-1]["content"])["not_done"])


def test_an_open_deciding_fact_gets_one_push_before_a_proposal_can_go(run):
    number = run.order()
    case = run.open(ask_everyone(number))
    run.reply(DRIVER_CONTACT, "I have it.", decision("wait", causes=[]))
    open_fact = [
        BEST,
        cause(
            "The customer works in the mornings.",
            number=1,
            deciding_fact="When the customer can be reached",
            who_knows="merchant",
        ),
    ]
    run.reply(
        MERCHANT_CONTACT,
        "The customer is home.",
        decision("propose", proposal=draft(), causes=open_fact),
        decision("propose", proposal=draft(), causes=open_fact),
    )
    pushed = json.loads(run.model.seen[-1][-1]["content"])["not_done"][0]
    assert "When the customer can be reached" in pushed
    [proposal] = run.store.case_proposals(MERCHANT, case.case_id)
    assert "keep it" in proposal.text and "I have it." in proposal.text
    assert "The customer is home." in proposal.text


def test_silence_past_the_deadline_gets_a_proposal_with_the_silence_stated(run):
    number = run.order()
    case = run.open(ask_everyone(number))
    run.due(decision("propose", proposal=draft(), causes=[BEST]), hours=24)
    [proposal] = run.store.case_proposals(MERCHANT, case.case_id)
    assert "No answer from the merchant" in proposal.text


def test_could_not_determine_is_a_real_answer_in_the_proposal(run):
    number = run.order()
    case = run.open(ask_everyone(number))
    why = "The driver reports calls and the customer reports none; nothing separates them."
    undetermined = draft(conclusion="could_not_determine", why_undetermined=why)
    run.due(decision("propose", proposal=undetermined, causes=[BEST]), hours=24)
    [proposal] = run.store.case_proposals(MERCHANT, case.case_id)
    assert f"Could not determine the cause. {why}" in proposal.text
    assert "Most likely cause" not in proposal.text
    still_open = proposal.text.split("Still open:")[1].split("What was checked:")[0]
    assert "The customer was out." in still_open


def test_could_not_determine_must_say_why(run):
    number = run.order()
    case = run.open(ask_everyone(number))
    run.due(
        decision("propose", proposal=draft(conclusion="could_not_determine"), causes=[BEST]),
        decision("propose", proposal=draft(), causes=[BEST]),
        hours=24,
    )
    assert "why_undetermined" in json.loads(run.model.seen[-1][-1]["content"])["not_done"][0]
    assert len(run.store.case_proposals(MERCHANT, case.case_id)) == 1


def test_a_best_explanation_needs_a_supported_cause(run):
    number = run.order()
    case = run.open(ask_everyone(number))
    run.due(
        decision("propose", proposal=draft(), causes=[]),
        decision("propose", proposal=draft(), causes=[BEST]),
        hours=24,
    )
    assert "supported" in json.loads(run.model.seen[-1][-1]["content"])["not_done"][0]
    assert "Most likely cause" in run.store.case_proposals(MERCHANT, case.case_id)[0].text


def test_the_step_loop_takes_over_once_a_proposal_exists(run):
    number = run.order()
    case = run.open(ask_everyone(number))
    run.due(decision("propose", proposal=draft(), causes=[BEST]), hours=24)
    action = {"thought": "scripted", "tool": "wait", "reason": "not a decision"}
    run.reply("synthetic:fixture-branch-manager", "let me check", action, action)
    assert run.store.case_proposals(MERCHANT, case.case_id)[0].state == "pending"
    assert run.model.seen[-1][0]["content"].startswith("You investigate one delivery problem")
    assert "Tools:" in run.model.seen[-1][0]["content"]


def test_running_out_of_decisions_flags_the_case(run):
    number = run.order()
    bad = decision("ask", questions=[question("parcel_holder", number, holder_step=999)])
    case = run.open(bad, bad, bad, bad)
    assert run.store.load_case(MERCHANT, case.case_id).flag_reason == "agent_stalled"


# The reviewer


def blind(**fields):
    return {
        "thinking": "Blind thinking.",
        "conclusion": "best_explanation",
        "cause": "The customer was asleep during the calls.",
        "evidence": ["claim:1"],
        "why_undetermined": None,
        "what_would_settle": None,
        **fields,
    }


def verdict(kind="agree", **fields):
    return {
        "thinking": "Compare thinking.",
        "verdict": kind,
        "conclusion": "best_explanation",
        "cause": "The customer was asleep during the calls.",
        "evidence": ["claim:1", "claim:99"],
        "why_undetermined": None,
        "what_would_settle": "When the customer is awake.",
        "proposed_solution": "Retry in the evening, because the morning calls went unanswered.",
        "question": None,
        **fields,
    }


def propose_after_silence(harness, number, *review_replies):
    harness.compare_model.decisions.extend(review_replies[1::2])
    harness.blind_model.decisions.extend(review_replies[0::2])
    case = harness.open(ask_everyone(number))
    harness.due(decision("propose", proposal=draft(), causes=[BEST]), hours=24)
    return case


def test_the_blind_call_sees_evidence_but_nothing_the_agent_concluded(reviewed):
    number = reviewed.order()
    propose_after_silence(reviewed, number, blind(), verdict())
    seen = reviewed.blind_model.seen[0][-1]["content"]
    assert "Blind thinking" not in seen and "Scripted thinking" not in seen
    assert "The customer was out" not in seen and "Re-deliver the order" not in seen
    assert json.loads(seen)["claims"]


def test_the_compare_call_sees_the_agents_whole_path(reviewed):
    number = reviewed.order()
    propose_after_silence(reviewed, number, blind(), verdict())
    seen = json.loads(reviewed.compare_model.seen[0][-1]["content"])
    assert seen["your_blind_conclusion"]["thinking"] == "Blind thinking."
    assert seen["agent_path"][0]["thinking"] == "Scripted thinking."
    assert seen["agent_path"][-1]["proposal"]["proposed_solution"].startswith("Re-deliver")
    assert seen["go_back_allowed"] is False


def test_the_reviewers_conclusion_and_solution_lead_the_proposal(reviewed):
    number = reviewed.order()
    case = propose_after_silence(reviewed, number, blind(), verdict())
    [proposal] = reviewed.store.case_proposals(MERCHANT, case.case_id)
    assert "Most likely cause:\n- The customer was asleep during the calls." in proposal.text
    assert "The customer was out." not in proposal.text
    assert "claim 99" not in proposal.text
    assert proposal.proposed_solution.startswith("Retry in the evening")
    assert "What would settle it: When the customer is awake." in proposal.text


def test_when_they_disagree_the_manager_sees_both(reviewed):
    number = reviewed.order()
    undetermined = verdict(
        "disagree",
        conclusion="could_not_determine",
        cause=None,
        why_undetermined="Accounts conflict.",
    )
    case = propose_after_silence(reviewed, number, blind(), undetermined)
    [proposal] = reviewed.store.case_proposals(MERCHANT, case.case_id)
    assert "Could not determine the cause. Accounts conflict." in proposal.text
    assert "Most likely cause" not in proposal.text
    assert (
        "The investigating agent concluded differently:\n- The customer was out." in proposal.text
    )


def test_a_different_kind_of_conclusion_counts_as_disagreement_whatever_it_is_labelled(reviewed):
    number = reviewed.order()
    undetermined = verdict(
        "agree", conclusion="could_not_determine", cause=None, why_undetermined="Accounts conflict."
    )
    case = propose_after_silence(reviewed, number, blind(), undetermined)
    [proposal] = reviewed.store.case_proposals(MERCHANT, case.case_id)
    assert "The investigating agent concluded differently" in proposal.text


def test_a_failed_review_still_sends_the_proposal_labelled_not_reviewed(reviewed):
    number = reviewed.order()
    case = propose_after_silence(reviewed, number, DependencyFailure("model_timeout"))
    [proposal] = reviewed.store.case_proposals(MERCHANT, case.case_id)
    assert "Not reviewed: the independent review failed" in proposal.text
    assert "Most likely cause:\n- The customer was out." in proposal.text
    assert proposal.proposed_solution.startswith("Re-deliver")


def test_an_answer_over_a_limit_goes_back_with_the_reason_and_the_review_survives(reviewed):
    number = reviewed.order()
    long_answer = verdict(cause="x" * 801)
    reviewed.compare_model.decisions.append(long_answer)
    case = propose_after_silence(reviewed, number, blind(), verdict())
    seen = reviewed.compare_model.seen[-1]
    assert seen[-2]["role"] == "assistant" and "cause" in seen[-1]["content"]
    assert "at most 800" in seen[-1]["content"]
    [proposal] = reviewed.store.case_proposals(MERCHANT, case.case_id)
    assert "The customer was asleep during the calls." in proposal.text


def test_a_long_blind_answer_is_accepted(reviewed):
    number = reviewed.order()
    case = propose_after_silence(reviewed, number, blind(why_undetermined="y" * 3000), verdict())
    assert "Not reviewed" not in reviewed.store.case_proposals(MERCHANT, case.case_id)[0].text


def test_unreadable_review_output_counts_as_a_failed_review(reviewed):
    number = reviewed.order()
    reviewed.blind_model.decisions.extend(["not json", "still not json", "again not json"])
    case = reviewed.open(ask_everyone(number))
    reviewed.due(decision("propose", proposal=draft(), causes=[BEST]), hours=24)
    [proposal] = reviewed.store.case_proposals(MERCHANT, case.case_id)
    assert "Not reviewed" in proposal.text


def go_back(number):
    return verdict(
        "go_back",
        question={
            "role": "merchant",
            "holder_step": None,
            "text": f"Order {number}: when does the customer wake up?",
            "arabic_text": None,
            "what_answer_changes": "It sets the retry time.",
        },
    )


def propose_on_reply(harness, reference, text):
    harness.reply(reference, text, decision("propose", proposal=draft(), causes=[BEST]))


def test_it_can_send_the_case_back_once_and_nothing_goes_to_the_manager_yet(reviewed):
    number = reviewed.order()
    case = reviewed.open(ask_everyone(number))
    reviewed.reply(DRIVER_CONTACT, "It rang.", decision("wait", causes=[]))
    reviewed.blind_model.decisions.extend([blind(), blind()])
    reviewed.compare_model.decisions.extend([go_back(number), go_back(number)])
    propose_on_reply(reviewed, MERCHANT_CONTACT, "The customer is home.")
    assert reviewed.store.case_proposals(MERCHANT, case.case_id) == ()
    assert "when does the customer wake up" in reviewed.sent(MERCHANT_CONTACT)[-1]

    # A second go-back is ignored, and the proposal goes out with the final conclusion.
    propose_on_reply(reviewed, MERCHANT_CONTACT, "After noon.")
    assert len(reviewed.sent(MERCHANT_CONTACT)) == 2
    assert len(reviewed.store.case_proposals(MERCHANT, case.case_id)) == 1
    assert json.loads(reviewed.compare_model.seen[-1][-1]["content"])["go_back_allowed"] is False


def test_a_refused_go_back_falls_through_to_the_proposal(reviewed):
    number = reviewed.order()
    case = reviewed.open(ask_everyone(number))
    reviewed.reply(DRIVER_CONTACT, "It rang.", decision("wait", causes=[]))
    reviewed.blind_model.decisions.append(blind())
    bad = go_back(number)
    bad["question"] = {**bad["question"], "role": "parcel_holder", "holder_step": 999}
    reviewed.compare_model.decisions.append(bad)
    propose_on_reply(reviewed, MERCHANT_CONTACT, "The customer is home.")
    assert len(reviewed.store.case_proposals(MERCHANT, case.case_id)) == 1


def test_no_review_is_paid_for_while_a_reply_is_awaited(reviewed):
    number = reviewed.order()
    reviewed.open(ask_everyone(number))
    reviewed.reply(
        DRIVER_CONTACT,
        "It rang.",
        decision("propose", proposal=draft(), causes=[BEST]),
        decision("wait", causes=[]),
    )
    assert reviewed.blind_model.seen == []
