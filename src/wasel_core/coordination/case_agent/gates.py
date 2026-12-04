"""Code gates for the case agent's tools (owner-approved hard limits, 2026-11-28).

Each tool call is checked against the case file before anything happens. A refusal carries a
fixed code from the failure catalogue and a plain reason the agent reads next step. The seven
hard limits:

1. Never message a customer.
2. Branch actions only on an approved, current plan; small fixes on this trip need none, and
   an instruction names either "this trip" or the plan it carries out.
3. Don't ask what was already answered.
4. Message pace: at most 2 unanswered messages in a row and about 5 a day per person, and no
   question after 2 replies in a row that gave no new fact; the
   manager gets one report and at most 2 updates before deciding. Approved-plan instructions
   are never held by pace.
5. Close only on a company step that shows the outcome for the current attempt.
6. Never send the same message twice.
7. Every message names the facts it rests on, and those facts must exist.

Plus about 3 messages per wake. Owner, 2026-12-02 (run `eea5ffd6`): a question's subject
(`about`) closes for a person once they said they don't know it or answered it twice, however
it is worded; and while a watched promise is not yet due and nothing new came in, a report
waits; questions may still go out (run `81d9f8e3`: a held question weakened the report).
Owner, 2026-12-04 (action rules): on a blocked delay, no question to someone who gave nothing
usable and no plain wait; a decided plan is reported again only when it failed; a step that
waits on the customer is watched once per delay.
Judgement (who to ask, when to report, wording) stays with the agent; the second reader
(step 6) checks that a message fits its label and facts.
"""

import difflib
from dataclasses import dataclass, field
from datetime import datetime

from wasel_core.coordination.case_agent import tools as t
from wasel_core.coordination.case_agent.times import work_out
from wasel_core.coordination.case_file import CaseFile
from wasel_core.coordination.investigation.actions import Refusal, refuse
from wasel_core.coordination.investigation.base import odd_letters
from wasel_core.coordination.investigation.points import normalize
from wasel_core.coordination.investigation.triage import DELAY_STATUSES, is_new_attempt
from wasel_core.coordination.messages import _without_label

UNANSWERED_IN_A_ROW = 2
REPLIES_WITHOUT_FACT = 2
MESSAGES_PER_DAY = 5
MANAGER_UPDATES = 2
MESSAGES_PER_WAKE = 3
REPEAT_SIMILARITY = 0.85
SAME_SUBJECT = 0.75
ANSWERS_PER_SUBJECT = 2
OUTCOMES = (
    "Delivered",
    "Delivered & Return",
    "Canceled",
    "Cancel Confirmed",
    "Returned",
)
MANAGER = "Branch Manager"
CAN_DO_THIS_TRIP = ("driver", "merchant")


@dataclass
class Wake:
    """What this wake already did, for the per-wake cap and duplicate sends."""

    sent: list[tuple[str, str]] = field(default_factory=list)  # (person id, text)
    updates_since_report: int = 0


def answers_manager(file: CaseFile) -> bool:
    """The manager wrote last: an update now answers their question or task.

    Owner, 2026-11-30: only unprompted updates count towards the limit; in runs 9-12 the limit
    blocked answers to the manager's own questions in 7 plays, 6 of them failed."""
    manager = next((p for p in file.people if p.role == MANAGER), None)
    return bool(manager and manager.conversation and manager.conversation[-1].said_by == "them")


def answered_with_nothing_new(file: CaseFile) -> bool:
    """WASEL already answered the manager's last message and nobody wrote since.

    Owner, 2026-12-01 (tuning run `4bbeb94d`): asked why nobody answered, WASEL sent the same
    "we don't know" twice seconds apart. One answer per manager message; a second waits for news.
    A reminder after the manager's silence follows WASEL's own report, so it is not affected."""
    manager = next((p for p in file.people if p.role == MANAGER), None)
    lines = manager.conversation if manager else ()
    if len(lines) < 2 or lines[-1].said_by != "WASEL" or lines[-2].said_by != "them":
        return False
    last = lines[-1].number
    return not any(
        line.said_by == "them" and line.number > last
        for person in file.people
        if person is not manager
        for line in person.conversation
    )


