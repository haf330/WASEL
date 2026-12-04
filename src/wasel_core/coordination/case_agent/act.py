"""Carry out an allowed tool call on the saved records (loop rework step 3).

Called only after `gates` allowed the call. Every write is a record the case file reads back:
messages go through `CaseMessenger` (sent at most once, with a key made from the wake, the
person and the text, so a resumed wake never sends twice), and the agent's own records are
trace events (`fact_recorded`, `fact_replaced`, `note_written`, `message_purpose`,
`manager_update`, `plan_reported`, `promise_watched`, `wake_set`).
"""

import hashlib
import json
from datetime import timedelta
from pathlib import Path

from wasel_core.coordination.case_agent import tools as t
from wasel_core.coordination.case_agent.approval import REPORT_QUESTION, check_decision_reply
from wasel_core.coordination.case_agent.gates import Wake, answers_manager
from wasel_core.coordination.case_agent.times import day_only_checkpoint, work_out
from wasel_core.coordination.time_labels import local
from wasel_core.coordination.timing import (
    ScheduledContactDeferred,
    check_contact_hours,
    working_time,
)
from wasel_core.domain.coordination import (
    CaseDeadline,
    CaseProposal,
    CoordinationRole,
    DeadlineKind,
    InboundMessage,
    OutboundMessage,
    ProposalState,
)
from wasel_core.domain.policy import CoordinationTimings

SKILLS = Path(__file__).parent / "skills"
CHECK_AFTER = timedelta(minutes=30)
DECISIONS = {
    "approved": ProposalState.APPROVED,
    "changed": ProposalState.CHANGED,
    "declined": ProposalState.DECLINED,
}

# The reason code gives when it hands a case to staff after repeated refusals (wake.py).
FORCED = "three refusals in a row"


def send_key(wake_id: str, person: str, text: str) -> str:
    digest = hashlib.sha256(f"{person}\n{text}".encode()).hexdigest()[:16]
    return f"case:{wake_id}:{digest}"


