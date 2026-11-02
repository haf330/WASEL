"""The agent's validated tools. The model chooses; these rules decide what actually happens.

The model names roles, never addresses, so it cannot widen who is contacted (M3, M4). Every
action cites stored material, quotes must be exact (M14), and the manager's decision must cite
the manager's own words (M10, M12). The company order is re-read before anything goes out, so a
staff change wins over an old plan (M13). A rule failure returns a refusal for the model to act on.
"""

import re
from datetime import timedelta
from typing import Literal

from pydantic import Field

from wasel_core.domain.coordination import (
    CaseClaim,
    CaseDeadline,
    CaseProposal,
    CoordinationRole,
    DeadlineKind,
    DeadlineState,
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


class ToolRefused(Exception):
    """A rule refused the action. The text goes back to the model, never to a person."""


class AgentAction(Record):
    """One step the model proposes. Only the fields its tool needs are read."""

    thought: str = Field(max_length=800)
    tool: Literal[
        "read_case",
        "read_order",
        "message_person",
        "save_claim",
        "propose_to_manager",
        "record_decision",
        "tell_decision",
        "close_case",
        "wait",
    ]
    role: CoordinationRole | None = None
    text: str | None = Field(default=None, max_length=1500)
    arabic_text: str | None = Field(default=None, max_length=1500)
    message_number: int | None = None
    quote: str | None = Field(default=None, max_length=800)
    what_happened: str | None = Field(default=None, max_length=1500)
    proposed_solution: str | None = Field(default=None, max_length=800)
    claim_numbers: tuple[int, ...] | None = None
    conflicts: tuple[str, ...] | None = None
    unknowns: tuple[str, ...] | None = None
    decision: Literal["approve", "change", "decline"] | None = None
    basis: Literal["company_step", "manager"] | None = None
    step_sequence: int | None = None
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
        self.messaged: set[CoordinationRole] = set()
        # Set when the wake should end: waiting, closed or flagged.
        self.finished: str | None = None
        self.asked_about_decision = False

    # What the model sees

    def _participants(self):
        return {
            p.thread_id: p for p in self.store.participants(self.merchant_id, self.case.case_id)
        }

    def _messages(self):
        return self.store.case_messages(self.merchant_id, self.case.case_id)

    def _claims(self):
        return self.store.case_claims(self.merchant_id, self.case.case_id)

    def _proposal(self) -> CaseProposal | None:
        proposals = self.store.case_proposals(self.merchant_id, self.case.case_id)
        return proposals[-1] if proposals else None

    def _waiting_threads(self) -> set:
        waiting_kinds = (
            DeadlineKind.REMINDER,
            DeadlineKind.PROPOSE_WITHOUT_ANSWER,
            DeadlineKind.MANAGER_FLAG,
        )
        return {
            deadline.thread_id
            for deadline in self.store.case_deadlines(self.merchant_id, self.case.case_id)
            if deadline.state == DeadlineState.PENDING and deadline.kind in waiting_kinds
        }

    def _unanswered_roles(self) -> list[CoordinationRole]:
        """People who were asked something and have not replied since."""
        participants = self._participants()
        asked: dict = {}
        for message in self._messages():
            if isinstance(message, InboundMessage):
                asked.pop(message.thread_id, None)
            elif message.state == OutboundState.SENT and message.dedupe_key.startswith("wake:"):
                asked[message.thread_id] = True
        return [participants[thread].role for thread in asked if thread in participants]

    def _language_known(self, thread_id) -> bool:
        return any(
            isinstance(message, InboundMessage) for message in self.store.thread_messages(thread_id)
        )

    def _contact(self, role: CoordinationRole):
        if role == CoordinationRole.DRIVER:
            return self.history.latest_driver_contact
        if role == CoordinationRole.BRANCH_MANAGER:
            return self.policy.branch_manager_for(self._branch())
        for participant in self._participants().values():
            if participant.role == CoordinationRole.MERCHANT:
                return self.store.load_thread(participant.thread_id).recipient
        return None

    def _branch(self):
        return self.history.delivery_branch_id or self.history.current_step.branch_id

    def _people(self) -> dict:
        participants = self._participants()
        waiting = self._waiting_threads()
        people = {}
        for role in CoordinationRole:
            contact = self._contact(role)
            thread = self.store.find_thread(contact) if contact else None
            joined = thread is not None and thread.thread_id in participants
            people[role.value] = {
                "can_be_contacted": contact is not None,
                # The merchant's reply through the CRM already shows their language.
                "language_known": role == CoordinationRole.MERCHANT
                or (thread is not None and self._language_known(thread.thread_id)),
                "waiting_for_their_reply": joined and thread.thread_id in waiting,
            }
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
                entry = {"from": role, "at": message.received_at, "text": message.text}
            else:
                entry = {
                    "to": role,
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
            "not_yet_answered_by": self._unanswered_roles(),
            "messages": messages,
            "claims": claims,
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

    def _schedule_silence(self, role, thread) -> None:
        timings = self.policy.coordination_timings
        now = self.clock()
        final = (
            (DeadlineKind.MANAGER_FLAG, timings.manager_flag_hours)
            if role == CoordinationRole.BRANCH_MANAGER
            else (DeadlineKind.PROPOSE_WITHOUT_ANSWER, timings.silence_hours)
        )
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

    async def _tool_message_person(self, action) -> dict:
        role = action.role
        if role is None:
            raise ToolRefused("role is required")
        contact = self._contact(role)
        if contact is None:
            raise ToolRefused(f"No contact for {role.value}. Choose another person or propose.")
        if role in self.messaged:
            raise ToolRefused("One message per person per wake. Combine your questions.")
        thread = self.store.thread_for(contact, at=self.clock())
        if thread.thread_id in self._waiting_threads():
            raise ToolRefused(
                f"Still waiting for {role.value}'s reply; a reminder is set. Do not ask again."
            )
        key = f"wake:{self.wake.reference}:{role.value}"
        if self.store.outbound_by_key(thread.thread_id, key) is not None:
            raise ToolRefused("Already sent to this person for this wake.")
        await self._require_unchanged()
        text = self._compose(role, thread, action)
        self._check_outgoing(role, text)
        if any(
            isinstance(sent, OutboundMessage) and sent.request.text == text
            for sent in self.store.thread_messages(thread.thread_id)
        ):
            raise ToolRefused("You already sent this person these exact words. Do not repeat them.")
        message = await self._send(role, thread, text, key)
        self.messaged.add(role)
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

    def _new_evidence_since(self, proposal: CaseProposal) -> bool:
        if self.history.current_step.sequence > proposal.decided_at_step:
            return True
        return any(
            isinstance(message, InboundMessage)
            and message.received_at >= proposal.decided_at
            and message.message_id != proposal.decision_message_id
            for message in self._messages()
        )

    async def _tool_propose_to_manager(self, action) -> dict:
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
        claims = self._claims()
        numbers = action.claim_numbers or ()
        if not numbers or any(not 1 <= number <= len(claims) for number in numbers):
            raise ToolRefused("claim_numbers must cite at least one saved claim")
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
        unknowns += [f"No answer from the {role.value}." for role in self._unanswered_roles()]
        text = self._render(what, solution, cited, action.conflicts or (), unknowns)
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

    def _render(self, what, solution, claims, conflicts, unknowns) -> str:
        """Fixed English sections (M22); code writes the company facts and the attributions."""
        current = self.history.current_step
        lines = ["SIMULATED - no real delivery"] if self.policy.simulated else []
        lines += [
            f"WASEL proposal for order {self.case.company_order_number}",
            f"Case: {self.case.case_id}",
            f"Why: {self.case.trigger.value.replace('_', ' ')}",
            "",
            "Company record, latest step:",
            f"- {current.status}, holder {current.holder.reference or current.holder.kind}"
            + (f", reason: {current.reason}" if current.reason else ""),
            "",
            "What happened:",
            what,
            "",
            "Who said what (statements, not verified):",
            *(
                f"- {claim.role.value} ({claim.statement.actor_reference}): "
                f'"{claim.statement.text}" [{claim.statement.source_reference}]'
                for claim in claims
            ),
            "",
            "Conflicts:",
            *([f"- {item}" for item in conflicts] or ["- None recorded."]),
            "",
            "Unknown:",
            *([f"- {item}" for item in unknowns] or ["- Nothing recorded."]),
            "",
            "Proposed solution:",
            solution,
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
        if role not in (CoordinationRole.MERCHANT, CoordinationRole.DRIVER):
            raise ToolRefused("A decision is told to the merchant or the driver.")
        contact = self._contact(role)
        if contact is None:
            raise ToolRefused(f"No contact for {role.value}.")
        thread = self.store.thread_for(contact, at=self.clock())
        key = f"decision:{proposal.proposal_id}:{role.value}"
        if self.store.outbound_by_key(thread.thread_id, key) is not None:
            raise ToolRefused(f"The {role.value} was already told this decision.")
        await self._require_unchanged()
        text = self._compose(role, thread, action)
        self._check_outgoing(role, text)
        message = await self._send(role, thread, text, key)
        return {"sent": message.state == OutboundState.SENT, "state": message.state}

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

    async def _tool_wait(self, action) -> dict:
        proposal = self._proposal()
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
        self._require_merchant_told(proposal)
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
        key = f"decision:{proposal.proposal_id}:{CoordinationRole.MERCHANT.value}"
        if thread and self.store.outbound_by_key(thread.thread_id, key) is None:
            raise ToolRefused("The merchant has not been told the decision. Use tell_decision.")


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