def _said(file: CaseFile) -> dict[int, tuple[str, str, str]]:
    """Case message number to (person id, who wrote it, text)."""
    found = {}
    for person in file.people:
        for line in person.conversation:
            found[line.number] = (person.id, line.said_by, line.text)
    return found


def _person(file: CaseFile, pid: str):
    return next((p for p in file.people if p.id == pid), None)


def _latest_plan(file: CaseFile):
    return file.plans[-1] if file.plans else None


# Punctuation a quote may gain or lose at its ends (owner, 2026-12-04: a play went to staff
# after "…today morning." was refused three times for a full stop the person never typed).
EDGE = " \t\n.,;:!?\"'()[]…-–—،؛؟"


def _quote_in(quote: str, text: str) -> bool:
    """Every word of the quote is in the text, in order; punctuation at its ends is ignored."""
    words = normalize(quote).strip(EDGE)
    return bool(words) and words in normalize(text)


def _missing_quote(number: int, text: str):
    """The refusal shows the message's own words, so the agent can copy them (owner,
    2026-11-30: one stall repeated a paraphrase three times without seeing them)."""
    return refuse(
        "quote_not_found",
        f'The quote is not in message {number}. Its exact words are: "{text[:1000]}" '
        "Copy the part you mean word for word.",
    )


