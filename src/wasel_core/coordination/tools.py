"""The agent's validated tools. The model chooses; these rules decide what actually happens.

The model names roles, never addresses, so it cannot widen who is contacted (M3, M4). Every
action cites stored material, quotes must be exact (M14), and the manager's decision must cite
the manager's own words (M10, M12). The company order is re-read before anything goes out, so a
staff change wins over an old plan (M13). A rule failure returns a refusal for the model to act on.
"""

import json
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Literal

from pydantic import Field

from wasel_core.coordination.compare import compare_phones, normalized_phone, phones_in
from wasel_core.domain.coordination import (
    CaseCause,
    CaseClaim,
    CaseDeadline,
    CaseEvidence,
    CaseProposal,
    CauseState,
    CommitmentState,
    CoordinationRole,
    DeadlineKind,
    DeadlineState,
    DecisionCommitment,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    ProposalState,
)
from wasel_core.domain.exceptions import AttributedStatement
from wasel_core.domain.logistics import CompanyOrderReadRequest, LogisticsReadStatus
from wasel_core.domain.records import Record
from wasel_core.geography.execution import DependencyFailure
from wasel_core.memory.coordination import names_order

ARABIC_LETTER = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
# A manager's message this short can match ordinary wording, so it is not treated as a copy.
MIN_COPIED_TEXT = 15
# Questions to one person in one case, a starting value to tune (M50).
MAX_QUESTIONS_PER_PERSON = 3
# A reviewer's send-back gives the agent room to act on it (M63). A starting value to tune.
EXTRA_QUESTIONS_PER_SEND_BACK = 2
MAX_CAUSES = 6
MIN_CAUSES_TO_ASK = 2
CHECK_BEFORE_PROPOSING = True
ASK_EVERYONE_FIRST = True
FOLLOW_THROUGH_QUESTION = "Will you do this? Please reply. / هل ستقوم بذلك؟ الرجاء الرد."


@dataclass(frozen=True)
class ReviewOutcome:
    """What the manager is told about the review (M59, M63). The conclusion stays the agent's."""

    reviewed: bool
    concerns: tuple[str, ...] = ()
    reviewer_view: str | None = None


class ToolRefused(Exception):
    """A rule refused the action. The text goes back to the model, never to a person."""


Thinking = Annotated[str, Field(max_length=300)]


class AgentAction(Record):
    """One step the model proposes. Only the fields its tool needs are read."""

    thought: str = Field(max_length=800)
    tool: Literal[
        "read_case",
        "read_order",
        "read_order_details",
        "read_earlier_cases",
        "compare_phones",
        "update_theory",
        "message_person",
        "save_claim",
        "propose_to_manager",
        "record_decision",
        "tell_decision",
        "record_follow_through",
        "close_case",
        "wait",
    ]
    role: CoordinationRole | None = None
    what_answer_changes: str | None = Field(default=None, max_length=400)
    established: tuple[Thinking, ...] | None = None
    cause_tests: tuple[Thinking, ...] | None = None
    does_not_fit: tuple[Thinking, ...] | None = None
    first_value: str | None = Field(default=None, max_length=60)
    second_value: str | None = Field(default=None, max_length=60)
    cause_number: int | None = None
    cause_description: str | None = Field(default=None, max_length=400)
    cause_state: CauseState | None = None
    evidence_refs: tuple[str, ...] | None = None
    note: str | None = Field(default=None, max_length=400)
    what_was_checked: tuple[str, ...] | None = None
    text: str | None = Field(default=None, max_length=1500)
    arabic_text: str | None = Field(default=None, max_length=1500)
    message_number: int | None = None
    quote: str | None = Field(default=None, max_length=800)
    could_not_determine: str | None = Field(default=None, max_length=1500)
    what_happened: str | None = Field(default=None, max_length=1500)
    proposed_solution: str | None = Field(default=None, max_length=800)
    claim_numbers: tuple[int, ...] | None = None
    conflicts: tuple[str, ...] | None = None
    unknowns: tuple[str, ...] | None = None
    decision: Literal["approve", "change", "decline"] | None = None
    basis: Literal["company_step", "manager"] | None = None
    step_sequence: int | None = None
    holder_step: int | None = None
    asks_to_act: bool | None = None
    answer: Literal["will_apply", "will_not"] | None = None
    reason: str | None = Field(default=None, max_length=500)


def render_step(step) -> dict:
    return step.model_dump(mode="json", exclude_none=True)


def contains_exact(text: str, quote: str | None) -> bool:
    quote = (quote or "").strip()
    return bool(quote) and quote in text