class Actions:
    def __init__(
        self,
        *,
        store,
        messenger,
        case,
        history,
        file,
        now,
        reachable,
        wake_id,
        wake,
        read_details=None,
        timings=None,
    ):
        self.read_details = read_details
        self.timings = timings or CoordinationTimings()
        self.store, self.messenger, self.case = store, messenger, case
        self.history, self.file, self.now = history, file, now
        self.reachable = {r.recipient_reference: (role, r) for role, r in reachable}
        self.wake_id, self.wake = wake_id, wake or Wake()

    # Helpers.
    def _trace(self, kind, **data):
        self.store.trace(self.case, kind, self.now, wake=self.wake_id, **data)

    def _messages(self):
        return self.store.case_messages(self.case.merchant_id, self.case.case_id)

    def _message(self, number: int):
        messages = self._messages()
        return messages[number - 1] if 0 < number <= len(messages) else None

    def _thread(self, person_id: str):
        for participant in self.store.participants(self.case.merchant_id, self.case.case_id):
            thread = self.store.load_thread(participant.thread_id)
            if thread.recipient.recipient_reference == person_id:
                return thread
        role, recipient = self.reachable[person_id]
        thread = self.store.thread_for(recipient, at=self.now)
        self.store.add_participant(
            self.case.merchant_id, self.case.case_id, thread.thread_id, role, at=self.now
        )
        return thread

    async def _send(self, person_id, text, *, key=None, **purpose) -> OutboundMessage:
        thread = self._thread(person_id)
        sent = await self.messenger.send(
            thread.thread_id,
            ((self.case.merchant_id, self.case.case_id),),
            text,
            dedupe_key=key if key is not None else send_key(self.wake_id, person_id, text),
        )
        self._trace("message_purpose", message_id=str(sent.message_id), **purpose)
        self.wake.sent.append((person_id, text))
        return sent

    def _manager(self) -> str:
        return next(p.id for p in self.file.people if p.role == "Branch Manager")

    # The tools.
    async def run(self, name: str, call) -> dict:
        return await getattr(self, name)(call)

    async def read_order(self, call):
        """The steps, and the order's details now and as first submitted. A record can be
        wrong; a difference between the two shows where a wrong value came from."""
        found = await self.read_details(self.case) if self.read_details else None
        details = details_view(found) if found is not None else "not available"
        return {"steps": [s.model_dump(mode="json") for s in self.file.steps], "details": details}

    async def read_earlier_cases(self, call):
        return {"earlier_cases": list(self.file.earlier_cases) or "none"}

    async def read_conversation(self, call):
        person = next((p for p in self.file.people if p.id == call.person), None)
        lines = person.conversation if person else ()
        return {"conversation": [line.model_dump(mode="json") for line in lines]}

    async def open_skill(self, call):
        path = SKILLS / f"{call.name}.md"
        return {"guide": path.read_text(encoding="utf-8") if path.exists() else "Not written yet."}

    async def work_out_time(self, call):
        return work_out(call.when, self.now, said_at=self._said_at(call.when)).model_dump(
            mode="json", exclude={"deadline"}
        )

    def _said_at(self, when):
        if when.said_in_message is None:
            return None
        message = self._message(when.said_in_message)
        if isinstance(message, InboundMessage):
            return message.received_at
        return message.claimed_at if message is not None else None

    async def record_fact(self, call):
        number = len([e for e in self._trace_events() if e.kind == "fact_recorded"]) + 1
        fact = f"F{number}"
        self._trace(
            "fact_recorded",
            fact=fact,
            text=call.text,
            message_id=str(self._message(call.message).message_id),
            quote=call.quote,
            known=call.known,
            no_help=call.no_help,
        )
        if call.replaces:
            self._trace("fact_replaced", fact=call.replaces, by=fact)
        return {"fact": fact}

    def _trace_events(self):
        return self.store.case_trace(self.case.merchant_id, self.case.case_id)

    async def write_note(self, call):
        self._trace("note_written", text=call.text)
        return {"noted": True}

    async def send_message(self, call: t.SendMessage):
        sent = await self._send(
            call.to,
            call.text,
            purpose=call.purpose,
            expects=call.expects,
            about=call.about,
            facts=call.facts,
            for_plan=call.for_plan,
            this_trip=call.this_trip,
        )
        return {"message": self._number(sent), "state": str(sent.state)}

    def _number(self, sent) -> int | None:
        ids = [m.message_id for m in self._messages()]
        return ids.index(sent.message_id) + 1 if sent.message_id in ids else None

    async def report_plan(self, call: t.ReportPlan):
        text = (
            f"{call.what_happened}\n\nSuggested next step: {call.plan}"
            f"{REPORT_QUESTION}{call.decision_needed}"
        )
        check_contact_hours(self.messenger.clock())
        proposal = self.store.save_proposal(
            self.case.merchant_id,
            CaseProposal(
                case_id=self.case.case_id,
                text=text,
                what_happened=call.what_happened,
                proposed_solution=call.plan,
                claim_ids=(),
                created_at=self.now,
            ),
        )
        number = len(self.store.case_proposals(self.case.merchant_id, self.case.case_id))
        try:
            sent = await self._send(
                self._manager(),
                text,
                key=f"proposal:{proposal.proposal_id}",
                purpose="report",
                expects="yes_no",
                facts=call.facts,
            )
        except ScheduledContactDeferred:
            self.store.discard_unsent_proposal(self.case.merchant_id, proposal)
            raise
        self._trace(
            "plan_reported",
            plan=number,
            proposal=str(proposal.proposal_id),
            merchant_return=call.merchant_return,
        )
        return {"plan": number, "message": self._number(sent)}

    async def update_manager(self, call: t.UpdateManager):
        plans = self.store.case_proposals(self.case.merchant_id, self.case.case_id)
        plan = len(plans)
        manager = self._manager()
        prompted = answers_manager(self.file)
        key = f"details:{plans[-1].proposal_id}:{send_key(self.wake_id, manager, call.text)}"
        sent = await self._send(
            manager, call.text, key=key, purpose="inform", expects="none", facts=call.facts
        )
        self._trace(
            "manager_update", plan=plan, why=call.why_it_changes_the_decision, prompted=prompted
        )
        if not prompted:  # only updates sent unasked count towards the limit
            self.wake.updates_since_report += 1
        return {"message": self._number(sent)}

    def decision_refusal(self, call: t.RecordDecision):
        return check_decision_reply(
            self.store.case_proposals(self.case.merchant_id, self.case.case_id),
            self._messages(),
            number=call.message,
            decision=call.decision,
            driver_names=[
                step.holder.display_name
                for step in self.history.steps
                if step.holder.kind == "person"
            ],
        )

    async def record_decision(self, call: t.RecordDecision):
        proposal = self.store.case_proposals(self.case.merchant_id, self.case.case_id)[-1]
        message = self._message(call.message)
        replaced = proposal.state in (ProposalState.CHANGED, ProposalState.APPROVED)
        decided = self.store.decide_proposal(
            self.case.merchant_id,
            proposal.proposal_id,
            state=DECISIONS[call.decision],
            decided_by=CoordinationRole.BRANCH_MANAGER.value,
            decision_message_id=message.message_id,
            decision_words=call.quote,
            decided_at_step=self.history.current_step.sequence,
            at=self.now,
            replace_changed=True,
        )
        if replaced:
            self._trace("decision_replaced", plan=call.plan, earlier=proposal.decision_words)
        if call.change:
            self._trace("decision_change", plan=call.plan, change=call.change)
        return {"plan": call.plan, "state": str(decided.state)}

    async def watch_promise(self, call: t.WatchPromise):
        message_at = self._message(call.message).received_at
        due = day_only_checkpoint(call.by, self.now, message_at=message_at, timings=self.timings)
        if due is None:
            worked = work_out(call.by, self.now, said_at=self._said_at(call.by))
            due = working_time(worked.deadline + CHECK_AFTER, self.timings)
        thread = self._thread(call.person)
        saved, _ = self.store.schedule_deadline(
            self.case.merchant_id,
            CaseDeadline(
                case_id=self.case.case_id,
                kind=DeadlineKind.TIMELINE_CHECK,
                thread_id=thread.thread_id,
                due_at=due,
                created_at=self.now,
                note=f"promise: {call.step}"[:200],
            ),
            replace_pending=True,
        )
        self._trace(
            "promise_watched",
            person=call.person,
            step=call.step,
            quote=call.quote,
            after_step=self.history.current_step.sequence,
            due=due.isoformat(),
            deadline=str(saved.deadline_id),
            depends_on_customer=call.depends_on_customer,
        )
        return {"check_at": local(due)}

    async def wake_me(self, call: t.WakeMe):
        """Wake at a time, on someone's reply, or both. A wait on a reply alone also gets a
        time to look again (the policy's reminder hours, in working time), so a person who
        never answers cannot leave the case waiting for ever (tuning run 2, 2026-11-30)."""
        result = {"waiting_for": call.on_reply_from}
        if call.at is not None:
            worked = work_out(call.at, self.now)
            due = working_time(worked.deadline, self.timings)
            when, why = local(due), call.why
        else:
            due = working_time(
                self.now + timedelta(hours=self.timings.reminder_hours), self.timings
            )
            when, why = local(due), f"no reply yet: {call.why}"
        saved, _ = self.store.schedule_deadline(
            self.case.merchant_id,
            CaseDeadline(
                case_id=self.case.case_id,
                kind=DeadlineKind.TIMELINE_CHECK,
                due_at=due,
                created_at=self.now,
                note=f"wake: {why}"[:200],
            ),
            replace_pending=True,
        )
        result["wake_at"] = when
        self._trace(
            "wake_set",
            why=call.why,
            purpose=self._purpose(call),
            deadline=str(saved.deadline_id),
            **{k: v for k, v in result.items() if v},
        )
        return result

    def _purpose(self, call: t.WakeMe) -> str:
        """What a wait is for (owner, 2026-12-04): the manager's decision on a waiting report, a
        named person's reply, or a check at a time. Code ends each on its own event."""
        if call.on_reply_from is None:
            return "check"
        person = next((p for p in self.file.people if p.id == call.on_reply_from), None)
        plan = self.file.plans[-1] if self.file.plans else None
        if (
            person is not None
            and person.role == "Branch Manager"
            and plan is not None
            and plan.state in ("proposed", "out_of_date")
        ):
            return "decision"
        return "reply"

    async def hand_to_staff(self, call):
        # Traced so the scorecard can tell the agent's own hand-off (table rows 16 and 22) from
        # a stuck case or the code's hand-off after repeated refusals.
        self._trace("handed_to_staff", reason=call.reason[:200], forced=call.reason == FORCED)
        self.store.flag_case(
            self.case.merchant_id, self.case.case_id, reason=call.reason[:200], at=self.now
        )
        return {"handed_to_staff": True}

    async def close_case(self, call):
        step = next(s for s in self.file.steps if s.number == call.step)
        self.store.close_case(
            self.case.merchant_id,
            self.case.case_id,
            closed_by="case_agent",
            reason=f"company step {step.number}: {step.status}",
            at=self.now,
        )
        return {"closed": True}


def details_view(found) -> dict:
    """The order's details now and as first submitted, as the agent and the reader see them."""
    return {
        "now": found.current.model_dump(mode="json", exclude_none=True),
        "first_submitted": (
            found.originally_submitted.model_dump(mode="json", exclude_none=True)
            if found.originally_submitted
            else "not saved"
        ),
    }


def result_text(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)