class Gates:
    def __init__(
        self,
        file: CaseFile,
        now: datetime,
        *,
        wake: Wake | None = None,
        customers: frozenset[str] = frozenset(),
        day_end_hour: int = 21,
        progress_step: int | None = None,
    ):
        self.file, self.now, self.wake = file, now, wake or Wake()
        self.customers, self.day_end_hour = customers, day_end_hour
        self.progress_step = progress_step
        self.said = _said(file)
        self.fact_ids = {f.id for f in file.facts}

    def check(self, name: str, call) -> Refusal | None:
        """None when the call may go ahead; otherwise the refusal to show the agent."""
        if name in t.READS or name in ("write_note", "hand_to_staff"):
            return None
        return getattr(self, f"_{name}")(call)

    # Remember.
    def _record_fact(self, call: t.RecordFact):
        said = self.said.get(call.message)
        if said is None or said[1] == "WASEL":
            return refuse("not_their_message", f"Message {call.message} is not from a person.")
        if not _quote_in(call.quote, said[2]):
            return _missing_quote(call.message, said[2])
        if call.replaces and call.replaces not in self.fact_ids:
            return refuse("fact_unknown", f"There is no current fact {call.replaces}.")
        return None

    # Talk.
    def _facts(self, ids, needed: bool):
        missing = [f for f in ids if f not in self.fact_ids]
        if missing:
            return refuse("fact_unknown", f"No current fact {', '.join(missing)} in the case file.")
        if needed and not ids:
            return refuse("facts_needed", "Name the facts this message rests on.")
        return None

    def _send_message(self, call: t.SendMessage):
        if call.to in self.customers:
            return refuse("customer_contact", "WASEL never messages a customer.")
        person = _person(self.file, call.to)
        if person is None:
            return refuse("unknown_person", f"{call.to} is not a person in this case.")
        if odd_letters(call.text):
            return refuse("bad_text", "Write in English or Arabic letters only.")
        if person.role == MANAGER and call.purpose != "answer":
            return refuse(
                "manager_channel",
                "Reach the Branch Manager with report_plan or update_manager; send_message "
                "only answers their question.",
            )
        if call.purpose == "instruct" and person.role == "branch staff":
            # Owner, 2026-12-04 (play B replay): the branch does its own part of a decision
            # without being asked; questions and information to staff stay allowed.
            return refuse(
                "staff_instruction",
                "Branch staff do the branch's part of a decision without being asked. Tell the "
                "driver and the merchant their part; ask or inform staff only.",
            )
        refusal = self._facts(call.facts, needed=call.purpose in ("inform", "instruct"))
        if refusal:
            return refusal
        approved = None
        if call.purpose == "instruct":
            refusal, approved = self._instruction(call, person)
            if refusal:
                return refusal
        if call.purpose == "ask":
            refusal = self._repeat(call, person) or self._subject(call, person)
            if refusal:
                return refusal
        if call.purpose in ("ask", "remind") and self.file.blocked and person.nothing_usable:
            return refuse("blocked", self.file.blocked)
        if call.purpose == "ask" or (call.purpose == "instruct" and not approved):
            refusal = self._nothing_new(person)
            if refusal:
                return refusal
        return self._pace(call.to, call.text, person, exempt=approved)

    def _instruction(self, call: t.SendMessage, person):
        if call.for_plan is None and not call.this_trip:
            return refuse(
                "plan_needed",
                "An instruction is either the driver's own step on this trip or carries out an "
                "approved plan; say which.",
            ), False
        if call.for_plan is None:
            if person.role not in CAN_DO_THIS_TRIP:
                return refuse(
                    "this_trip_role", "Only the driver or merchant gets a this-trip fix."
                ), False
            return None, False
        plan = _latest_plan(self.file)
        if plan is None or plan.number != call.for_plan:
            return refuse(
                "plan_out_of_date", f"Plan {call.for_plan} is not the current plan."
            ), False
        if plan.state not in ("approved", "changed"):
            return refuse("plan_not_approved", f"Plan {plan.number} is not approved."), False
        return None, True

    def _repeat(self, call: t.SendMessage, person):
        asked = normalize(call.text)
        for q in self.file.questions:
            if person.id not in q.to or q.state != "answered":
                continue
            ratio = difflib.SequenceMatcher(None, asked, normalize(q.text)).ratio()
            if ratio >= REPEAT_SIMILARITY:
                return refuse(
                    "repeat_question",
                    f"Message {q.message} already asked this and message {q.reply} answered it.",
                )
        return None

    def _subject(self, call: t.SendMessage, person):
        """Owner, 2026-12-02: questions are tracked by what they want to learn, not by their
        words. A person who said they don't know it, or answered it twice, is not asked again."""
        if not call.about:
            return None
        about = normalize(call.about)
        known = {f.message: f.known for f in self.file.facts}
        answers = 0
        for q in self.file.questions:
            if q.to != person.who or not q.about or q.state != "answered":
                continue
            if difflib.SequenceMatcher(None, about, normalize(q.about)).ratio() < SAME_SUBJECT:
                continue
            if known.get(q.reply) is False:
                return refuse(
                    "asked_enough",
                    f'{person.who} said they don\'t know "{q.about}" (message {q.reply}). Ask '
                    "someone else who could know, or say once that it cannot be found out.",
                )
            answers += 1
        if answers >= ANSWERS_PER_SUBJECT:
            return refuse(
                "asked_enough",
                f'{person.who} already answered about "{call.about}" {answers} times. Use what '
                "they said, ask someone else, or say once that it cannot be found out.",
            )
        return None

    def _watching(self):
        """Owner, 2026-12-02: an agreed step being watched needs no report until it is due,
        unless something new came in (a message or a new delay). Questions are not held: a
        held question after a failed step left the later report without what it needed."""
        watch = self.file.watching
        if watch is None or not watch.on:
            return None
        return refuse(
            "watching",
            f"You are watching {watch.who}'s step ({watch.step}) until {watch.due}, and nothing "
            "new has come in. It needs no report now; wait. If the time passes with nothing on "
            "the record, ask them once.",
        )

    def _nothing_new(self, person):
        """Owner, 2026-12-01: two replies in a row that gave no new fact ("I don't know", "I
        already called") end the questions to that person until they give one, the record moves
        or the manager decides. A reply WASEL saved a fact from counts as an answer."""
        if person.replies_without_fact >= REPLIES_WITHOUT_FACT:
            return refuse(
                "nothing_new",
                f"{person.who}'s last {person.replies_without_fact} replies gave no new fact. Use "
                "what you have or ask someone else. If their reply did answer, save it as a fact "
                "first.",
            )
        return None

    def _pace(self, pid: str, text: str, person, *, exempt: bool):
        if any(p == pid and normalize(x) == normalize(text) for p, x in self.wake.sent) or any(
            line.said_by == "WASEL" and normalize(_without_label(line.text)) == normalize(text)
            for line in person.conversation
        ):
            return refuse("already_sent", "This exact message already went to them.")
        if len(self.wake.sent) >= MESSAGES_PER_WAKE:
            return refuse("wake_message_cap", "Three messages already went out this wake.")
        if exempt:
            return None
        in_a_row = person.unanswered_in_a_row + sum(1 for p, _ in self.wake.sent if p == pid)
        if in_a_row >= UNANSWERED_IN_A_ROW:
            return refuse(
                "pace_unanswered",
                f"{person.who} has {in_a_row} unanswered messages; wait for them or for news.",
            )
        today = person.messages_today + sum(1 for p, _ in self.wake.sent if p == pid)
        if today >= MESSAGES_PER_DAY:
            return refuse("pace_daily", f"{person.who} already had {today} messages today.")
        return None

    def _report_plan(self, call: t.ReportPlan):
        refusal = self._watching()
        if refusal:
            return refusal
        plan = _latest_plan(self.file)
        if plan is not None and plan.state == "proposed":
            return refuse(
                "plan_pending",
                f"Plan {plan.number} still waits for the manager; use update_manager.",
            )
        if plan is not None and plan.state == "out_of_date":
            return refuse(
                "plan_pending",
                f"Plan {plan.number} is out of date but still open with the manager; use "
                "update_manager to tell them what changed and what you now suggest.",
            )
        manager = next((p for p in self.file.people if p.role == MANAGER), None)
        if manager is None:
            return refuse("no_contact", "No Branch Manager can be reached for this case.")
        if plan is not None and plan.state in ("approved", "changed"):
            refusal = self._decided_plan_in_force(plan, call, manager)
            if refusal:
                return refusal
        return self._facts(call.facts, needed=True) or self._pace(
            manager.id, call.plan, manager, exempt=True
        )

    def _decided_plan_in_force(self, plan, call: t.ReportPlan, manager):
        """Owner, 2026-12-04 (action rules R4, decision table row 20; play B): a decided plan
        is reported again only when it cannot happen as decided: a new delay or attempt on the
        record after the decision, its watched step past due, or the report rests on something
        someone other than the manager said after the decision."""
        after = plan.decided_at_step or 0
        failed = any(
            s.number > after and (s.status in DELAY_STATUSES or is_new_attempt(s))
            for s in self.file.steps
        )
        facts = {f.id: f for f in self.file.facts}
        new_word = plan.decision_message is not None and any(
            (fact := facts.get(i)) is not None
            and fact.message is not None
            and fact.message > plan.decision_message
            and fact.said_by != manager.who
            for i in call.facts
        )
        if failed or plan.watched_step_overdue or new_word:
            return None
        return refuse(
            "plan_in_force",
            f"Plan {plan.number} was decided and nothing shows it cannot happen. Carry it out. "
            "News for the manager goes by update_manager; a later instruction from them is saved "
            "with record_decision as changed. Report again only when the decided step cannot "
            "happen, naming the fact that shows it.",
        )

    def _update_manager(self, call: t.UpdateManager):
        plan = _latest_plan(self.file)
        # Decision table row 21 (2026-12-01): news inside what the manager approved is an
        # update, so a decided plan takes updates too; only a declined or missing plan does not.
        if plan is None or plan.state not in ("proposed", "out_of_date", "approved", "changed"):
            return refuse("no_plan", "There is no report or decided plan to update the manager on.")
        manager = next(p for p in self.file.people if p.role == MANAGER)
        if plan.state != "out_of_date" and (
            any(p == manager.id for p, _ in self.wake.sent) or answered_with_nothing_new(self.file)
        ):
            return refuse(
                "manager_nothing_new",
                "You already answered the manager and nothing new has come in since; wait for "
                "their reply or for news that would change their decision.",
            )
        updates = plan.manager_updates + self.wake.updates_since_report
        if updates >= MANAGER_UPDATES and not answers_manager(self.file):
            return refuse(
                "manager_updates",
                "The manager already had two updates you sent unasked; wait for their reply. "
                "Answering their question or task does not count.",
            )
        return self._facts(call.facts, needed=True) or self._pace(
            manager.id, call.text, manager, exempt=True
        )

    # Decisions and time.
    def _record_decision(self, call: t.RecordDecision):
        plan = _latest_plan(self.file)
        if plan is None or plan.number != call.plan:
            return refuse("plan_out_of_date", f"Plan {call.plan} is not the current plan.")
        if plan.state == "out_of_date":
            return refuse(
                "plan_out_of_date",
                f"Plan {plan.number} is out of date ({'; '.join(plan.changed_since)}); use "
                "update_manager to tell the manager what changed before acting on a decision.",
            )
        # Owner, 2026-12-02 (run fa80d29f): a later reply from the manager may replace a
        # decision saved as changed; approval.py checks that it came after that decision.
        # Owner, 2026-12-04 (decision B2, play B): a later instruction from the manager on an
        # approved plan (a new number, a time, a condition) amends it, saved as changed; it
        # needs no new report.
        if plan.state == "approved" and call.decision != "changed":
            return refuse(
                "plan_decided",
                f"Plan {plan.number} is already approved. A later instruction from the manager "
                "that changes how it is done is saved as changed, with what they changed.",
            )
        if plan.state not in ("proposed", "changed", "approved"):
            return refuse("plan_decided", f"Plan {plan.number} is already {plan.state}.")
        said = self.said.get(call.message)
        manager = next((p for p in self.file.people if p.role == MANAGER), None)
        if said is None or manager is None or said[0] != manager.id or said[1] != "them":
            return refuse("not_their_message", f"Message {call.message} is not the manager's.")
        if not _quote_in(call.quote, said[2]):
            return _missing_quote(call.message, said[2])
        return None

    def _watch_promise(self, call: t.WatchPromise):
        """Owner, 2026-12-04 (decision B1): a step that waits on the customer gets one check per
        delay; at that check, with nothing new, the case goes to the manager."""
        current = self.file.steps[-1].number if self.file.steps else None
        if call.depends_on_customer and current in self.file.conditional_checks:
            return refuse(
                "conditional_again",
                "A step that waits on the customer was already checked once on this delay. If "
                "nobody who can act has a workable step, report one plan.",
            )
        said = self.said.get(call.message)
        if said is None or said[0] != call.person or said[1] != "them":
            return refuse("not_their_message", f"Message {call.message} is not {call.person}'s.")
        if not _quote_in(call.quote, said[2]):
            return _missing_quote(call.message, said[2])
        return self._time(call.by)

    def _wake_me(self, call: t.WakeMe):
        if self.file.blocked:
            return refuse("blocked", self.file.blocked)
        if call.at is None and call.on_reply_from is None:
            return refuse("wait_refused", "Say when to wake, or whose reply to wait for.")
        if call.on_reply_from and _person(self.file, call.on_reply_from) is None:
            return refuse("unknown_person", f"{call.on_reply_from} is not in this case.")
        return self._time(call.at) if call.at else None

    def _time(self, when: t.When):
        worked = work_out(when, self.now, day_end_hour=self.day_end_hour)
        if worked.problem:
            return refuse("bad_time", f"That time cannot be used: {worked.problem}.")
        return None

    # Finish.
    def _close_case(self, call: t.CloseCase):
        step = next((s for s in self.file.steps if s.number == call.step), None)
        if step is not None and step.number == self.progress_step:
            return None
        if step is None or step.status not in OUTCOMES:
            return refuse(
                "close_without_outcome",
                f"Step {call.step} does not show how the case ended; close only on "
                f"{', '.join(OUTCOMES)}. A new In Return step after the decision also closes an "
                "approved return to the merchant, and in a long wait with no plan a new step "
                "after the one you watched from closes it.",
            )
        reopened = next(
            (
                later
                for later in self.file.steps
                if later.number > step.number
                and (later.status in DELAY_STATUSES or is_new_attempt(later))
            ),
            None,
        )
        if reopened is not None:
            return refuse(
                "close_without_outcome",
                f"Company step {reopened.number} reopened the order after step {step.number}. "
                "Use an outcome from the current attempt or keep the case open.",
            )
        return None