class CaseTools:
    """Tools for one wake of one case."""

    def __init__(self, *, store, messenger, company, policy, wake, clock, trace):
        self.store, self.messenger, self.company = store, messenger, company
        self.policy, self.clock, self.trace = policy, clock, trace
        self.case, self.wake = wake.case, wake
        self.merchant_id = wake.case.merchant_id
        self.history = wake.history
        self.messaged: set = set()
        # Set when the wake should end: waiting, closed or flagged.
        self.finished: str | None = None
        self.asked_about_decision = False
        self.asked_about_follow_through = False
        self.asked_who_acts = False
        self.checked_conclusion = False
        self.checked_everyone_asked = False
        self.checked_manager_question = False
        self.checked_deciding_facts = False
        self.review: ReviewOutcome | None = None
        self.sent_back_this_wake = 0
        self.case_facts: dict = {}
        self.model_context = None

    # What the model sees

    def _participants(self):
        return {
            p.thread_id: p for p in self.store.participants(self.merchant_id, self.case.case_id)
        }

    def _messages(self):
        return self.store.case_messages(self.merchant_id, self.case.case_id)

    def _claims(self):
        return self.store.case_claims(self.merchant_id, self.case.case_id)

    def _evidence(self):
        return self.store.case_evidence(self.merchant_id, self.case.case_id)

    def _causes(self):
        return self.store.case_causes(self.merchant_id, self.case.case_id)

    def _questions_asked(self, thread_id) -> int:
        return sum(
            1
            for message in self._messages()
            if isinstance(message, OutboundMessage)
            and message.thread_id == thread_id
            and message.dedupe_key.startswith("wake:")
        )

    def send_backs(self) -> int:
        return sum(
            1
            for event in self.store.case_trace(self.merchant_id, self.case.case_id)
            if event.kind == "review_send_back"
        )

    def question_limit(self) -> int:
        return MAX_QUESTIONS_PER_PERSON + EXTRA_QUESTIONS_PER_SEND_BACK * self.send_backs()

    def _proposal(self) -> CaseProposal | None:
        proposals = self.store.case_proposals(self.merchant_id, self.case.case_id)
        return proposals[-1] if proposals else None

    def _decision_made(self) -> bool:
        """The question limit bounds the investigation, not carrying out a manager's decision."""
        proposal = self._proposal()
        return proposal is not None and proposal.state in (
            ProposalState.APPROVED,
            ProposalState.CHANGED,
        )

    def _waiting_threads(self) -> set:
        waiting_kinds = (
            DeadlineKind.REMINDER,
            DeadlineKind.PROPOSE_WITHOUT_ANSWER,
            DeadlineKind.MANAGER_FLAG,
            DeadlineKind.FOLLOW_THROUGH_SILENT,
        )
        return {
            deadline.thread_id
            for deadline in self.store.case_deadlines(self.merchant_id, self.case.case_id)
            if deadline.state == DeadlineState.PENDING and deadline.kind in waiting_kinds
        }

    def _awaiting_reply(self, thread_id) -> bool:
        """A pending deadline counts only until the person replies, even with a question back."""
        if thread_id not in self._waiting_threads():
            return False
        messages = [m for m in self._messages() if m.thread_id == thread_id]
        return not messages or not isinstance(messages[-1], InboundMessage)

    def _unanswered(self) -> list[tuple[CoordinationRole, str]]:
        """People who were asked something and have not replied since, with who they are."""
        participants = self._participants()
        asked: dict = {}
        for message in self._messages():
            if isinstance(message, InboundMessage):
                asked.pop(message.thread_id, None)
            elif message.state == OutboundState.SENT and message.dedupe_key.startswith("wake:"):
                asked[message.thread_id] = True
        return [
            (
                participants[thread].role,
                self.store.load_thread(thread).recipient.recipient_reference,
            )
            for thread in asked
            if thread in participants
        ]

    def _language_known(self, thread_id) -> bool:
        return any(
            isinstance(message, InboundMessage) for message in self.store.thread_messages(thread_id)
        )

    def _contact(self, role: CoordinationRole, holder_step: int | None = None):
        if role == CoordinationRole.PARCEL_HOLDER:
            return self.history.holder_contact(holder_step)
        if role == CoordinationRole.BRANCH_MANAGER:
            return self.policy.branch_manager_for(self._branch())
        for participant in self._participants().values():
            if participant.role == CoordinationRole.MERCHANT:
                return self.store.load_thread(participant.thread_id).recipient
        return None

    def _require_clear_holder(self, role, holder_step) -> None:
        """With several people in the flow, the model must say which one it means."""
        if role != CoordinationRole.PARCEL_HOLDER or holder_step is not None:
            return
        people = {s.holder.reference for s in self.history.steps if s.holder.kind == "person"}
        if len(people) > 1:
            raise ToolRefused(
                "Several people held the parcel. Give holder_step for the one you mean."
            )

    def _branch(self):
        return self.history.delivery_branch_id or self.history.current_step.branch_id

    def _person_view(self, contact, role) -> dict:
        thread = self.store.find_thread(contact) if contact else None
        joined = thread is not None and thread.thread_id in self._participants()
        return {
            "can_be_contacted": contact is not None,
            # The merchant's reply through the CRM already shows their language.
            "language_known": role == CoordinationRole.MERCHANT
            or (thread is not None and self._language_known(thread.thread_id)),
            "waiting_for_their_reply": joined and self._awaiting_reply(thread.thread_id),
            "questions_left": None
            if self._decision_made()
            else self.question_limit()
            - (self._questions_asked(thread.thread_id) if thread is not None else 0),
        }

    def _people(self) -> dict:
        current = self.history.current_step.holder
        holders = {}
        for step in self.history.steps:
            if step.holder.kind == "person":
                holders[step.holder.reference] = step
        people = {
            role.value: self._person_view(self._contact(role), role)
            for role in (CoordinationRole.MERCHANT, CoordinationRole.BRANCH_MANAGER)
        }
        people["current_holder"] = current.model_dump(mode="json", exclude_none=True)
        people["people_who_held_the_parcel"] = [
            {
                "holder": step.holder.model_dump(mode="json", exclude_none=True),
                "holder_step": step.sequence,
                "status_at_that_step": step.status,
                "holds_it_now": current.kind == "person" and current.reference == reference,
                **self._person_view(
                    self.history.holder_contact(step.sequence), CoordinationRole.PARCEL_HOLDER
                ),
            }
            for reference, step in holders.items()
        ]
        return people

    def _order_view(self) -> dict:
        history = self.history
        return {
            "number": history.company_order_number,
            "delivery_branch": history.delivery_branch_id,
            "delay_count": history.delay_count,
            "request_cancel_count": history.request_cancel_count,
            "steps": [render_step(step) for step in history.steps],
            "new_steps_since_last_wake": [
                render_step(step)
                for step in history.steps
                if step.sequence > self.case.last_seen_step
            ],
        }

    def observation(self) -> dict:
        participants = self._participants()
        messages = []
        for number, message in enumerate(self._messages(), start=1):
            role = participants[message.thread_id].role
            if isinstance(message, InboundMessage):
                entry = {
                    "from": role,
                    "who": self.store.load_thread(message.thread_id).recipient.recipient_reference,
                    "at": message.received_at,
                    "text": message.text,
                }
            else:
                entry = {
                    "to": role,
                    "who": message.request.recipient.recipient_reference,
                    "at": message.claimed_at,
                    "text": message.request.text,
                    "send_state": message.state,
                }
            messages.append({"number": number, **entry})
        claims = [
            {
                "number": number,
                "role": claim.role,
                "said_by": claim.statement.actor_reference,
                "words": claim.statement.text,
                "source": claim.statement.source_reference,
            }
            for number, claim in enumerate(self._claims(), start=1)
        ]
        proposal = self._proposal()
        return {
            "now": self.clock().isoformat(),
            "wake": {"reason": self.wake.reason},
            "case": {
                "order": self.case.company_order_number,
                "trigger": self.case.trigger,
                "opened_at": self.case.opened_at.isoformat(),
                "steps_at_opening": self.case.opened_at_step,
                "flagged": self.case.flag_reason,
                "current_order": self._order_view(),
            },
            "people": self._people(),
            "not_yet_answered_by": [{"role": role, "who": who} for role, who in self._unanswered()],
            "messages": messages,
            "claims": claims,
            "evidence": [
                {"number": number, "kind": item.kind, "summary": item.summary}
                for number, item in enumerate(self._evidence(), start=1)
            ],
            "your_latest_thinking": self._latest_thinking(),
            "working_theory": [
                {
                    "number": cause.number,
                    "description": cause.description,
                    "state": cause.state,
                    "evidence": cause.evidence_refs,
                    "note": cause.note,
                }
                for cause in self._causes()
            ],
            "follow_through": [
                {
                    "role": record.role,
                    "who": self.store.load_thread(record.thread_id).recipient.recipient_reference,
                    "state": record.state,
                    "words": record.words,
                }
                for record in self.store.case_commitments(self.merchant_id, self.case.case_id)
            ],
            "latest_proposal": None
            if proposal is None
            else {
                "state": proposal.state,
                "proposed_solution": proposal.proposed_solution,
                "decision_words": proposal.decision_words,
            },
        }

    # Company re-read

    async def _read(self):
        request = CompanyOrderReadRequest(
            company_order_number=self.case.company_order_number,
            account_context=self.wake.account_context,
        )
        result = await self.company.read_order_history(request)
        if result.status != LogisticsReadStatus.FOUND or not result.matches_request(request):
            raise DependencyFailure("company_read_failed", temporary=True)
        return result.history

    async def _require_unchanged(self) -> None:
        """Stop anything going out on an old plan if staff moved the order during this wake."""
        history = await self._read()
        if history.current_step.sequence != self.history.current_step.sequence:
            new = [s for s in history.steps if s.sequence > self.history.current_step.sequence]
            self.history = history
            raise ToolRefused(
                "The company order changed just now. Nothing was sent. Consider these new steps: "
                + str([render_step(step) for step in new])
            )

    async def _details(self):
        """The company's values for this order, or None if it holds none."""
        request = CompanyOrderReadRequest(
            company_order_number=self.case.company_order_number,
            account_context=self.wake.account_context,
        )
        result = await self.company.read_order_details(request)
        if result.status == LogisticsReadStatus.NO_INFORMATION:
            return None
        if result.status != LogisticsReadStatus.FOUND or not result.matches_request(request):
            raise DependencyFailure("company_read_failed", temporary=True)
        return result.details

    @staticmethod
    def _record_phones(details) -> dict[str, str]:
        """Each number in the record, normalized, with where it appears."""
        phones: dict[str, str] = {}
        if details is None:
            return phones
        versions = (
            ("the current company record", details.current),
            ("the originally submitted order", details.originally_submitted),
        )
        for label, version in versions:
            if version is None:
                continue
            for value in (version.customer_phone, version.alternative_phone):
                number = normalized_phone(value, "LB") if value else None
                if number is not None:
                    phones.setdefault(number, label)
        return phones

    def _said_phones(self, thread_id=None) -> dict[str, str]:
        """Numbers people wrote in this case, with who wrote them; or only this person's."""
        participants = self._participants()
        said: dict[str, str] = {}
        for message in self._messages():
            if isinstance(message, InboundMessage) and (
                thread_id is None or message.thread_id == thread_id
            ):
                who = participants[message.thread_id].role.label
                for number in phones_in(message.text):
                    said.setdefault(number, f"the {who}")
        if thread_id is None or (
            participants.get(thread_id) is not None
            and participants[thread_id].role == CoordinationRole.MERCHANT
        ):
            # The merchant's CRM reply is a claim with no message on the thread.
            for claim in self._claims():
                if claim.role == CoordinationRole.MERCHANT:
                    for number in phones_in(claim.statement.text):
                        said.setdefault(number, "the merchant")
        return said

    async def _require_answers_stay_independent(self, thread, text) -> None:
        """Never show the company's number to someone who has not given it themselves (M47)."""
        written = text.replace(self.case.company_order_number, " ")
        shown = phones_in(written)
        if not shown:
            return
        record = self._record_phones(await self._details())
        own = self._said_phones(thread.thread_id)
        if any(number in record and number not in own for number in shown):
            raise ToolRefused(
                "Do not show the company's phone number to this person. Ask which number they "
                "have, so their answer is independent."
            )

    # Rules for outgoing text

    def _check_outgoing(self, role: CoordinationRole, text: str) -> None:
        if not names_order(text, self.case.company_order_number):
            raise ToolRefused("Every message must name this order's number.")
        for number in self.store.order_numbers_except(self.case.company_order_number):
            if names_order(text, number):
                raise ToolRefused("The text names another order. Refer only to this order.")
        if role == CoordinationRole.BRANCH_MANAGER:
            return
        participants = self._participants()
        for message in self._messages():
            if (
                isinstance(message, InboundMessage)
                and participants[message.thread_id].role == CoordinationRole.BRANCH_MANAGER
                and len(message.text.strip()) >= MIN_COPIED_TEXT
                and message.text.strip() in text
            ):
                raise ToolRefused("The text copies the manager's message. Do not share it.")

    def _compose(self, role, thread, action) -> str:
        text = (action.text or "").strip()
        if not text:
            raise ToolRefused("text is required")
        known = role == CoordinationRole.MERCHANT or self._language_known(thread.thread_id)
        if not known:
            arabic = (action.arabic_text or "").strip()
            if not ARABIC_LETTER.search(arabic):
                raise ToolRefused(
                    "This person's language is unknown: text must be English and arabic_text the "
                    "same message in Arabic."
                )
            text = f"{text}\n\n{arabic}"
        if self.policy.simulated:
            text = f"SIMULATED - no real delivery\n{text}"
        return text

    async def _send(self, role, thread, text, dedupe_key) -> OutboundMessage:
        self.store.add_participant(
            self.merchant_id, self.case.case_id, thread.thread_id, role, at=self.clock()
        )
        message = await self.messenger.send(
            thread.thread_id,
            ((self.merchant_id, self.case.case_id),),
            text,
            dedupe_key=dedupe_key,
        )
        self.trace("message", role=role, message_id=str(message.message_id), state=message.state)
        return message

    def _awaiting_commitment(self, thread_id) -> DecisionCommitment | None:
        for record in self.store.case_commitments(self.merchant_id, self.case.case_id):
            if record.thread_id == thread_id and record.state == CommitmentState.AWAITING:
                return record
        return None

    def _schedule_silence(self, role, thread) -> None:
        timings = self.policy.coordination_timings
        now = self.clock()
        if self._awaiting_commitment(thread.thread_id) is not None:
            final = (DeadlineKind.FOLLOW_THROUGH_SILENT, timings.silence_hours)
        elif role == CoordinationRole.BRANCH_MANAGER:
            final = (DeadlineKind.MANAGER_FLAG, timings.manager_flag_hours)
        else:
            final = (DeadlineKind.PROPOSE_WITHOUT_ANSWER, timings.silence_hours)
        for kind, hours in ((DeadlineKind.REMINDER, timings.reminder_hours), final):
            self.store.schedule_deadline(
                self.merchant_id,
                CaseDeadline(
                    case_id=self.case.case_id,
                    kind=kind,
                    thread_id=thread.thread_id,
                    due_at=now + timedelta(hours=hours),
                    created_at=now,
                ),
            )

    # Tools

    async def dispatch(self, action: AgentAction) -> dict:
        tool = getattr(self, f"_tool_{action.tool}")
        return await tool(action)

    async def _tool_read_case(self, action) -> dict:
        return self.observation()

    async def _tool_read_order(self, action) -> dict:
        self.history = await self._read()
        return self._order_view()

    async def _tool_read_order_details(self, action) -> dict:
        details = await self._details()
        if details is None:
            return {"found": False, "note": "The company holds no details for this order."}
        current = details.current.model_dump(exclude_none=True)
        result = {"found": True, "current": current, "originally_submitted": None}
        submitted = details.originally_submitted
        if submitted is None:
            self._note_evidence(
                "company_record", "The company holds no originally submitted order."
            )
            return result
        result["originally_submitted"] = submitted.model_dump(exclude_none=True)
        original = submitted.model_dump(exclude_none=True)
        differences = {
            key: {"current": current.get(key), "originally_submitted": original.get(key)}
            for key in sorted(set(current) | set(original))
            if current.get(key) != original.get(key)
        }
        result["differences"] = differences
        for key, values in differences.items():
            self._note_evidence(
                "company_record",
                f"The company's current {key} is {values['current']}, but the merchant first "
                f"submitted {values['originally_submitted']}.",
            )
        if not differences:
            self._note_evidence(
                "company_record",
                "The company's current values match what the merchant first submitted.",
            )
        return result

    def _note_evidence(self, kind, summary) -> int:
        return self.store.add_evidence(
            self.merchant_id,
            CaseEvidence(
                case_id=self.case.case_id, kind=kind, summary=summary, recorded_at=self.clock()
            ),
        )

    async def _tool_read_earlier_cases(self, action) -> dict:
        earlier = [
            case
            for case in self.store.cases_for_order(self.merchant_id, self.case.company_order_number)
            if case.case_id != self.case.case_id
        ]
        return {
            "earlier_cases": [
                {
                    "trigger": case.trigger,
                    "opened_at": case.opened_at.isoformat(),
                    "closed_at": case.closed_at.isoformat() if case.closed_at else None,
                    "closure_reason": case.closure_reason,
                    "flagged": case.flag_reason,
                    "causes": [
                        {"description": cause.description, "state": cause.state}
                        for cause in self.store.case_causes(self.merchant_id, case.case_id)
                    ],
                }
                for case in earlier
            ]
        }

    async def _tool_compare_phones(self, action) -> dict:
        """Compare numbers from the record or people's words; code decides how they relate."""
        known = self._said_phones()
        for value, source in self._record_phones(await self._details()).items():
            known[value] = f"{known[value]} and {source}" if value in known else source
        result = compare_phones(action.first_value or "", action.second_value or "")
        sources = []
        for value in (result.first_normalized, result.second_normalized):
            if value is None:
                return {
                    "relation": result.relation,
                    "note": "A value could not be read as a phone.",
                }
            if value not in known:
                raise ToolRefused(
                    "Compare only numbers from the company record or written by someone in this "
                    "case. Read the order details first if you need the record's number."
                )
            sources.append(known[value])
        number = self._note_evidence(
            "comparison",
            f"{action.first_value} (from {sources[0]}) and {action.second_value} (from "
            f"{sources[1]}): {result.relation.value}.",
        )
        return {"relation": result.relation, "evidence_number": number}

    def _check_refs(self, refs) -> tuple[str, ...]:
        limits = {
            "claim": len(self._claims()),
            "evidence": len(self._evidence()),
            "step": max(step.sequence for step in self.history.steps),
        }
        for ref in refs:
            kind, _, number = ref.partition(":")
            if kind not in limits or not number.isdigit() or not 1 <= int(number) <= limits[kind]:
                raise ToolRefused(
                    f"{ref!r} is not evidence in this case. Cite claim:N, evidence:N or step:N."
                )
        return tuple(refs)

    async def _tool_update_theory(self, action) -> dict:
        causes = self._causes()
        existing = next((c for c in causes if c.number == action.cause_number), None)
        if action.cause_number is not None and existing is None:
            raise ToolRefused("cause_number is not in the working theory")
        description = (action.cause_description or "").strip() or (
            existing.description if existing else ""
        )
        if not description:
            raise ToolRefused("cause_description is required for a new cause")
        if existing is None and len(causes) >= MAX_CAUSES:
            raise ToolRefused(
                f"The working theory already has {MAX_CAUSES} causes. Change one by cause_number."
            )
        state = action.cause_state or (existing.state if existing else CauseState.OPEN)
        refs = self._check_refs(
            action.evidence_refs
            if action.evidence_refs is not None
            else (existing.evidence_refs if existing else ())
        )
        if state != CauseState.OPEN and not refs:
            raise ToolRefused("A supported or ruled out cause must cite evidence_refs.")
        cause = self.store.save_cause(
            self.merchant_id,
            CaseCause(
                case_id=self.case.case_id,
                number=existing.number if existing else len(causes) + 1,
                description=description,
                state=state,
                evidence_refs=refs,
                note=(action.note or "").strip() or (existing.note if existing else None),
                updated_at=self.clock(),
            ),
        )
        return {"saved": True, "cause_number": cause.number, "state": cause.state}

    @staticmethod
    def _require_thinking(action) -> None:
        if None in (action.established, action.cause_tests, action.does_not_fit):
            raise ToolRefused(
                "Think first: give established, cause_tests and does_not_fit. An empty list is "
                "fine for does_not_fit."
            )

    def _latest_thinking(self) -> dict | None:
        """Thinking from the latest question or proposal; a new wake has no other memory of it."""
        for event in reversed(self.store.case_trace(self.merchant_id, self.case.case_id)):
            action = event.data.get("action", {}) if event.kind == "tool_call" else {}
            if "cause_tests" in action and "error" not in event.data.get("result", {}):
                return {
                    field: action.get(field, [])
                    for field in ("established", "cause_tests", "does_not_fit")
                }
        return None

    def _check_manager_question_once(self, role) -> None:
        """The manager decides at the end, so investigation questions go to others first."""
        if (
            role != CoordinationRole.BRANCH_MANAGER
            or self._proposal() is not None
            or self.checked_manager_question
        ):
            return
        self.checked_manager_question = True
        raise ToolRefused(
            "The Branch Manager decides at the end, and is not part of the investigation. Nothing "
            "was sent. Ask someone else. Send this again only if nobody else could know the answer."
        )

    def _require_replies_in(self) -> None:
        """Answers still coming could change the conclusion; only the deadline ends the wait."""
        if self.wake.reason == "no_answer":
            return
        waiting = [
            participant.role.value
            for thread_id, participant in self._participants().items()
            if self._awaiting_reply(thread_id)
        ]
        if waiting:
            raise ToolRefused(
                f"Still waiting for a reply from {', '.join(waiting)}. Call wait: their reply or "
                "the silence deadline will wake you, and you can propose then."
            )

    async def _tool_message_person(self, action) -> dict:
        self._require_thinking(action)
        if not self._decision_made():
            if self.wake.reason == "no_answer" and not self.sent_back_this_wake:
                raise ToolRefused(
                    "Someone stayed silent past the deadline. Do not ask more: propose with what "
                    "is known, and say who did not answer."
                )
            if len(self._causes()) < MIN_CAUSES_TO_ASK:
                raise ToolRefused(
                    f"Save at least {MIN_CAUSES_TO_ASK} separate possible causes with "
                    "update_theory before asking anyone, one idea each."
                )
        role = action.role
        if role is None:
            raise ToolRefused("role is required")
        if not (action.what_answer_changes or "").strip():
            raise ToolRefused(
                "what_answer_changes is required: say what each possible answer would change."
            )
        self._check_manager_question_once(role)
        self._require_clear_holder(role, action.holder_step)
        contact = self._contact(role, action.holder_step)
        if contact is None:
            raise ToolRefused(
                f"No contact for {role.value} at that step. A branch or virtual holder has no "
                "contact. Choose another person or propose."
            )
        thread = self.store.thread_for(contact, at=self.clock())
        if thread.thread_id in self.messaged:
            raise ToolRefused("One message per person per wake. Combine your questions.")
        if self._awaiting_reply(thread.thread_id):
            raise ToolRefused(
                f"Still waiting for {role.value}'s reply; a reminder is set. Do not ask again."
            )
        if (
            not self._decision_made()
            and self._questions_asked(thread.thread_id) >= self.question_limit()
        ):
            raise ToolRefused(
                f"You have asked this person {self.question_limit()} questions on this case. "
                "Stop asking them, and propose with what is known."
            )
        key = f"wake:{self.wake.reference}:{thread.thread_id}"
        if self.store.outbound_by_key(thread.thread_id, key) is not None:
            raise ToolRefused("Already sent to this person for this wake.")
        await self._require_unchanged()
        text = self._compose(role, thread, action)
        self._check_outgoing(role, text)
        await self._require_answers_stay_independent(thread, text)
        if any(
            isinstance(sent, OutboundMessage) and sent.request.text == text
            for sent in self.store.thread_messages(thread.thread_id)
        ):
            raise ToolRefused("You already sent this person these exact words. Do not repeat them.")
        message = await self._send(role, thread, text, key)
        self.messaged.add(thread.thread_id)
        if message.state != OutboundState.SENT:
            return {"sent": False, "state": message.state, "note": "Not repeated automatically."}
        self._schedule_silence(role, thread)
        return {"sent": True}

    def _inbound(self, number: int | None) -> InboundMessage:
        messages = self._messages()
        if number is None or not 1 <= number <= len(messages):
            raise ToolRefused("message_number is not a message in this case")
        message = messages[number - 1]
        if not isinstance(message, InboundMessage):
            raise ToolRefused("That message was sent by WASEL, not by a person.")
        return message

    async def _tool_save_claim(self, action) -> dict:
        message = self._inbound(action.message_number)
        if not contains_exact(message.text, action.quote):
            raise ToolRefused("quote must be exact words from that message")
        quote = action.quote.strip()
        participant = self._participants()[message.thread_id]
        speaker = self.store.load_thread(message.thread_id).recipient.recipient_reference
        for number, claim in enumerate(self._claims(), start=1):
            if claim.source_message_id == message.message_id and claim.statement.text == quote:
                return {"saved": True, "claim_number": number}
        self.store.add_claim(
            self.merchant_id,
            CaseClaim(
                case_id=self.case.case_id,
                role=participant.role,
                source_message_id=message.message_id,
                statement=AttributedStatement(
                    actor_reference=speaker,
                    text=quote,
                    source_reference=f"message:{message.message_id}",
                    recorded_at=self.clock(),
                ),
            ),
        )
        return {"saved": True, "claim_number": len(self._claims())}

    def save_replies_as_claims(self) -> None:
        """Save every reply in full, attributed by code, so the model cannot misquote one."""
        participants = self._participants()
        saved = {claim.source_message_id for claim in self._claims()}
        for message in self._messages():
            if (
                not isinstance(message, InboundMessage)
                or message.message_id in saved
                or not message.text.strip()
            ):
                continue
            self.store.add_claim(
                self.merchant_id,
                CaseClaim(
                    case_id=self.case.case_id,
                    role=participants[message.thread_id].role,
                    source_message_id=message.message_id,
                    statement=AttributedStatement(
                        actor_reference=self.store.load_thread(
                            message.thread_id
                        ).recipient.recipient_reference,
                        text=message.text.strip(),
                        source_reference=f"message:{message.message_id}",
                        recorded_at=self.clock(),
                    ),
                ),
            )

    def _new_evidence_since(self, proposal: CaseProposal) -> bool:
        if self.history.current_step.sequence > proposal.decided_at_step:
            return True
        return any(
            isinstance(message, InboundMessage)
            and message.received_at >= proposal.decided_at
            and message.message_id != proposal.decision_message_id
            for message in self._messages()
        )

    def _check_conclusion_once(self) -> None:
        """Asked once a wake, before the manager sees anything, so the theory can still change."""
        if self.checked_conclusion or not CHECK_BEFORE_PROPOSING:
            return
        self.checked_conclusion = True
        theory = [
            {"number": c.number, "state": c.state, "cause": c.description} for c in self._causes()
        ]
        raise ToolRefused(
            "Nothing was sent. Check your conclusion once, then call propose_to_manager again. "
            f"Your theory: {json.dumps(theory, ensure_ascii=False)}. "
            "(1) What is your best explanation of why this failed, and what supports it? A fact "
            "someone reported is not an explanation. "
            "(2) You do not need proof: the proposal is labelled as not verified, and the manager "
            "decides. Mark your best-supported explanation as supported even if it is uncertain, "
            "and list what is unknown. "
            "(3) Ruled out needs evidence against a cause. Not proven leaves it open. "
            "Say the cause could not be determined only when your causes are truly balanced. The "
            "proposed solution should act on your best explanation."
        )

    async def _tool_propose_to_manager(self, action) -> dict:
        self._require_thinking(action)
        what, solution = (
            (action.what_happened or "").strip(),
            (action.proposed_solution or "").strip(),
        )
        if not what or not solution:
            raise ToolRefused("what_happened and proposed_solution are required")
        latest = self._proposal()
        if latest is not None:
            if latest.state == ProposalState.PENDING:
                raise ToolRefused("A proposal is already waiting for the manager.")
            if not self._new_evidence_since(latest):
                raise ToolRefused("The manager has decided, and there is no new evidence since.")
        if not self._causes():
            raise ToolRefused(
                "Save your working theory with update_theory first: the possible causes you "
                "considered, even if you could not determine one."
            )
        claims = self._claims()
        numbers = action.claim_numbers or ()
        if not numbers or any(not 1 <= number <= len(claims) for number in numbers):
            raise ToolRefused("claim_numbers must cite at least one saved claim")
        self._require_replies_in()
        self._check_conclusion_once()
        await self._require_unchanged()
        contact = self._contact(CoordinationRole.BRANCH_MANAGER)
        if contact is None:
            self.store.flag_case(
                self.merchant_id, self.case.case_id, reason="no_branch_manager", at=self.clock()
            )
            self.finished = "flagged"
            return {"sent": False, "flagged": "no Branch Manager is set for this branch"}
        cited = [claims[number - 1] for number in dict.fromkeys(numbers)]
        unknowns = list(action.unknowns or ())
        unknowns += [
            f"No answer from the {role.label} ({self._display(who)})."
            for role, who in self._unanswered()
        ]
        text = self._render(
            what,
            solution,
            [(claims.index(claim) + 1, claim) for claim in cited],
            action.conflicts or (),
            unknowns,
            action.what_was_checked or (),
            action.could_not_determine,
        )
        proposal = self.store.save_proposal(
            self.merchant_id,
            CaseProposal(
                case_id=self.case.case_id,
                text=text,
                what_happened=what,
                proposed_solution=solution,
                claim_ids=tuple(claim.claim_id for claim in cited),
                created_at=self.clock(),
            ),
        )
        return await send_proposal(self, proposal, contact)

    def _display(self, reference) -> str:
        """A person's name from the company steps, or their reference if it holds none."""
        for contact in self.history.holder_contacts:
            if contact.recipient.recipient_reference == reference:
                for step in self.history.steps:
                    if step.holder.reference == contact.reference and step.holder.display_name:
                        return step.holder.display_name
        return reference

    def _describe_ref(self, ref) -> str:
        kind, _, number = ref.partition(":")
        if kind == "claim":
            return f"claim {number}"
        if kind == "step":
            return f"company step {number}"
        return f'"{self._evidence()[int(number) - 1].summary}"'

    def _cause_line(self, cause) -> str:
        evidence = "; ".join(self._describe_ref(ref) for ref in cause.evidence_refs)
        return f"- {cause.description}" + (f" Evidence: {evidence}." if evidence else "")

    def _conclusion_lines(self, supported, undetermined) -> list[str]:
        lines = [f"Most likely cause:\n{self._cause_line(cause)}" for cause in supported] or [
            f"Could not determine the cause. {undetermined or ''}".strip()
        ]
        review = self.review
        if review is None:
            return lines
        if not review.reviewed:
            lines.append(
                "Not reviewed: the independent review failed, so nobody checked this conclusion."
            )
            return lines
        if review.concerns:
            lines += ["", "The independent reviewer's unresolved concerns:"]
            lines += [f"- {concern}" for concern in review.concerns]
        if review.reviewer_view:
            lines += ["", "The independent reviewer concluded differently:"]
            lines.append(f"- {review.reviewer_view}")
        if not review.concerns and not review.reviewer_view:
            lines.append("An independent review of this investigation found no problem.")
        return lines

    def _render(
        self, what, solution, claims, conflicts, unknowns, checked, undetermined=None
    ) -> str:
        """Fixed English sections (M22, M45); code writes the facts, attributions and theory."""
        causes = self._causes()
        supported = [c for c in causes if c.state == CauseState.SUPPORTED]
        ruled_out = [c for c in causes if c.state == CauseState.RULED_OUT]
        still_open = [c for c in causes if c.state == CauseState.OPEN]
        if undetermined:
            # An undetermined conclusion names no cause, so any it leaned towards stays open.
            still_open = supported + still_open
            supported = []
        conclusion = self._conclusion_lines(supported, undetermined)
        lines = ["SIMULATED - no real delivery"] if self.policy.simulated else []
        lines += [
            f"WASEL proposal for order {self.case.company_order_number}",
            f"Case: {self.case.case_id}",
            f"Why: {self.case.trigger.value.replace('_', ' ')}",
            "",
            "WASEL's conclusion (not a verified fact):",
            *conclusion,
            "",
            "Proposed solution:",
            solution,
            "",
            "What happened:",
            what,
            "",
            "Ruled out:",
            *([self._cause_line(cause) for cause in ruled_out] or ["- Nothing."]),
            "",
            "Still open:",
            *([self._cause_line(cause) for cause in still_open] or ["- Nothing."]),
            "",
            "What was checked:",
            *([f"- {item}" for item in checked] or ["- Not stated."]),
            "",
            "Company record, every step:",
            *(
                f"{step.sequence}. {step.status}, holder "
                f"{step.holder.display_name or step.holder.reference or step.holder.kind}"
                + (f", reason: {step.reason}" if step.reason else "")
                for step in self.history.steps
            ),
            "",
            "Who said what (statements, not verified):",
            *(
                f"- [claim {number}] {claim.role.label} "
                f"({self._display(claim.statement.actor_reference)}): "
                f'"{claim.statement.text}"'
                for number, claim in claims
            ),
            "",
            "Conflicts:",
            *([f"- {item}" for item in conflicts] or ["- None recorded."]),
            "",
            "Unknown:",
            *([f"- {item}" for item in unknowns] or ["- Nothing recorded."]),
            "",
            "Please reply: approve, change (say how) or decline. You apply any change in the "
            "company system; WASEL changes nothing.",
        ]
        return "\n".join(lines)

    async def _tool_record_decision(self, action) -> dict:
        proposal = self._proposal()
        if proposal is None or proposal.state != ProposalState.PENDING:
            raise ToolRefused("No proposal is waiting for a decision.")
        if action.decision is None:
            raise ToolRefused("decision is required")
        message = self._inbound(action.message_number)
        participant = self._participants()[message.thread_id]
        if participant.role != CoordinationRole.BRANCH_MANAGER:
            raise ToolRefused("Only the Branch Manager decides.")
        if message.received_at < proposal.created_at:
            raise ToolRefused("That message came before the proposal.")
        if not contains_exact(message.text, action.quote):
            raise ToolRefused("quote must be the manager's exact deciding words")
        state = {
            "approve": ProposalState.APPROVED,
            "change": ProposalState.CHANGED,
            "decline": ProposalState.DECLINED,
        }[action.decision]
        speaker = self.store.load_thread(message.thread_id).recipient.recipient_reference
        self.store.decide_proposal(
            self.merchant_id,
            proposal.proposal_id,
            state=state,
            decided_by=speaker,
            decision_message_id=message.message_id,
            decision_words=action.quote.strip(),
            decided_at_step=self.history.current_step.sequence,
            at=self.clock(),
        )
        self.store.cancel_deadlines(
            self.merchant_id, self.case.case_id, at=self.clock(), thread_id=message.thread_id
        )
        self.store.clear_flag(self.merchant_id, self.case.case_id)
        if state == ProposalState.DECLINED:
            return {"recorded": "declined", "next": "Tell nobody. Wait for new evidence."}
        return {"recorded": state.value, "next": "Tell those who need it with tell_decision."}

    async def _tool_tell_decision(self, action) -> dict:
        proposal = self._proposal()
        if proposal is None or proposal.state not in (
            ProposalState.APPROVED,
            ProposalState.CHANGED,
        ):
            raise ToolRefused("Nothing was approved. There is no decision to tell.")
        role = action.role
        if role not in (CoordinationRole.MERCHANT, CoordinationRole.PARCEL_HOLDER):
            raise ToolRefused("A decision is told to the merchant or a parcel_holder.")
        if action.asks_to_act is None:
            raise ToolRefused("asks_to_act is required: does the decision ask this person to act?")
        self._require_clear_holder(role, action.holder_step)
        contact = self._contact(role, action.holder_step)
        if contact is None:
            raise ToolRefused(f"No contact for {role.value} at that step.")
        thread = self.store.thread_for(contact, at=self.clock())
        key = f"decision:{proposal.proposal_id}:{thread.thread_id}"
        if self.store.outbound_by_key(thread.thread_id, key) is not None:
            raise ToolRefused("This person was already told this decision.")
        await self._require_unchanged()
        text = self._compose(role, thread, action)
        self._check_outgoing(role, text)
        if action.asks_to_act:
            text = f"{text}\n\n{FOLLOW_THROUGH_QUESTION}"
        message = await self._send(role, thread, text, key)
        if action.asks_to_act and message.state == OutboundState.SENT:
            self.store.save_commitment(
                self.merchant_id,
                DecisionCommitment(
                    proposal_id=proposal.proposal_id,
                    case_id=self.case.case_id,
                    thread_id=thread.thread_id,
                    role=role,
                    decision_message_id=message.message_id,
                    asked_at=self.clock(),
                ),
            )
            self._schedule_silence(role, thread)
        return {"sent": message.state == OutboundState.SENT, "state": message.state}

    async def _tool_record_follow_through(self, action) -> dict:
        """Save what someone said about applying a decision; a refusal goes to the manager."""
        if action.answer is None:
            raise ToolRefused("answer is required: will_apply or will_not")
        message = self._inbound(action.message_number)
        if not contains_exact(message.text, action.quote):
            raise ToolRefused("quote must be that person's exact words")
        # A late answer after silence still counts; the manager was told of the silence.
        record = next(
            (
                item
                for item in self.store.case_commitments(self.merchant_id, self.case.case_id)
                if item.thread_id == message.thread_id
                and item.state in (CommitmentState.AWAITING, CommitmentState.NO_ANSWER)
            ),
            None,
        )
        if record is None:
            raise ToolRefused("That person is not being asked about applying a decision.")
        if message.received_at < record.asked_at:
            raise ToolRefused("That message came before they were told the decision.")
        quote = action.quote.strip()
        speaker = self.store.load_thread(message.thread_id).recipient.recipient_reference
        now = self.clock()
        state = (
            CommitmentState.WILL_APPLY
            if action.answer == "will_apply"
            else CommitmentState.WILL_NOT
        )
        self.store.settle_commitment(
            self.merchant_id,
            record,
            state=state,
            at=now,
            source_message_id=message.message_id,
            words=quote,
        )
        self.store.add_claim(
            self.merchant_id,
            CaseClaim(
                case_id=self.case.case_id,
                role=record.role,
                source_message_id=message.message_id,
                statement=AttributedStatement(
                    actor_reference=speaker,
                    text=quote,
                    source_reference=f"message:{message.message_id}",
                    recorded_at=now,
                ),
            ),
        )
        common = dict(
            store=self.store,
            messenger=self.messenger,
            policy=self.policy,
            case=self.case,
            history=self.history,
            record=record,
            speaker=speaker,
            clock=self.clock,
        )
        if state == CommitmentState.WILL_NOT:
            await tell_manager_follow_through(
                **common,
                said=f'said they will not or cannot apply it: "{quote}"',
                flag_reason="follow_through_refused",
                key="refused",
            )
            return {"recorded": state.value, "manager_told": True}
        if record.state == CommitmentState.NO_ANSWER:
            await tell_manager_follow_through(
                **common,
                said=f'now says they will apply it: "{quote}"',
                flag_reason=None,
                key="late_yes",
            )
            if self.store.load_case(self.merchant_id, self.case.case_id).flag_reason == (
                "follow_through_silent"
            ):
                self.store.clear_flag(self.merchant_id, self.case.case_id)
            return {"recorded": state.value, "manager_told": True}
        return {"recorded": state.value, "note": "A claim. Only the timeline or manager closes."}

    async def _tool_close_case(self, action) -> dict:
        reason = (action.reason or "").strip()
        if not reason:
            raise ToolRefused("reason is required")
        if action.basis == "company_step":
            self.history = await self._read()
            sequences = {step.sequence for step in self.history.steps}
            if (
                action.step_sequence not in sequences
                or action.step_sequence <= self.case.opened_at_step
            ):
                raise ToolRefused(
                    "step_sequence must be a company step newer than the case opening"
                )
            closed_by, detail = "wasel:agent", f"company step {action.step_sequence}"
        elif action.basis == "manager":
            message = self._inbound(action.message_number)
            if self._participants()[message.thread_id].role != CoordinationRole.BRANCH_MANAGER:
                raise ToolRefused("Only the Branch Manager's message can close this way.")
            if not contains_exact(message.text, action.quote):
                raise ToolRefused("quote must be the manager's exact words")
            closed_by = self.store.load_thread(message.thread_id).recipient.recipient_reference
            detail = f"manager said: {action.quote.strip()}"
        else:
            raise ToolRefused("basis must be company_step or manager")
        self.store.close_case(
            self.merchant_id,
            self.case.case_id,
            closed_by=closed_by,
            reason=f"{reason} ({detail})",
            at=self.clock(),
        )
        self.finished = "closed"
        return {"closed": True}

    def _not_yet_asked(self) -> list[str]:
        """The merchant and everyone who held the parcel, among those with no question yet."""
        people = [("the merchant", self._contact(CoordinationRole.MERCHANT))]
        holders = {}
        for step in self.history.steps:
            if step.holder.kind == "person":
                holders[step.holder.reference] = step
        people += [
            (
                f"the person at holder_step {step.sequence}",
                self.history.holder_contact(step.sequence),
            )
            for step in holders.values()
        ]
        names = []
        for name, contact in people:
            thread = self.store.find_thread(contact) if contact else None
            if contact and (thread is None or not self._questions_asked(thread.thread_id)):
                names.append(name)
        return names

    def _check_everyone_asked_once(self) -> None:
        """One person's silence must not end the investigation before anyone else was asked."""
        if (
            not ASK_EVERYONE_FIRST
            or self.checked_everyone_asked
            or self.wake.reason != "case_opened"
        ):
            return
        self.checked_everyone_asked = True
        unasked = self._not_yet_asked()
        if unasked:
            raise ToolRefused(
                f"You have not asked {', '.join(unasked)}. If one person stays silent, the "
                "deadline ends the questions, so ask now anyone who might know something, in this "
                "wake. If someone truly cannot help, call wait again."
            )

    async def _tool_wait(self, action) -> dict:
        proposal = self._proposal()
        self._require_merchant_told(proposal)
        self._check_everyone_asked_once()
        if (
            self.wake.reason == f"reply_from_{CoordinationRole.BRANCH_MANAGER.value}"
            and proposal is not None
            and proposal.state == ProposalState.PENDING
            and not self.asked_about_decision
        ):
            # A decision that is not recorded does not exist, so check once before sleeping.
            self.asked_about_decision = True
            raise ToolRefused(
                "The manager just replied to a pending proposal. If that reply decides it, use "
                "record_decision now. If it does not, call wait again."
            )
        commitments = self.store.case_commitments(self.merchant_id, self.case.case_id)
        awaiting = [record for record in commitments if record.state == CommitmentState.AWAITING]
        replied = [r for r in awaiting if r.thread_id not in self._waiting_threads()]
        if replied and not self.asked_about_follow_through:
            self.asked_about_follow_through = True
            raise ToolRefused(
                "Someone asked to act on the decision has replied. If they said whether they will, "
                "use record_follow_through now. If not, ask them or call wait again."
            )
        if (
            proposal is not None
            and proposal.state in (ProposalState.APPROVED, ProposalState.CHANGED)
            and not self.asked_who_acts
            and not any(r.proposal_id == proposal.proposal_id for r in commitments)
        ):
            # Otherwise WASEL can never learn whether the decision will be applied (M32).
            self.asked_who_acts = True
            raise ToolRefused(
                "Nobody has been asked to act on this decision. If it needs someone to act, use "
                "tell_decision with asks_to_act true for them. If the decision does not name "
                "anyone, that is the current person holder; if no person holds it, ask the Branch "
                "Manager who will act. If truly nobody needs to act, call wait again."
            )
        for record in replied:
            # Their reply settled nothing, so keep waiting rather than losing track of them.
            self._schedule_silence(record.role, self.store.load_thread(record.thread_id))
        pending = self._waiting_threads()
        if (
            not pending
            and proposal is None
            and not self.store.load_case(self.merchant_id, self.case.case_id).flagged_at
        ):
            raise ToolRefused(
                "Nothing would wake this case. Ask someone, propose to the manager, or close it."
            )
        self.finished = "waiting"
        return {"waiting": True}

    def _require_merchant_told(self, proposal) -> None:
        """An approved or changed decision reaches the merchant before the agent sleeps (M10)."""
        if proposal is None or proposal.state not in (
            ProposalState.APPROVED,
            ProposalState.CHANGED,
        ):
            return
        contact = self._contact(CoordinationRole.MERCHANT)
        thread = self.store.find_thread(contact) if contact else None
        if thread is None:
            return
        key = f"decision:{proposal.proposal_id}:{thread.thread_id}"
        if self.store.outbound_by_key(thread.thread_id, key) is None:
            raise ToolRefused("The merchant has not been told the decision. Use tell_decision.")


