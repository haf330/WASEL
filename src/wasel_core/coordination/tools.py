"""The agent's validated tools. The model chooses; these rules decide what actually happens.

The model names roles, never addresses, so it cannot widen who is contacted (M3, M4). Every
action cites stored material, quotes must be exact (M14), and the manager's decision must cite
the manager's own words (M10, M12). The company order is re-read before anything goes out, so a
staff change wins over an old plan (M13). A rule failure returns a refusal for the model to act on.
"""

import json
import re
from contextlib import nullcontext
from datetime import timedelta
from typing import Annotated, Literal

from pydantic import Field

from wasel_core import tracing
from wasel_core.conversation.topics import person_key
from wasel_core.coordination.contacts import holder_route
from wasel_core.coordination.messages import BANNER, SEPARATOR
from wasel_core.coordination.timing import (
    ScheduledContactDeferred,
    check_contact_hours,
    working_time,
)
from wasel_core.coordination.watching import is_cancellation, is_watching
from wasel_core.domain.coordination import (
    WAITING_KINDS,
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
    WakeReason,
    reply_from,
)
from wasel_core.domain.exceptions import AttributedStatement
from wasel_core.domain.logistics import CompanyOrderReadRequest, LogisticsReadStatus
from wasel_core.domain.order_references import names_order
from wasel_core.domain.records import Record
from wasel_core.geography.execution import DependencyFailure

ARABIC_LETTER = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")


def person_language(store, case, role, thread) -> str | None:
    """M212: the language of this person's latest words to us, or None before they wrote.
    A merchant's cancellation rejection counts as their words (the CRM reply)."""
    words = None
    if thread is not None:
        inbound = [
            m for m in store.thread_messages(thread.thread_id) if isinstance(m, InboundMessage)
        ]
        words = inbound[-1].text if inbound else None
    if words is None and role == CoordinationRole.MERCHANT:
        said = [
            c
            for c in store.case_claims(case.merchant_id, case.case_id)
            if c.role == CoordinationRole.MERCHANT
        ]
        words = said[-1].statement.text if said else None
    if words is None:
        return None
    return "Arabic" if ARABIC_LETTER.search(words) else "English"


# A manager's message this short can match ordinary wording, so it is not treated as a copy.
MIN_COPIED_TEXT = 15
MAX_CAUSES = 6
GREETING = re.compile(
    r"^\s*(?:(?:hi|hello|hey|good (?:morning|afternoon|evening))(?: there)?"
    r"|مرحب[اًا]?|مرحبًا|أهلاً|أهلا|اهلا|السلام عليكم)\s*[,،!.]?\s+",
    re.IGNORECASE,
)
FOLLOW_THROUGH_QUESTION = ("Will you do this? Please reply.", "هل ستقوم بذلك؟ الرجاء الرد.")


# M134: what models see as the wake reason; `order_changed` read as "order data changed" (R158).
MODEL_WAKE_NAMES = {
    WakeReason.ORDER_CHANGED: "new_company_step",
    # SV37: the agreed step's check time passed and the company record shows no update.
    WakeReason.AGREED_STEP_DUE: "agreed_step_due_no_company_update",
    WakeReason.DECIDED_STEP_DUE: "decided_step_due_no_company_update",
    WakeReason.SETBACK_AFTER_DECISION: "new_delay_after_decision",
    WakeReason.HANDED_BACK: "staff_handed_the_case_back",
    WakeReason.DECISION_RECORDED_BY_STAFF: "manager_decision_recorded_by_staff",
    WakeReason.CHECK_NOW: "staff_asked_for_a_check",
}
# Staff actions step 2: a message staff sent from the case page; its key starts with this.
STAFF_KEY = "staff:"
# Statuses that never show an agreed or decided step happened.
NOT_COMPLETION = ("Delayed", "Delay", "Request Cancel")


class ToolRefused(Exception):
    """A rule refused the action. The text goes back to the model, never to a person."""


Thinking = Annotated[str, Field(max_length=300)]


class AgentAction(Record):
    """One step the model proposes. Only the fields its tool needs are read."""

    thought: str = Field(max_length=800)
    tool: Literal[
        "read_order",
        "read_order_details",
        "read_earlier_cases",
        "update_theory",
        "propose_to_manager",
        "record_decision",
        "tell_decision",
        "record_follow_through",
        "close_case",
        "wait",
    ]
    role: CoordinationRole | None = None
    established: tuple[Thinking, ...] | None = None
    cause_tests: tuple[Thinking, ...] | None = None
    does_not_fit: tuple[Thinking, ...] | None = None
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