async def tell_manager_follow_through(
    *, store, messenger, policy, case, history, record, speaker, said, flag_reason, key, clock
) -> None:
    """Fixed notice to the manager about whether someone will act on a decision (M33)."""
    if flag_reason is not None:
        store.flag_case(case.merchant_id, case.case_id, reason=flag_reason, at=clock())
    contact = policy.branch_manager_for(
        history.delivery_branch_id or history.current_step.branch_id
    )
    thread = store.find_thread(contact) if contact else None
    if thread is None:
        return
    lines = ["SIMULATED - no real delivery"] if policy.simulated else []
    lines += [
        f"WASEL update for order {case.company_order_number}",
        f"The {record.role.label} ({speaker}) {said}.",
    ]
    if flag_reason is not None:
        lines.append(
            "Please reply with what should happen next. WASEL has not arranged anyone else."
        )
    await messenger.send(
        thread.thread_id,
        ((case.merchant_id, case.case_id),),
        "\n".join(lines),
        dedupe_key=f"followthrough:{key}:{record.proposal_id}:{record.thread_id}",
    )


async def send_proposal(tools: CaseTools, proposal: CaseProposal, contact) -> dict:
    """Send a saved proposal once; also resumes one saved before a crash."""
    thread = tools.store.thread_for(contact, at=tools.clock())
    message = await tools._send(
        CoordinationRole.BRANCH_MANAGER, thread, proposal.text, f"proposal:{proposal.proposal_id}"
    )
    if message.state != OutboundState.SENT:
        tools.store.flag_case(
            tools.merchant_id, tools.case.case_id, reason="proposal_not_sent", at=tools.clock()
        )
        tools.finished = "flagged"
        return {"sent": False, "state": message.state, "flagged": "proposal_not_sent"}
    tools._schedule_silence(CoordinationRole.BRANCH_MANAGER, thread)
    tools.finished = "waiting"
    return {"sent": True, "waiting_for": "the Branch Manager"}