def check_outgoing(store, case, role, text):
    """Case-scoped text checks, also used for staff reminders. NC7 (owner, 2026-11-19): a
    message no longer has to name its order; the label does that on the person's first message
    about the case, and on every message while they have several open cases."""
    for number in store.order_numbers_except(case.company_order_number):
        if names_order(text, number):
            raise ToolRefused("The text names another order. Refer only to this order.")
    if role == CoordinationRole.BRANCH_MANAGER:
        return
    participants = {p.thread_id: p for p in store.participants(case.merchant_id, case.case_id)}
    for message in store.case_messages(case.merchant_id, case.case_id):
        if (
            isinstance(message, InboundMessage)
            and participants[message.thread_id].role == CoordinationRole.BRANCH_MANAGER
            and len(message.text.strip()) >= MIN_COPIED_TEXT
            and message.text.strip() in text
        ):
            raise ToolRefused("The text copies the manager's message. Do not share it.")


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
        self.model_context = None

    # Experiment (2026-11-25): WASEL's saved-order reader; None keeps it off. With
    # `saved_order_at_start` it is also in the agent's opening view, not only in a details read.
    saved_orders = None
    saved_order_at_start = False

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

    def _decision_watch(self) -> dict | None:
        """M131: the step a promised decision is watched from, and the last step already read."""
        proposal = self._proposal()
        if proposal is None:
            return None
        started, seen = None, None
        for event in self.store.case_trace(self.merchant_id, self.case.case_id):
            if event.data.get("proposal_id") != str(proposal.proposal_id):
                continue
            if event.kind == "decision_watch_started":
                started = event.data["step_sequence"]
                seen = started
            elif event.kind == "decision_watch_seen" and started is not None:
                seen = max(seen, event.data["step_sequence"])
        if started is None:
            return None
        return {"proposal_id": str(proposal.proposal_id), "from_step": started, "seen": seen}

    def _waiting_threads(self) -> set:
        return {
            deadline.thread_id
            for deadline in self.store.case_deadlines(self.merchant_id, self.case.case_id)
            if deadline.state == DeadlineState.PENDING and deadline.kind in WAITING_KINDS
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
        confirmed: dict = {}
        for message in self._messages():
            if isinstance(message, InboundMessage):
                asked.pop(message.thread_id, None)
                continue
            if message.thread_id not in confirmed:
                confirmed[message.thread_id] = self.store.staff_confirmed(message.thread_id)
            # G7: a message staff resent or marked as sent counts as the one it stands for.
            key = confirmed[message.thread_id].get(message.message_id, message.dedupe_key)
            sent = message.state == OutboundState.SENT
            if (sent or message.message_id in confirmed[message.thread_id]) and key.startswith(
                "wake:"
            ):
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

    def _language_of(self, role, thread) -> str | None:
        return person_language(self.store, self.case, role, thread)

    def holder_route(self, holder_step=None):
        return holder_route(self.history, self.policy, holder_step)

    def holder_target(self, role, holder_step=None):
        """Resolve the current holder alias to a fact contact, without changing report routing."""
        if (
            role == CoordinationRole.PARCEL_HOLDER
            and (holder_step is None or self.history.current_step.sequence == holder_step)
            and self.history.current_step.holder.kind in ("branch", "virtual")
        ):
            route = self.holder_route(holder_step)
            return route.role or role, route.step_sequence
        return role, holder_step

    def _contact(self, role: CoordinationRole, holder_step: int | None = None):
        if role == CoordinationRole.PARCEL_HOLDER:
            # Explicit older person steps remain reachable; the default follows current custody.
            return self.holder_route(holder_step).contact
        if role == CoordinationRole.BRANCH_STAFF:
            route = self.holder_route(holder_step)
            return route.contact if route.role == role else None
        if role == CoordinationRole.BRANCH_MANAGER:
            branch = (
                self.history.current_step.branch_id if holder_step is not None else self._branch()
            )
            if holder_step is not None and holder_step != self.history.current_step.sequence:
                return None
            return self.policy.branch_manager_for(branch)
        for participant in self._participants().values():
            if participant.role == CoordinationRole.MERCHANT:
                return self.store.load_thread(participant.thread_id).recipient
        # M90: company-provided optional contact, never synthesized from the merchant ID.
        return self.history.merchant_contact if not is_cancellation(self.store, self.case) else None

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
            "language_known": self._language_of(role, thread) is not None,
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
        if current.kind in ("branch", "virtual"):
            route = self.holder_route()
            people["branch_holder_contact"] = {
                "role": route.role.value if route.role else None,
                "holder_step": route.step_sequence,
                "branch_id": self.history.current_step.branch_id,
                **self._person_view(route.contact, route.role),
            }
            if route.role == CoordinationRole.BRANCH_STAFF and route.contact is not None:
                people["branch_staff"] = self._person_view(route.contact, route.role)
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
                if message.dedupe_key.startswith(STAFF_KEY):
                    entry["sent_by"] = "staff"  # staff wrote it, not WASEL's agent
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
            "wake": {"reason": MODEL_WAKE_NAMES.get(self.wake.reason, self.wake.reason)},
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
                **(
                    {"decision_source": f"said by phone, recorded by {proposal.recorded_by}"}
                    if proposal.heard_by_phone
                    else {}
                ),
            },
            **self._staff_notes(),
        }

    def _staff_notes(self) -> dict:
        """Staff actions plan (owner, 2026-11-22): what staff wrote when handing the case back,
        attributed to the typed name. Their claim, not a fact. Absent when there is none."""
        notes = [
            {"by": e.data.get("by"), "said": e.data["note"], "at": e.recorded_at.isoformat()}
            for e in self.store.case_trace(self.merchant_id, self.case.case_id)
            if e.kind == "staff_handed_back" and e.data.get("note")
        ]
        if not notes:
            return {}
        return {
            "staff_notes": {
                "what_these_are": "What staff said when handing the case back: their account, "
                "not a checked fact.",
                "notes": notes,
            }
        }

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

    def _display(self, reference) -> str:
        """A person's name from the company steps, or their reference if it holds none."""
        for contact in self.history.holder_contacts:
            if contact.recipient.recipient_reference == reference:
                for step in self.history.steps:
                    if step.holder.reference == contact.reference and step.holder.display_name:
                        return step.holder.display_name
        return reference

    def _check_outgoing(self, role: CoordinationRole, text: str) -> None:
        check_outgoing(self.store, self.case, role, text)

    @staticmethod
    def _without_greeting(text: str) -> str:
        """R172: when code opens the message with WASEL's greeting, a greeting at the start of
        the written text would greet twice; it is dropped."""
        found = GREETING.match(text or "")
        if not found or not text[found.end() :].strip():
            return text
        rest = text[found.end() :].lstrip()
        return rest[:1].upper() + rest[1:]

    def _compose(self, role, thread, text, arabic_text=None, *, before=None, after=None) -> str:
        """The message as sent. `before` and `after` are fixed (English, Arabic) parts, such as
        the details check or the follow-through question. A known language gets one block in
        the language of `text`; otherwise English and Arabic are two blocks (NC12)."""
        text = (text or "").strip()
        if not text:
            raise ToolRefused("text is required")
        if before:
            text = self._without_greeting(text)
            arabic_text = self._without_greeting(arabic_text) if arabic_text else arabic_text
        language = self._language_of(role, thread)
        if language is not None:
            if language == "Arabic" and not ARABIC_LETTER.search(text):
                raise ToolRefused("This person writes in Arabic: write `text` in Arabic.")
            side = 1 if ARABIC_LETTER.search(text) else 0
            parts = [before and before[side], text, after and after[side]]
            text = "\n\n".join(p for p in parts if p)
        else:
            arabic = (arabic_text or "").strip()
            if not ARABIC_LETTER.search(arabic):
                raise ToolRefused(
                    "This person's language is unknown: text must be English and arabic_text the "
                    "same message in Arabic."
                )
            english = "\n\n".join(p for p in (before and before[0], text, after and after[0]) if p)
            arabic = "\n\n".join(p for p in (before and before[1], arabic, after and after[1]) if p)
            text = english + SEPARATOR + arabic
        if self.policy.simulated:
            text = f"{BANNER}\n{text}"
        return text

    def _compose_fixed(self, thread, pair) -> str:
        """A fixed (English, Arabic) message on its own: the person's language once they have
        written to us, otherwise both blocks."""
        inbound = [
            m for m in self.store.thread_messages(thread.thread_id) if isinstance(m, InboundMessage)
        ]
        if inbound:
            text = pair[1] if ARABIC_LETTER.search(inbound[-1].text) else pair[0]
        else:
            text = pair[0] + SEPARATOR + pair[1]
        if self.policy.simulated:
            text = f"{BANNER}\n{text}"
        return text

    async def _send(self, role, thread, text, dedupe_key, follow_up=None) -> OutboundMessage:
        self.store.add_participant(
            self.merchant_id, self.case.case_id, thread.thread_id, role, at=self.clock()
        )
        message = await self.messenger.send(
            thread.thread_id,
            ((self.merchant_id, self.case.case_id),),
            text,
            dedupe_key=dedupe_key,
            follow_up=follow_up,
        )
        self.trace("message", role=role, message_id=str(message.message_id), state=message.state)
        return message

    def _schedule_silence(self, role, thread) -> None:
        schedule_silence(
            self.store,
            self.policy,
            self.merchant_id,
            self.case.case_id,
            role,
            thread.thread_id,
            self.clock(),
        )

    async def dispatch(self, action: AgentAction) -> dict:
        tool = getattr(self, f"_tool_{action.tool}")
        # Tracing 2e: each tool use is a step; a rule refusing it is a refusal, not a fault.
        with tracing.step(f"tool:{action.tool}", layer="agent", tool=action.tool) as span:
            try:
                return await tool(action)
            except ToolRefused as refusal:
                tracing.refused(span, str(refusal), raw="ToolRefused")
                raise

    async def _tool_read_order(self, action) -> dict:
        self.history = await self._read()
        return self._order_view()

    async def record_differences(self) -> dict:
        """M216: the company's current order against what the merchant first submitted, read by
        code for the report. Empty when nothing differs or nothing was submitted."""
        details = await self._details()
        if details is None or details.originally_submitted is None:
            return {}
        current = details.current.model_dump(exclude_none=True)
        original = details.originally_submitted.model_dump(exclude_none=True)
        return {
            key: {"company_now": current.get(key), "merchant_submitted": original.get(key)}
            for key in sorted(set(current) | set(original))
            if current.get(key) != original.get(key)
        }

    async def _tool_read_order_details(self, action) -> dict:
        details = await self._details()
        if details is None:
            result = {"found": False, "note": "The company holds no details for this order."}
            return self._with_saved_order(result, {})
        current = details.current.model_dump(exclude_none=True)
        result = {"found": True, "current": current, "originally_submitted": None}
        submitted = details.originally_submitted
        if submitted is None:
            self._note_evidence(
                "company_record", "The company holds no originally submitted order."
            )
            return self._with_saved_order(result, current)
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
        return self._with_saved_order(result, current)

    def _with_saved_order(self, result: dict, current: dict) -> dict:
        """Experiment (2026-11-25, off unless a reader is set): WASEL's own saved order beside
        the company record. It is what the merchant confirmed to WASEL at intake, not proof:
        intake can be wrong and things can change after it."""
        if self.saved_orders is None:
            return result
        section = self.saved_order_section(current)
        result["wasel_saved_order"] = section
        for key, values in (section or {}).get("differences_from_company_now", {}).items():
            self._note_evidence(
                "saved_order",
                f"The company's current {key} is {values['company_now']}, but WASEL's saved "
                f"order has {values['wasel_saved']}.",
            )
        return result

    def saved_order_section(self, current: dict) -> dict | None:
        """The saved order and its differences from `current`; None when there is none."""
        saved = self.saved_orders.saved_order(self.merchant_id, self.case.company_order_number)
        if not saved:
            return None
        differences = {
            key: {"company_now": current.get(key), "wasel_saved": value}
            for key, value in sorted(saved.items())
            if key in current and current.get(key) != value
        }
        return {
            "what_it_is": (
                "What the merchant confirmed to WASEL when the order was taken. It is not proof: "
                "WASEL's intake can be wrong, and people can change things after it."
            ),
            "values": saved,
            "differences_from_company_now": differences,
        }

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

    def _replies_owed(self) -> bool:
        """True while someone still owes an answer that could change the conclusion."""
        try:
            self._require_replies_in()
        except ToolRefused:
            return True
        return False

    def _require_replies_in(self) -> None:
        """Answers still coming could change the conclusion; only the deadline ends the wait."""
        if self.wake.reason == WakeReason.NO_ANSWER:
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

    def _inbound(self, number: int | None) -> InboundMessage:
        messages = self._messages()
        if number is None or not 1 <= number <= len(messages):
            raise ToolRefused("message_number is not a message in this case")
        message = messages[number - 1]
        if not isinstance(message, InboundMessage):
            raise ToolRefused("That message was sent by WASEL, not by a person.")
        return message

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
        if self.checked_conclusion:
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
        if (not numbers and is_cancellation(self.store, self.case)) or any(
            not 1 <= number <= len(claims) for number in numbers
        ):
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
        check_contact_hours(self.clock())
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
        try:
            return await send_proposal(self, proposal, contact)
        except ScheduledContactDeferred:
            self.store.discard_unsent_proposal(self.merchant_id, proposal)
            raise

    def _render(
        self, what, solution, claims, conflicts, unknowns, checked, undetermined=None
    ) -> str:
        """Fixed English sections (M22, M45); code writes the facts, attributions and theory."""
        raise NotImplementedError  # the case agent renders its own report

    async def _tool_record_decision(self, action) -> dict:
        proposal = self._proposal()
        if proposal is None or proposal.state != ProposalState.PENDING:
            raise ToolRefused("No proposal is waiting for a decision.")
        if action.decision is None:
            raise ToolRefused("decision is required")
        message = self._inbound(action.message_number)
        participant = self._participants()[message.thread_id]
        if participant.role != CoordinationRole.BRANCH_MANAGER or self.store.load_thread(
            message.thread_id
        ).recipient != self._contact(CoordinationRole.BRANCH_MANAGER):
            raise ToolRefused("Only the report's Branch Manager decides.")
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

    def record_decision_after_task(self, message_number, quote, decision) -> CaseProposal:
        """M148: save the manager's decision given after a task as its own decided record, so
        everything that reads the latest record reads the decision, not the task."""
        proposal = self._proposal()
        if proposal is None or proposal.state != ProposalState.DECLINED:
            raise ToolRefused("No report was set aside for a manager task.")
        message = self._inbound(message_number)
        if self._participants()[
            message.thread_id
        ].role != CoordinationRole.BRANCH_MANAGER or self.store.load_thread(
            message.thread_id
        ).recipient != self._contact(CoordinationRole.BRANCH_MANAGER):
            raise ToolRefused("Only the report's Branch Manager decides.")
        if message.received_at < proposal.decided_at:
            raise ToolRefused("That message came before the task.")
        if not contains_exact(message.text, quote):
            raise ToolRefused("quote must be the manager's exact deciding words")
        state = {
            "approve": ProposalState.APPROVED,
            "change": ProposalState.CHANGED,
            "decline": ProposalState.DECLINED,
        }[decision]
        decided = self.store.decide_after_task(
            self.merchant_id,
            proposal.proposal_id,
            state=state,
            decided_by=self.store.load_thread(message.thread_id).recipient.recipient_reference,
            decision_message_id=message.message_id,
            decision_words=quote.strip(),
            decided_at_step=self.history.current_step.sequence,
            at=self.clock(),
        )
        self.store.cancel_deadlines(
            self.merchant_id, self.case.case_id, at=self.clock(), thread_id=message.thread_id
        )
        self.store.clear_flag(self.merchant_id, self.case.case_id)
        return decided

    async def _tool_tell_decision(self, action) -> dict:
        proposal = self._proposal()
        if proposal is None or proposal.state not in (
            ProposalState.APPROVED,
            ProposalState.CHANGED,
        ):
            raise ToolRefused("Nothing was approved. There is no decision to tell.")
        role = action.role
        if role not in (
            CoordinationRole.MERCHANT,
            CoordinationRole.PARCEL_HOLDER,
            CoordinationRole.BRANCH_STAFF,
        ):
            raise ToolRefused("A decision is told to the merchant, parcel_holder or branch_staff.")
        if role == CoordinationRole.BRANCH_STAFF and action.asks_to_act:
            raise ToolRefused("Branch staff provide facts only; do not assign them execution.")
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
        after = FOLLOW_THROUGH_QUESTION if action.asks_to_act else None
        text = self._compose(role, thread, action.text, action.arabic_text, after=after)
        self._check_outgoing(role, text)
        person_locks = getattr(self.messenger, "person_locks", None)
        lock_ctx = (
            person_locks.hold(person_key(thread.recipient))
            if person_locks is not None
            else nullcontext()
        )
        follow_up = follow_up_plan(
            role,
            silence=bool(action.asks_to_act),
            commitment=str(proposal.proposal_id) if action.asks_to_act else None,
        )
        with lock_ctx:
            message = await self._send(role, thread, text, key, follow_up)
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
                said=f'replied that they won\'t be doing what you decided: "{quote}"',
                flag_reason="follow_through_refused",
                key="refused",
            )
            return {"recorded": state.value, "manager_told": True}
        if record.state == CommitmentState.NO_ANSWER:
            await tell_manager_follow_through(
                **common,
                said=f'now says they will do what you decided: "{quote}"',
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
            current = self.store.load_case(self.merchant_id, self.case.case_id)
            if (
                not is_cancellation(self.store, self.case)
                and current.delay_report_required
                and self._proposal() is None
            ):
                raise ToolRefused("This delay must report to the Branch Manager before closing.")
            self.history = await self._read()
            if not is_cancellation(self.store, self.case) and not self._decision_made():
                watch = current.delay_watch
                step = next(
                    (s for s in self.history.steps if s.sequence == action.step_sequence), None
                )
                if (
                    watch is None
                    or step is None
                    or step.sequence <= watch.agreed_at_step
                    or step.status in NOT_COMPLETION
                ):
                    raise ToolRefused(
                        "Delay closure needs a newer company step showing "
                        "the agreed next step happened."
                    )
            watch = self._decision_watch()
            if watch is not None:
                step = next(
                    (s for s in self.history.steps if s.sequence == action.step_sequence), None
                )
                if (
                    step is None
                    or step.sequence <= watch["from_step"]
                    or step.status in (NOT_COMPLETION)
                ):
                    raise ToolRefused(
                        "A watched decision closes only on a newer company step showing it "
                        "happened."
                    )
            sequences = {step.sequence for step in self.history.steps}
            if (
                action.step_sequence not in sequences
                or action.step_sequence <= self.case.opened_at_step
            ):
                raise ToolRefused(
                    "step_sequence must be a company step newer than the case opening"
                )
            closed_by, detail = "wasel:agent", f"company step {action.step_sequence}"
        elif action.basis == "manager" and action.message_number is None and self._phone_decision():
            # M155: the manager decided by phone; staff typed the words they heard.
            proposal = self._proposal()
            closed_by = f"staff:{proposal.recorded_by}"
            detail = (
                f"manager said by phone, recorded by {proposal.recorded_by}: "
                f"{proposal.decision_words}"
            )
        elif action.basis == "manager":
            message = self._inbound(action.message_number)
            if self._participants()[
                message.thread_id
            ].role != CoordinationRole.BRANCH_MANAGER or self.store.load_thread(
                message.thread_id
            ).recipient != self._contact(CoordinationRole.BRANCH_MANAGER):
                raise ToolRefused("Only the report's Branch Manager can close this way.")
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

    def _phone_decision(self) -> bool:
        proposal = self._proposal()
        return (
            proposal is not None
            and proposal.heard_by_phone
            and proposal.state != ProposalState.PENDING
        )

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
            not is_cancellation(self.store, self.case)
            or self.checked_everyone_asked
            or self.wake.reason != WakeReason.CASE_OPENED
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

    def _report_manager_replied(self, proposal) -> bool:
        for message in reversed(self._messages()):
            if (
                isinstance(message, InboundMessage)
                and self._participants()[message.thread_id].role == CoordinationRole.BRANCH_MANAGER
            ):
                return (
                    self.store.load_thread(message.thread_id).recipient
                    == self._contact(CoordinationRole.BRANCH_MANAGER)
                    and message.received_at >= proposal.created_at
                )
        return False

    async def _tool_wait(self, action) -> dict:
        proposal = self._proposal()
        if is_watching(self.store, self.case):
            self.finished = "watching"
            return {"watching": True}
        current = self.store.load_case(self.merchant_id, self.case.case_id)
        if (
            not is_cancellation(self.store, self.case)
            and current.delay_report_required
            and proposal is None
            and not self._replies_owed()  # M129: the report waits for an owed reply
        ):
            raise ToolRefused(
                "This delay must report to the Branch Manager: " + current.delay_report_required
            )
        self._require_merchant_told(proposal)
        self._check_everyone_asked_once()
        if (
            self.wake.reason == reply_from(CoordinationRole.BRANCH_MANAGER)
            and proposal is not None
            and proposal.state == ProposalState.PENDING
            and self._report_manager_replied(proposal)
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
            # M149 (R198): a watched decision is followed through the company record (M147).
            and self._decision_watch() is None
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


FOLLOW_THROUGH_NAMES = {"parcel_holder": "driver", "branch_staff": "branch staff"}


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
    lines = [BANNER] if policy.simulated else []
    lines += [
        f"WASEL update for order {case.company_order_number}",
        # R194: everyday words for the person, never their contact reference.
        f"The {FOLLOW_THROUGH_NAMES.get(record.role.value, record.role.label)} {said}",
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


async def tell_manager_decision_update(
    *, store, messenger, policy, case, history, text, key, flag_reason, clock
) -> None:
    """Fixed notice to the manager while a decision is watched (M131). No model call."""
    if flag_reason is not None:
        store.flag_case(case.merchant_id, case.case_id, reason=flag_reason, at=clock())
    contact = policy.branch_manager_for(
        history.delivery_branch_id or history.current_step.branch_id
    )
    thread = store.find_thread(contact) if contact else None
    if thread is None:
        return
    lines = [BANNER] if policy.simulated else []
    lines += [f"WASEL update for order {case.company_order_number}", text]
    if flag_reason is not None:
        lines.append(
            "Please reply with what should happen next. WASEL has not arranged anyone else."
        )
    await messenger.send(
        thread.thread_id,
        ((case.merchant_id, case.case_id),),
        "\n".join(lines),
        dedupe_key=f"decision-watch:{key}:{case.case_id}",
    )


async def send_proposal(tools: CaseTools, proposal: CaseProposal, contact) -> dict:
    """Send a saved proposal once; also resumes one saved before a crash."""
    thread = tools.store.thread_for(contact, at=tools.clock())
    message = await tools._send(
        CoordinationRole.BRANCH_MANAGER,
        thread,
        proposal.text,
        f"proposal:{proposal.proposal_id}",
        follow_up_plan(CoordinationRole.BRANCH_MANAGER, silence=True),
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


def follow_up_plan(role, *, silence, commitment=None, records=()) -> str:
    """G7: what starts once the person has a message, saved with its claim. `records` are the
    agent's own trace entries ({"kind", "data"}) a confirmed send adds."""
    return json.dumps(
        {
            "role": role.value,
            "silence": silence,
            "commitment": commitment,
            "records": list(records),
        },
        ensure_ascii=False,
    )


def schedule_silence(store, policy, merchant_id, case_id, role, thread_id, now, *, restart=False):
    """The reminder, then the final silence deadline, for someone just asked (M27). `restart`
    replaces pending ones, so both count from `now`."""
    timings = policy.coordination_timings
    awaiting = any(
        record.thread_id == thread_id and record.state == CommitmentState.AWAITING
        for record in store.case_commitments(merchant_id, case_id)
    )
    if awaiting:
        final = (DeadlineKind.FOLLOW_THROUGH_SILENT, timings.silence_hours)
    elif role == CoordinationRole.BRANCH_MANAGER and store.case_proposals(merchant_id, case_id):
        final = (DeadlineKind.MANAGER_FLAG, timings.manager_flag_hours)
    else:
        final = (DeadlineKind.PROPOSE_WITHOUT_ANSWER, timings.silence_hours)
    for kind, hours in ((DeadlineKind.REMINDER, timings.reminder_hours), final):
        store.schedule_deadline(
            merchant_id,
            CaseDeadline(
                case_id=case_id,
                kind=kind,
                thread_id=thread_id,
                # M142: nothing timed goes out at night.
                due_at=working_time(now + timedelta(hours=hours), timings),
                created_at=now,
            ),
            replace_pending=restart,
        )
