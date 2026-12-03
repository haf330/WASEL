"""The case investigator's base: confirmations, sending, reminders, and everything after the report.

The investigating agent in `agent.py` builds on this. Moved from the workspace experiments (split
and open designs, owner 2026-11-14); only what the agent uses is kept. Role limits and playbook are
drafts, not company rules (T009).
"""

import json
import re
import unicodedata
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from wasel_core import tracing
from wasel_core.conversation.topics import person_key
from wasel_core.coordination.agent import CaseAgentBase, CaseCoordinator, WakeOutcome
from wasel_core.coordination.investigation.plan_authority import (
    agreed_delivery_time,
    delivery_window,
    earlier_plan_reply,
)
from wasel_core.coordination.messages import BANNER, SEPARATOR
from wasel_core.coordination.timing import (
    BEIRUT,
    NOW_TOLERANCE,
    check_time,
    local_now,
    read_local,
)
from wasel_core.coordination.tools import (
    ARABIC_LETTER,
    NOT_COMPLETION,
    AgentAction,
    CaseTools,
    ToolRefused,
    check_outgoing,
    follow_up_plan,
    person_language,
    tell_manager_decision_update,
)
from wasel_core.coordination.watching import cancellation_opening, is_cancellation
from wasel_core.domain.coordination import (
    CaseDeadline,
    CommitmentState,
    CoordinationRole,
    DeadlineKind,
    DeadlineState,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    ProposalState,
    WakeReason,
    reply_from,
)
from wasel_core.domain.records import Record, Text
from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_core.memory.errors import MemoryConflict

HERE = Path(__file__).parent
# What each role may do, a draft (owner); company facts stay under T009.
_ROLES = json.loads((HERE / "roles.json").read_text(encoding="utf-8"))
ALL_ROLE_LIMITS = _ROLES["limits"]
ROLE_LIMITS = {role: limits for role, limits in ALL_ROLE_LIMITS.items() if role != "branch_staff"}
# M94: on a rejected cancellation staff hold the parcel but did not see the attempt.
CANCELLATION_ROLE_LIMITS = {
    **ALL_ROLE_LIMITS,
    "branch_staff": {
        "can": ALL_ROLE_LIMITS["branch_staff"]["can"],
        "cannot": [
            *ALL_ROLE_LIMITS["branch_staff"]["cannot"],
            *_ROLES["cancellation_branch_staff_cannot"],
        ],
    },
}


def role_limits_for(store, case):
    if any(
        p.role == CoordinationRole.BRANCH_STAFF
        for p in store.participants(case.merchant_id, case.case_id)
    ):
        return CANCELLATION_ROLE_LIMITS if is_cancellation(store, case) else ALL_ROLE_LIMITS
    return ROLE_LIMITS


LOCAL = BEIRUT


def _timed_conversation(messages) -> list[dict]:
    """Each message in a thread with its local time (R185)."""
    return [
        {"they_said": m.text, "at": _local_time(m.received_at)}
        if isinstance(m, InboundMessage)
        else {"we_said": m.request.text, "at": _local_time(m.claimed_at)}
        for m in messages
    ]


GIST = ("next", "check", "report_reason", "kind", "answer", "status", "done", "step_sequence")


def _gist(result) -> dict:
    """The few plain fields that say what an answer decided (tracing 2e)."""
    found = {}
    for key in GIST:
        value = getattr(result, key, None)
        if isinstance(value, str | bool | int | float) and value is not None:
            found[key] = str(value)[:120] if isinstance(value, str) else value
    return found


def _local_time(moment) -> str:
    """A saved instant as the local time models read."""
    value = datetime.fromisoformat(str(moment)) if not isinstance(moment, datetime) else moment
    return value.astimezone(LOCAL).strftime("%A %d %B, %H:%M")


MAX_STEPS_PER_WAKE = 8

# No limit for now (owner, 2026-11-04): this only stops a runaway test.
MAX_QUESTIONS_PER_PERSON = 50

CHECK_TOOLS = {
    "order_steps": "read_order",
    "order_details": "read_order_details",
    "earlier_cases": "read_earlier_cases",
}

PEOPLE_ROLES = (
    CoordinationRole.MERCHANT,
    CoordinationRole.PARCEL_HOLDER,
    CoordinationRole.BRANCH_STAFF,
)

# The manager's reply that asks for the full report (English or Arabic).
DETAILS = re.compile(r"(full )?(details?|report)[.!?]?|تفاصيل|التفاصيل")

# M143: the wake reason when a delay step arrives after the manager's decision.

EXPECTS_REPLY = ("question", "request", "confirmation")

# NC10: the details check opens a person's first message, as a short structured list.
CONFIRMATION = (
    "Hello, this is WASEL. Please check the order details and tell us if anything is wrong:\n"
    "• Customer: {customer_name}\n• Phone: {customer_phone}\n• Address: {address}\n"
    "• Amount to collect: {order_price}{no_currency_en}",
    "مرحباً، معك WASEL. يرجى التحقق من تفاصيل الطلب وإخبارنا إن كان فيها أي خطأ:\n"
    "• الزبون: {customer_name}\n• الهاتف: {customer_phone}\n• العنوان: {address}\n"
    "• المبلغ المطلوب: {order_price}{no_currency_ar}",
)


class Message(Record):
    role: CoordinationRole
    holder_step: int | None = None
    kind: Literal["question", "request", "answer", "result", "manager_update"]
    need: str = Field(max_length=800)
    share: str | None = Field(default=None, max_length=800)


class Closing(Record):
    reason: str = Field(max_length=500)
    step_sequence: int


class AccountSide(Record):
    # M102: staff accounts had no source of their own and were labelled "Parcel holder".
    source: Literal["merchant", "parcel_holder", "branch_staff", "customer", "record"]
    holder_step: int | None = None
    text: str = Field(max_length=200)


class Difference(Record):
    first: AccountSide
    second: AccountSide


ROLE_LABEL = {
    "merchant": "Merchant",
    # R192 (owner, revises M102): people read "Driver", not the system's "Parcel holder".
    "parcel_holder": "Driver",
    "branch_staff": "Branch staff",
    "branch_manager": "Branch Manager",
    "customer": "Customer",
    "record": "Record",
}

SIMULATED_PREFIX = f"{BANNER}\n"


def _trimmed(view: dict) -> dict:
    """Drop what the case file says twice or that means nothing to the model."""
    for key in ("now", "not_yet_answered_by"):
        view.pop(key, None)
    if not view.get("follow_through"):
        view.pop("follow_through", None)
    people = view.get("people") or {}
    people.pop("current_holder", None)
    entries = [people.get(role) for role in ("merchant", "branch_manager")]
    entries += list(people.get("people_who_held_the_parcel") or ())
    for entry in entries:
        if isinstance(entry, dict):
            entry.pop("waiting_for_their_reply", None)
            entry.pop("questions_left", None)
    for message in view.get("messages") or ():
        if isinstance(message.get("text"), str) and message["text"].startswith(SIMULATED_PREFIX):
            message["text"] = message["text"][len(SIMULATED_PREFIX) :]
    return view


def _sentence(text: str) -> str:
    text = text.strip()
    # A full stop inside a closing quote already ends the sentence (R091: "Customer refused.".).
    return text if text.rstrip("\"'”’)").endswith((".", "!", "?")) else text + "."


def holder_label(history, holder_step=None) -> str:
    """M102: "Driver" only for a person who holds it now; earlier holders say so."""
    current = history.current_step if history is not None else None
    if (
        current is not None
        and current.holder.kind == "person"
        and (holder_step is None or holder_step == current.sequence)
    ):
        return ROLE_LABEL["parcel_holder"]
    return "Person who held the parcel"


def _who(ref: dict, history=None) -> str:
    role = ref.get("role") or ref.get("source")
    if role == "parcel_holder" and history is not None:
        return holder_label(history, ref.get("holder_step"))
    # No fixed "(through the merchant)" for the customer: the story says who passed each part on
    # (R091).
    return ROLE_LABEL.get(role, role)


PLAIN_SCRIPTS = ("LATIN", "ARABIC")


def odd_letters(text: str | None) -> str:
    """R184: letters from a script other than Latin or Arabic, which no message here should have."""
    return "".join(
        sorted(
            {
                ch
                for ch in text or ""
                if ch.isalpha() and unicodedata.name(ch, "").split(" ")[0] not in PLAIN_SCRIPTS
            }
        )
    )


def _language_problem(language, written) -> str | None:
    """M212: a person who writes in Arabic gets Arabic; before they wrote, both languages."""
    if language is None and not ARABIC_LETTER.search(written.arabic_text or ""):
        return "This person's language is unknown: give `arabic_text`, the same message in Arabic."
    if language == "Arabic" and not ARABIC_LETTER.search(written.text):
        return "This person writes in Arabic (`write_in`): write `text` in Arabic."
    return None


class Written(Record):
    text: str = Field(max_length=1500)
    arabic_text: str | None = Field(default=None, max_length=1500)

    @model_validator(mode="after")
    def _plain_letters(self):
        if odd := odd_letters(self.text) + odd_letters(self.arabic_text):
            raise ValueError(
                f"remove the stray letters {odd!r}: write only English, or Arabic in `arabic_text`"
            )
        return self


class Correction(Record):
    field: Literal["customer_name", "customer_phone", "address", "order_price"]
    their_value: str | None = None


class ConfirmationRead(Record):
    # M99: R151/R153 read "I can't confirm ..." as confirmed; a stated unknown has its own status.
    status: Literal["confirmed", "corrected", "not_confirmed", "not_addressed"]
    corrections: tuple[Correction, ...] = ()
    # M101: bounded so a repeating list cannot run to the output cap.
    unconfirmed: tuple[
        Literal["customer_name", "customer_phone", "address", "order_price"], ...
    ] = Field(default=(), max_length=4)

    @model_validator(mode="after")
    def _unconfirmed_only_when_not_confirmed(self):
        if len(set(self.unconfirmed)) != len(self.unconfirmed):
            raise ValueError("list each field in `unconfirmed` once")
        if (self.status == "not_confirmed") != bool(self.unconfirmed):
            raise ValueError(
                "`not_confirmed` lists the fields in `unconfirmed`; other statuses do not"
            )
        return self


SYSTEM_ROLE_NAME = re.compile(r"parcel[ _-]?holder", re.IGNORECASE)


class RecipientAction(Record):
    role: Literal["merchant", "parcel_holder"]
    request: Text


class DecisionRead(Record):
    kind: Literal["approve", "change", "decline", "task", "unclear"]
    quote: str | None = None
    what_happens: str | None = None
    who_must_act: tuple[Literal["merchant", "parcel_holder"], ...] = ()
    recipient_actions: tuple[RecipientAction, ...] = Field(default=(), max_length=2)
    task: str | None = None
    question_to_manager: str | None = None
    # M147: the latest local time the manager's words allow for the decided step, and those
    # words. Used for the check when nobody is asked to act, so no reply gives a time.
    latest: str | None = Field(default=None, max_length=16)
    time_words: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _plain_names(self):
        # M146 (R196): the reader's "The parcel holder will…" reached the merchant word for word.
        texts = [self.what_happens or ""] + [action.request for action in self.recipient_actions]
        if any(SYSTEM_ROLE_NAME.search(text) for text in texts):
            raise ValueError(
                'Name people in everyday words, such as "the driver" or "the branch", '
                'never "parcel holder".'
            )
        return self

    @model_validator(mode="after")
    def _assign_each_actor(self):
        if "recipient_actions" in self.model_fields_set:
            roles = [action.role for action in self.recipient_actions]
            if len(roles) != len(set(roles)) or set(roles) != set(self.who_must_act):
                raise ValueError("recipient_actions needs one request per role in who_must_act")
        return self

    def need_for(self, role: CoordinationRole) -> str:
        if role.value in self.who_must_act:
            for action in self.recipient_actions:
                if action.role == role.value:
                    return action.request
        return self.what_happens or "The manager has decided."


class FollowThroughRead(Record):
    answer: Literal["will_apply", "will_not", "unclear"]
    quote: str | None = None
    # M142: the latest local time the decision and the reply allow for the step, and the words
    # it comes from. Null when no time is given.
    latest: str | None = Field(default=None, max_length=16)
    time_words: str | None = Field(default=None, max_length=300)
    delivery_agreement: str | None = Field(default=None, max_length=500)


class CommitmentRead(Record):
    """M183 (owner, 2026-11-24): before a delay watch, whether the cited words commit the person
    who will act, or report a step already scheduled, or only show availability or an offer."""

    kind: Literal["commitment", "scheduled", "availability_or_offer", "unclear"]
    why: str = Field(min_length=1, max_length=300)


class DecisionStepRead(Record):
    """M131: whether newer company steps show the manager's decision was carried out."""

    done: bool
    step_sequence: int | None = None
    why: str


class InvestigationTools(CaseTools):
    report: Record | None = None
    state_bundle: dict | None = None
    said_lines: tuple = ()
    not_asked: tuple = ()
    telling = False
    told: frozenset = frozenset()
    # G7: the agent's own trace entries a send adds once it arrives (see `follow_up_plan`).
    after_send_records: tuple = ()

    def question_limit(self) -> int:
        return MAX_QUESTIONS_PER_PERSON

    def _schedule_silence(self, role, thread) -> None:
        if self.telling:
            self.told = self.told | {thread.recipient.recipient_reference}
            return
        super()._schedule_silence(role, thread)

    def _unanswered(self):
        return [item for item in super()._unanswered() if item[1] not in self.told]


class InvestigatorBase(CaseAgentBase):
    prompt_version = "coordination-investigation"

    def __init__(self, *args, calls, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls = calls

    def _events(self, tools, kind):
        return [
            e
            for e in tools.store.case_trace(tools.merchant_id, tools.case.case_id)
            if e.kind == kind
        ]

    async def _call(self, tools, name, content, check=None, schema=None):
        def trace(kind, **data):
            return self._trace(tools.case, kind, **data)

        # Tracing 2e: one step per agent model call (decide, readers, writers), with the gist
        # of its answer; the model call itself (2b) sits under it.
        with tracing.step(f"agent_call:{name}", layer="agent", call=name) as span:
            # Only a call with a case check passes one, so other `calls` objects keep working.
            extra = {"check": check} if check is not None else {}
            if schema is not None:
                extra["schema"] = schema  # M157: the points design's per-stage tools
            result = await self.calls.ask(name, content, tools.model_context, trace, **extra)
            for key, value in _gist(result).items():
                span.set_attribute(f"wasel.answer.{key}", value)
            tracing.content(span, "answer", result.model_dump_json())
            return result

    async def _loop(self, case, tools, context) -> WakeOutcome:
        tools.__class__ = InvestigationTools
        tools.report, tools.telling, tools.told = None, False, frozenset()
        tools.state_bundle = None
        tools.said_lines = ()
        tools.not_asked = ()
        tools.checked_conclusion = True
        tools.model_context = context
        tools.confirm_values = None
        tools.save_replies_as_claims()
        await self._load_confirm_values(tools)
        if tools.confirm_values:
            if is_cancellation(tools.store, case):
                issue = "cancellation"
            elif case.trigger == "delay":
                issue = "delay"
            else:
                issue = "clock"
            tools.messenger.set_label(
                case.case_id,
                case.company_order_number,
                tools.confirm_values.get("customer_name"),
                issue,
            )
        await self._read_confirmations(tools)
        await self._read_replies(tools)
        proposal = tools._proposal()
        if proposal is not None and proposal.state == ProposalState.PENDING:
            if tools.wake.reason == reply_from(CoordinationRole.BRANCH_MANAGER):
                return await self._after_report(case, tools)
            return await self._steps(case, tools, "report_with_manager")
        if self._staff_decision_waiting(tools):
            closed = await self._close_if_decided_step_arrived(case, tools)
            if closed is not None:
                return closed
            return await self._carry_out_staff_decision(case, tools)
        if proposal is not None and not self._manager_task(tools):
            if tools._decision_watch() is None:
                closed = await self._close_if_decided_step_arrived(case, tools)
                if closed is not None:
                    return closed
            if await self._follow_through(case, tools) and tools.finished is not None:
                return WakeOutcome(tools.finished)
            watch = tools._decision_watch()
            if watch is not None and (
                tools.wake.reason in (WakeReason.ORDER_CHANGED, WakeReason.TRIGGER_RECEIVED)
                or any(s.sequence > watch["seen"] for s in tools.history.steps)
            ):
                outcome = await self._check_decision_steps(case, tools)
                if (
                    tools.finished is not None
                    or outcome.status != "waiting"
                    or tools.wake.reason in (WakeReason.ORDER_CHANGED, WakeReason.TRIGGER_RECEIVED)
                ):
                    return outcome
            if watch is not None and await self._coordinate_approved_time(case, tools, proposal):
                return WakeOutcome("waiting")
            return await self._steps(case, tools, self._decided_stage(tools))
        return await self._steps(case, tools, "investigating")

    def _decided_stage(self, tools) -> str:
        """M142: after the decided step's check time passed unseen, the agent follows up."""
        proposal = tools._proposal()
        trace = tools.store.case_trace(tools.merchant_id, tools.case.case_id)
        started = max(
            (
                i
                for i, e in enumerate(trace)
                if e.kind in ("decision_watch_started", "authorized_delivery_time")
                and e.data.get("proposal_id") == str(proposal.proposal_id)
            ),
            default=None,
        )
        if started is not None and any(
            e.kind == "decision_follow_up" for e in trace[started + 1 :]
        ):
            return "following_up"
        return "decided"

    def _manager_task(self, tools) -> str | None:
        proposal = tools._proposal()
        for event in reversed(self._events(tools, "manager_task")):
            if proposal is not None and event.data["proposal_id"] == str(proposal.proposal_id):
                return event.data["task"]
        return None

    async def _run(self, tools, action):
        try:
            return await tools.dispatch(action), []
        except (ToolRefused, MemoryConflict) as refusal:
            return None, [str(refusal)]

    def _local(self, moment) -> str:
        value = datetime.fromisoformat(str(moment)) if not isinstance(moment, datetime) else moment
        return value.astimezone(LOCAL).strftime("%A %d %B, %H:%M")

    def _case_file(self, tools, stage, not_done) -> dict:
        """The observation the investigator builds on, in the order its decide input expects."""
        view = tools.observation()
        for key in (
            "your_latest_thinking",
            "working_theory",
            "claims",
            "latest_proposal",
            "evidence",
        ):
            view.pop(key, None)
        view["now_local"] = self._local(tools.clock())
        for message in view["messages"]:
            message["at"] = self._local(message["at"])
        steps = view["case"]["current_order"]["steps"]
        for step in steps:
            step["recorded_at_local"] = self._local(step.pop("occurred_at"))
        last = steps[-1]
        if is_cancellation(tools.store, tools.case):
            view["opening_messages"] = {
                "from_whoever_asked_to_cancel": " ".join(
                    str(last[key]) for key in ("reason", "detail") if last.get(key)
                ),
                "from_the_merchant": cancellation_opening(tools).statement.text,
            }
        else:
            view["opening_messages"] = {
                "what_triggered_this_case": [
                    t.model_dump(mode="json")
                    for t in tools.store.case_triggers(tools.merchant_id, tools.case.case_id)
                ]
            }
        holder = tools.history.current_step.holder
        view["holder_on_record"] = {
            "kind": holder.kind,
            "name": holder.display_name or holder.reference,
        }
        view["role_limits"] = role_limits_for(tools.store, tools.case)
        view["confirmations"] = self._confirmations_view(tools)
        view["waiting_for"] = self._waiting_view(tools)
        view["stage"] = stage
        task = self._manager_task(tools)
        if task:
            view["manager_instruction"] = task
        return _trimmed(view)

    def _reason(self, tools) -> str | None:
        steps = tools._order_view()["steps"]
        return steps[-1].get("reason") if steps else None

    def _thread_steps(self, tools) -> dict:
        """Thread id to holder step, for telling several holders apart; empty with one holder."""
        steps = self._holder_steps(tools)
        if len(steps) < 2:
            return {}
        found = {}
        for step in steps:
            contact = tools._contact(CoordinationRole.PARCEL_HOLDER, step)
            thread = tools.store.find_thread(contact) if contact else None
            if thread is not None:
                found[str(thread.thread_id)] = step
        return found

    def _thread_view(self, tools, role, holder_step=None) -> tuple:
        contact = tools._contact(role, holder_step)
        thread = tools.store.find_thread(contact) if contact else None
        conversation = []
        if thread is not None:
            visible = (
                [m for m in tools._messages() if m.thread_id == thread.thread_id]
                if role == CoordinationRole.BRANCH_STAFF
                else tools.store.thread_messages(thread.thread_id)
            )
            conversation = _timed_conversation(visible)
        return contact, thread, conversation, tools._language_of(role, thread)

    async def _deliver(
        self, case, tools, message, why, *, kind=None, asks_to_act=None, after=None
    ) -> list[str]:
        """Write and send one message. Returns problems for the deciding step."""
        kind = kind or message.kind
        role, holder_step = tools.holder_target(message.role, message.holder_step)
        message = message.model_copy(update={"role": role, "holder_step": holder_step})
        contact, thread, conversation, language = self._thread_view(
            tools, message.role, message.holder_step
        )
        if contact is None:
            return [f"No contact for {message.role.value}. Choose another person or report."]
        if (
            kind in ("question", "request")
            and thread is not None
            and tools._awaiting_reply(thread.thread_id)
        ):
            self._trace(
                case,
                "held",
                role=message.role,
                holder_step=message.holder_step,
                message=message.model_dump(mode="json"),
                why=why,
            )
            return [f"Held: {message.role.value} has not answered yet. Wait for their reply."]
        brief = {
            "kind": kind,
            "to": message.role.value,
            "order_number": case.company_order_number,
            "need": message.need,
            # The writer asks exactly these (owner, 2026-11-10), so code's rules cover everything
            # sent.
            "points": [],
            "why": why,
            "share": message.share,
            "must_act_on_decision": asks_to_act,
            "role_limits": role_limits_for(tools.store, tools.case),
            "also_ask_to_confirm": self._unconfirmed(tools, thread),
            "language_known": language is not None,
            # M212: Story 10's closing went out in English to a merchant writing Arabic.
            "write_in": language,
            "conversation_with_them": conversation,
            # R185: when each message was sent, so an old message is not thanked as new.
            "now_local": _local_time(tools.clock()),
            # R185: code opens a first message with WASEL's greeting and the details check.
            "code_adds_greeting": kind in EXPECTS_REPLY
            and self._greeting_pending(tools, thread, message.role),
        }
        written = await self._call(
            tools, "write_message", brief, check=lambda w: _language_problem(language, w)
        )
        return await self._send(
            case, tools, message.role, message.holder_step, written, kind, asks_to_act, after=after
        )

    async def _send(
        self, case, tools, role, holder_step, written, kind, asks_to_act=None, *, after=None
    ) -> list[str]:
        if kind == "closing" and asks_to_act:
            # Someone still asked to act is not told the case is closed (owner, R074).
            written = Written(
                text=_without_closed(written.text),
                arabic_text=written.arabic_text and _without_closed(written.arabic_text),
            )
        text = written.text  # NC7: the order is named by the label, not in every message
        if (
            kind == "closing"
            and tools._proposal()
            and tools._proposal().state
            in (
                ProposalState.APPROVED,
                ProposalState.CHANGED,
            )
        ):
            _, refused = await self._run(
                tools,
                AgentAction(
                    thought="split",
                    tool="tell_decision",
                    role=role,
                    holder_step=holder_step,
                    text=text,
                    arabic_text=written.arabic_text,
                    asks_to_act=bool(asks_to_act),
                ),
            )
            return refused
        try:
            tools._require_clear_holder(role, holder_step)
            contact = tools._contact(role, holder_step)
            thread = tools.store.thread_for(contact, at=tools.clock())
            if thread.thread_id in tools.messaged:
                return ["One message per person per wake."]
            await tools._require_unchanged()
            prefix = "wake" if kind in EXPECTS_REPLY else kind
            confirmation = (
                self._pending_confirmation(tools, thread, role) if kind in EXPECTS_REPLY else None
            )
            composed = tools._compose(
                role, thread, text, written.arabic_text, before=confirmation, after=after
            )
            tools._check_outgoing(role, composed)
            # Owner, 2026-11-07: no check that hides the company's phone to keep answers
            # independent.
            if any(
                isinstance(m, OutboundMessage) and m.request.text == composed
                for m in tools.store.thread_messages(thread.thread_id)
            ):
                return ["These exact words were already sent to this person."]
            await self._send_text(
                tools,
                role,
                thread,
                composed,
                f"{prefix}:{tools.wake.reference}:{thread.thread_id}",
                kind,
                confirmation=bool(confirmation),
            )
        except (ToolRefused, MemoryConflict) as refusal:
            return [str(refusal)]
        return []

    async def _send_text(self, tools, role, thread, text, key, kind, *, confirmation=False):
        tools.telling = kind not in EXPECTS_REPLY
        person_locks = getattr(tools.messenger, "person_locks", None)
        lock_ctx = (
            person_locks.hold(person_key(thread.recipient))
            if person_locks is not None
            else nullcontext()
        )
        records = list(getattr(tools, "after_send_records", ()))
        if confirmation:
            records.append(
                {
                    "kind": "confirmation_sent",
                    "data": {"role": role.value, "thread_id": str(thread.thread_id)},
                }
            )
        # G7: saved with the claim, so a send staff confirm later starts the same as this one.
        follow_up = follow_up_plan(role, silence=kind in EXPECTS_REPLY, records=records)
        try:
            with lock_ctx:
                sent = await tools._send(role, thread, text, key, follow_up)
                tools.messaged.add(thread.thread_id)
                if kind in EXPECTS_REPLY and sent.state == OutboundState.SENT:
                    tools._schedule_silence(role, thread)
                if confirmation and sent.state == OutboundState.SENT:
                    self._trace(
                        tools.case, "confirmation_sent", role=role, thread_id=str(thread.thread_id)
                    )
                return sent
        finally:
            tools.telling = False

    def _confirmation_text(self, tools) -> tuple[str, str]:
        values = dict(tools.confirm_values)
        # Owner, 2026-11-25: never a bare number. A record without a currency says so.
        record = (getattr(tools, "open_detail_values", None) or {}).get("current") or {}
        missing = values.get("order_price") not in (None, "-") and not record.get("currency")
        values["no_currency_en"] = " (currency not given)" if missing else ""
        values["no_currency_ar"] = " (العملة غير محددة)" if missing else ""
        return tuple(part.format(**values) for part in CONFIRMATION)

    def _greeting_pending(self, tools, thread, role) -> bool:
        if thread is None:
            return role != CoordinationRole.BRANCH_STAFF and bool(
                getattr(tools, "confirm_values", None)
            )
        return self._pending_confirmation(tools, thread, role) is not None

    def _pending_confirmation(self, tools, thread, role=None) -> tuple[str, str] | None:
        # M95: staff can only read back the label or record the check repeats. The manager
        # decides on the report; the details check is for the people who handled the parcel.
        if role in (CoordinationRole.BRANCH_STAFF, CoordinationRole.BRANCH_MANAGER):
            return None
        sent = {e.data["thread_id"] for e in self._events(tools, "confirmation_sent")}
        if str(thread.thread_id) in sent or not getattr(tools, "confirm_values", None):
            return None
        return self._confirmation_text(tools)

    async def _send_confirmations(self, case, tools, *, contacted_holders_only=False) -> None:
        """At the start, everyone not yet sent one gets the confirmation on its own."""
        if not tools.confirm_values:
            return
        if tools.store.case_proposals(case.merchant_id, case.case_id):
            # R178: the details check belongs to the investigation. After the first report a
            # late one (to someone first told the decision) blocked the next report.
            return
        people = self._case_people(tools)
        for role, step in people:
            if role == CoordinationRole.BRANCH_STAFF:
                continue  # M94/M95: no details check or opening message to staff.
            contact = tools._contact(role, step)
            if contact is None:
                continue
            thread = tools.store.find_thread(contact)
            contacted_only = not is_cancellation(tools.store, case) or (
                contacted_holders_only and role == CoordinationRole.PARCEL_HOLDER
            )
            if contacted_only and (thread is None or thread.thread_id not in tools._participants()):
                continue
            thread = tools.store.thread_for(contact, at=tools.clock())
            if self._pending_confirmation(tools, thread) is None:
                continue
            tools.store.add_participant(
                case.merchant_id, case.case_id, thread.thread_id, role, at=tools.clock()
            )
            await self._send_text(
                tools,
                role,
                thread,
                tools._compose_fixed(thread, self._confirmation_text(tools)),
                f"wake:confirm:{case.case_id}:{thread.thread_id}",
                "confirmation",
                confirmation=True,
            )

    def _case_people(self, tools):
        people = [(CoordinationRole.MERCHANT, None)]
        people += [(CoordinationRole.PARCEL_HOLDER, step) for step in self._holder_steps(tools)]
        if tools.history.current_step.holder.kind in ("branch", "virtual"):
            route = tools.holder_route()
            if route.contact is not None and route.role == CoordinationRole.BRANCH_STAFF:
                people.append((route.role, route.step_sequence))
        return people

    def _holder_steps(self, tools) -> list[int]:
        steps = {}
        for step in tools.history.steps:
            if step.holder.kind == "person":
                steps[step.holder.reference] = step.sequence
        return list(steps.values())

    def _waiting_view(self, tools) -> list[dict]:
        """Who still owes a reply, and whether to the confirmation only or to the agent's own
        question.
        """
        waiting = []
        for thread_id, participant in tools._participants().items():
            if not tools._awaiting_reply(thread_id):
                continue
            sent = [
                m for m in tools.store.thread_messages(thread_id) if isinstance(m, OutboundMessage)
            ]
            # G7: a staff resend stands for the message it resends.
            last = sent and tools.store.staff_confirmed(thread_id).get(
                sent[-1].message_id, sent[-1].dedupe_key
            )
            only_confirmation = bool(sent) and last.startswith("wake:confirm:")
            waiting.append(
                {
                    "role": participant.role.value,
                    "owes": "only the order-details confirmation; you have not asked them "
                    "anything yet"
                    if only_confirmation
                    else "an answer to your question",
                }
            )
        return waiting

    def _latest_from(self, tools, role):
        participants = tools._participants()
        for number in range(len(tools._messages()), 0, -1):
            message = tools._messages()[number - 1]
            if isinstance(message, InboundMessage) and participants[message.thread_id].role == role:
                if role == CoordinationRole.BRANCH_MANAGER and tools.store.load_thread(
                    message.thread_id
                ).recipient != tools._contact(role):
                    continue
                return number, message
        return None, None

    def _manager_reply(self, tools):
        """The manager's latest reply, read with the words they sent before it since our last
        message to them. A "which order?" question does not end the reply: after a tap or an
        order number, the decision is in the saved words, not in "Order 2"."""
        number, latest = self._latest_from(tools, CoordinationRole.BRANCH_MANAGER)
        if latest is None:
            return number, latest, ()
        parts = []
        messages = tools._messages()
        for index in range(number, 0, -1):
            message = messages[index - 1]
            if message.thread_id != latest.thread_id:
                continue
            if isinstance(message, OutboundMessage):
                if message.dedupe_key.startswith("which:"):
                    continue
                break
            parts.append((index, message))
        parts.reverse()
        if len(parts) < 2:
            return number, latest, parts
        joined = "\n".join(message.text for _, message in parts)
        return number, latest.model_copy(update={"text": joined}), parts

    async def _after_report(self, case, tools) -> WakeOutcome:
        number, message, parts = self._manager_reply(tools)
        proposal = tools._proposal()
        if message is None or message.received_at < proposal.created_at:
            return await self._steps(case, tools, "report_with_manager")
        details = [e.data["text"] for e in self._events(tools, "report_details")]
        if DETAILS.fullmatch(message.text.strip().casefold()) and details:
            # The manager asked for the full report: sent by code, no model call (owner, NC).
            thread = tools.store.thread_for(
                tools._contact(CoordinationRole.BRANCH_MANAGER), at=tools.clock()
            )
            await self._send_text(
                tools,
                CoordinationRole.BRANCH_MANAGER,
                thread,
                details[-1],
                f"details:{proposal.proposal_id}:{message.message_id}",
                "answer",
            )
            return WakeOutcome("waiting")
        read = await self._call(
            tools,
            "read_decision",
            {
                "report": details[-1] if details else proposal.text,
                "manager_reply": message.text,
                "role_limits": role_limits_for(tools.store, tools.case),
                "now_local": local_now(tools.clock()),
            },
        )
        stale = read.kind in ("approve", "change", "decline") and earlier_plan_reply(
            message,
            proposal,
            tools.store.case_proposals(tools.merchant_id, case.case_id)[:-1],
            tools._messages(),
            [s.holder.display_name for s in tools.history.steps if s.holder.kind == "person"],
        )
        if read.kind == "unclear" or stale:
            question = read.question_to_manager or "Ask what should happen."
            if stale:
                self._trace(case, "superseded_plan_reply", message_id=str(message.message_id))
                question = (
                    "That reply refers to an earlier plan. Do you approve the current plan? "
                    f"{proposal.proposed_solution}"
                )
            ask = Message(role=CoordinationRole.BRANCH_MANAGER, kind="question", need=question)
            problems = await self._deliver(
                case, tools, ask, "The manager's reply did not settle what should happen."
            )
            if problems:
                self._trace(case, "chain_result", result=None, refused=problems)
            return WakeOutcome("waiting")
        quote = read.quote if read.quote and read.quote in message.text else message.text
        # The decision is recorded on the message that holds the quoted words, which can be a
        # saved reply settled by a later order number or tap.
        if parts and quote not in parts[-1][1].text:
            number, quote = next(
                ((index, quote) for index, part in reversed(parts) if quote in part.text),
                (number, parts[-1][1].text),
            )
        # A task is not a decision on the order: the report is set aside, so a new one can follow,
        # and nobody is told a decision. The manager_task event says why.
        decision = {
            "approve": "approve",
            "change": "change",
            "task": "decline",
            "decline": "decline",
        }[read.kind]
        _, refused = await self._run(
            tools,
            AgentAction(
                thought="split",
                tool="record_decision",
                decision=decision,
                message_number=number,
                quote=quote,
            ),
        )
        if refused:
            self._trace(case, "chain_result", result=None, refused=refused)
            return WakeOutcome("failed", "decision_not_recorded")
        if read.kind == "task":
            self._trace(
                case, "manager_task", proposal_id=str(proposal.proposal_id), task=read.task or quote
            )
            return await self._steps(case, tools, "investigating")
        return await self._carry_out_decision(case, tools, read, number, quote, "chain_result")

    def _staff_decision_waiting(self, tools) -> bool:
        """M155: staff recorded the manager's decision, and the agent has not carried it out."""
        proposal = tools._proposal()
        if proposal is None or proposal.recorded_by is None:
            return False
        if proposal.state == ProposalState.PENDING:
            return False
        return not any(
            e.data.get("proposal_id") == str(proposal.proposal_id)
            for e in self._events(tools, "staff_decision_read")
        )

    async def _carry_out_staff_decision(self, case, tools) -> WakeOutcome:
        """M155: read the decision staff recorded (the manager's message they picked, or words
        heard by phone) and carry it out like one the agent recorded. The recorded decision
        stands; if the reading disagrees with it, nobody is told and staff are asked."""
        proposal = tools._proposal()
        details = [e.data["text"] for e in self._events(tools, "report_details")]
        read = await self._call(
            tools,
            "read_decision",
            {
                "report": details[-1] if details else proposal.text,
                "manager_reply": proposal.decision_words,
                "role_limits": role_limits_for(tools.store, tools.case),
                "now_local": local_now(tools.clock()),
            },
        )
        self._trace(
            case, "staff_decision_read", proposal_id=str(proposal.proposal_id), read=read.kind
        )
        expected = {
            ProposalState.APPROVED: ("approve", "change"),
            ProposalState.CHANGED: ("approve", "change"),
            ProposalState.DECLINED: ("decline",),
        }[proposal.state]
        if read.kind not in expected:
            tools.store.flag_case(
                case.merchant_id, case.case_id, reason="staff_decision_unclear", at=tools.clock()
            )
            return WakeOutcome("waiting")
        number = next(
            (
                index
                for index, message in enumerate(tools._messages(), start=1)
                if message.message_id == proposal.decision_message_id
            ),
            None,
        )
        return await self._carry_out_decision(
            case, tools, read, number, proposal.decision_words, "chain_result"
        )

    async def _carry_out_decision(self, case, tools, read, number, quote, issue) -> WakeOutcome:
        """Tell everyone a recorded decision. Close a decline at once; watch an approved step.

        Shared by a decision on the report and one given after a manager task (M148).
        """
        people = self._case_people(tools)
        acting = False
        for role, step in people:
            if tools._contact(role, step) is None:
                continue
            asks = role.value in read.who_must_act
            acting = acting or asks
            closing = Message(
                role=role,
                holder_step=step,
                kind="result",
                need=read.need_for(role),
            )
            problems = await self._deliver(
                case, tools, closing, "The manager decided.", kind="closing", asks_to_act=asks
            )
            if problems:
                if issue == "chain_result":
                    self._trace(case, issue, result=None, refused=problems)
                else:
                    self._trace(case, issue, result="; ".join(problems))
        if not acting and read.kind == "decline":
            # Declined, or the manager took the case over: nothing is left to watch.
            await self._run(
                tools,
                AgentAction(
                    thought="split",
                    tool="close_case",
                    basis="manager",
                    reason="The manager decided and everyone was told.",
                    message_number=number,
                    quote=quote,
                ),
            )
        elif not acting:
            # M147: an approved step stays planned until the company record shows it, even when
            # nobody was asked to act. The manager's own words give the check time.
            tools.history = await tools._read()
            latest = read_local(read.latest, tools.clock(), NOW_TOLERANCE)
            self._start_decision_watch(
                case, tools, tools._proposal(), latest, read.time_words if latest else None
            )
        return WakeOutcome(tools.finished or "waiting")

    async def _follow_through(self, case, tools) -> bool:
        """An answer to "will you do it". Returns whether one was handled."""
        awaiting = [
            r
            for r in tools.store.case_commitments(case.merchant_id, case.case_id)
            if r.state in (CommitmentState.AWAITING, CommitmentState.NO_ANSWER)
        ]
        handled = False
        for record in awaiting:
            messages = tools.store.thread_messages(record.thread_id)
            replies = [
                m
                for m in messages
                if isinstance(m, InboundMessage) and m.received_at >= record.asked_at
            ]
            if not replies:
                continue
            reply = replies[-1]
            request_sent = next(
                (
                    m.request.text
                    for m in messages
                    if isinstance(m, OutboundMessage) and m.message_id == record.decision_message_id
                ),
                None,
            )
            proposal = tools._proposal()
            read = await self._call(
                tools,
                "read_follow_through",
                {
                    "decision": proposal.decision_words,
                    "request_sent": request_sent,
                    "reply": reply.text,
                    "now_local": local_now(tools.clock()),
                },
            )
            handled = True
            if read.answer == "will_apply":
                self._trace(
                    case,
                    "follow_through_window",
                    proposal_id=str(proposal.proposal_id),
                    latest=read.latest,
                    time_words=read.time_words,
                )
            if read.answer == "unclear":
                continue
            quote = read.quote if read.quote and read.quote in reply.text else reply.text
            number = next(
                n
                for n, m in enumerate(tools._messages(), start=1)
                if getattr(m, "message_id", None) == reply.message_id
            )
            await self._run(
                tools,
                AgentAction(
                    thought="split",
                    tool="record_follow_through",
                    answer=read.answer,
                    message_number=number,
                    quote=quote,
                ),
            )
        still = [
            r
            for r in tools.store.case_commitments(case.merchant_id, case.case_id)
            if r.state == CommitmentState.AWAITING
        ]
        proposal = tools._proposal()
        mine = [
            r
            for r in tools.store.case_commitments(case.merchant_id, case.case_id)
            if proposal is not None and r.proposal_id == proposal.proposal_id
        ]
        if (
            handled
            and not still
            and mine
            and all(r.state == CommitmentState.WILL_APPLY for r in mine)
            and tools._decision_watch() is None
        ):
            # M131: a promise is not the result. Watch the company record until it shows it.
            tools.history = await tools._read()
            latest, words = self._decision_window(tools, proposal, tools.clock())
            self._start_decision_watch(case, tools, proposal, latest, words)
        return handled

    async def _coordinate_approved_time(self, case, tools, proposal) -> bool:
        """Adopt a confirmed timing change under the same branch authorization."""
        role = CoordinationRole.PARCEL_HOLDER
        if (
            tools.wake.reason != reply_from(role)
            or proposal.decided_at_step is None
            or proposal.state not in (ProposalState.APPROVED, ProposalState.CHANGED)
        ):
            return False
        holder = tools.history.current_step.holder
        route = tools.holder_route()
        if (
            holder.kind != "person"
            or route.role != role
            or route.contact is None
            or tools.history.current_step.status
            in (
                "Request Cancel",
                "Cancel Confirmed",
                "Canceled",
                "In Return",
                "Returned",
                "Delivered",
                "Delivered & Return",
            )
        ):
            return False
        _, reply = self._latest_from(tools, role)
        messages = tools._messages()
        manager = next((m for m in messages if m.message_id == proposal.decision_message_id), None)
        if (
            reply is None
            or reply.received_at < proposal.decided_at
            or tools.store.load_thread(reply.thread_id).recipient != route.contact
            or not isinstance(manager, InboundMessage)
        ):
            return False
        original_holder = next(
            (s.holder for s in tools.history.steps if s.sequence == proposal.decided_at_step), None
        )
        same_holder = (
            original_holder is not None
            and original_holder.kind == "person"
            and original_holder.reference == holder.reference
        )
        window = delivery_window(
            proposal, manager.text, holder.display_name, same_holder=same_holder
        )
        if window is None:
            return False
        deadline = next(
            (
                d
                for d in tools.store.case_deadlines(tools.merchant_id, case.case_id)
                if d.kind == DeadlineKind.DECISION_NOT_SEEN and d.state == DeadlineState.PENDING
            ),
            None,
        )
        if any(
            e.data["message_id"] == str(reply.message_id)
            for e in self._events(tools, "authorized_delivery_time")
        ):
            return False
        read = await self._call(
            tools,
            "read_follow_through",
            {
                "decision": manager.text,
                "approved_delivery_window": [t.isoformat() for t in window],
                "reply": reply.text,
                "now_local": local_now(tools.clock()),
            },
        )
        words = read.delivery_agreement
        if read.answer != "will_apply" or not words or words not in reply.text:
            return False
        agreed = agreed_delivery_time(words, reply.received_at, window)
        now = tools.clock()
        if agreed is None or agreed <= now:
            return False
        try:
            await tools._require_unchanged()
        except ToolRefused:
            return False
        due = check_time(agreed, now, tools.policy.coordination_timings)
        if deadline is None:
            tools.store.schedule_deadline(
                tools.merchant_id,
                CaseDeadline(
                    case_id=case.case_id,
                    kind=DeadlineKind.DECISION_NOT_SEEN,
                    due_at=due,
                    created_at=now,
                ),
            )
        else:
            tools.store.move_deadline(tools.merchant_id, deadline.deadline_id, due_at=due, at=now)
        self._trace(
            case,
            "authorized_delivery_time",
            proposal_id=str(proposal.proposal_id),
            message_id=str(reply.message_id),
            agreement=words,
            latest=agreed.isoformat(),
            check_at=due.isoformat(),
        )
        return True

    def _start_decision_watch(self, case, tools, proposal, latest, words) -> None:
        """M131/M142/M147: watch the record from the current step; check after the latest time."""
        self._trace(
            case,
            "decision_watch_started",
            proposal_id=str(proposal.proposal_id),
            step_sequence=tools.history.current_step.sequence,
        )
        now = tools.clock()
        due = check_time(latest, now, tools.policy.coordination_timings)
        self._trace(
            case,
            "decision_check_set",
            proposal_id=str(proposal.proposal_id),
            latest=latest.isoformat() if latest else None,
            time_words=words,
            check_at=due.isoformat(),
        )
        tools.store.schedule_deadline(
            case.merchant_id,
            CaseDeadline(
                case_id=case.case_id,
                kind=DeadlineKind.DECISION_NOT_SEEN,
                due_at=due,
                created_at=now,
            ),
        )
        tools.finished = "waiting"

    def _decision_window(self, tools, proposal, now):
        """M142: the latest time everyone's yes allows, read from their words; None if none."""
        latest, words = None, []
        for event in self._events(tools, "follow_through_window"):
            if event.data.get("proposal_id") != str(proposal.proposal_id):
                continue
            moment = read_local(event.data.get("latest"), now)
            if moment is not None and (latest is None or moment > latest):
                latest = moment
            if event.data.get("time_words"):
                words.append(event.data["time_words"])
        return latest, "; ".join(words) or None

    async def _close_if_decided_step_arrived(self, case, tools) -> WakeOutcome | None:
        """Check unseen company steps before carrying out a staff-recorded decision or waiting
        on follow-through, so a completion such as Delivered closes the case first."""
        proposal = tools._proposal()
        if proposal is None or proposal.state not in (
            ProposalState.APPROVED,
            ProposalState.CHANGED,
        ):
            return None
        newer = [s for s in tools.history.steps if s.sequence > case.last_seen_step]
        candidates = [s for s in newer if s.status not in NOT_COMPLETION]
        if not candidates:
            return None
        read = await self._call(
            tools,
            "read_decision_step",
            {
                "decision": proposal.decision_words,
                "newer_company_steps": [
                    {
                        "sequence": s.sequence,
                        "status": s.status,
                        "holder": s.holder.display_name,
                        "reason": s.reason,
                        "detail": s.detail,
                        "at": self._local(s.occurred_at),
                    }
                    for s in newer
                ],
            },
        )
        if read.done and read.step_sequence in {s.sequence for s in candidates}:
            _, refused = await self._run(
                tools,
                AgentAction(
                    thought="split",
                    tool="close_case",
                    basis="company_step",
                    step_sequence=read.step_sequence,
                    reason=f"The decision was carried out: {read.why}"[:500],
                ),
            )
            if not refused:
                return WakeOutcome(tools.finished or "closed")
        return None

    async def _check_decision_steps(self, case, tools) -> WakeOutcome:
        """M131: read only steps after the last one read; close on one showing the decision."""
        watch = tools._decision_watch()
        tools.history = await tools._read()
        newer = [s for s in tools.history.steps if s.sequence > watch["seen"]]
        if not newer:
            return WakeOutcome("waiting")
        latest = max(s.sequence for s in newer)
        candidates = [s for s in newer if s.status not in NOT_COMPLETION]
        read = None
        if candidates:
            read = await self._call(
                tools,
                "read_decision_step",
                {
                    "decision": tools._proposal().decision_words,
                    "newer_company_steps": [
                        {
                            "sequence": s.sequence,
                            "status": s.status,
                            "holder": s.holder.display_name,
                            "reason": s.reason,
                            "detail": s.detail,
                            "at": self._local(s.occurred_at),
                        }
                        for s in newer
                    ],
                },
            )
        self._trace(
            case, "decision_watch_seen", proposal_id=watch["proposal_id"], step_sequence=latest
        )
        if (
            read is not None
            and read.done
            and read.step_sequence in {s.sequence for s in candidates}
        ):
            _, refused = await self._run(
                tools,
                AgentAction(
                    thought="split",
                    tool="close_case",
                    basis="company_step",
                    step_sequence=read.step_sequence,
                    reason=f"The decision was carried out: {read.why}"[:500],
                ),
            )
            if not refused:
                return WakeOutcome(tools.finished or "closed")
        setbacks = [s for s in newer if s.status in NOT_COMPLETION]
        if setbacks:
            setback = setbacks[-1]
            await tell_manager_decision_update(
                store=tools.store,
                messenger=tools.messenger,
                policy=tools.policy,
                case=case,
                history=tools.history,
                text=f"A newer company step shows {setback.status}"
                + (f" ({setback.reason})" if setback.reason else "")
                + " after the decision. WASEL is still watching for the decided step.",
                key=f"setback:{setback.sequence}",
                flag_reason=None,
                clock=tools.clock,
            )
            # M143 (owner, 2026-11-19): ask at once what happened, then report anew.
            self._trace(case, "decision_follow_up", setback_step=setback.sequence)
            tools.wake = replace(tools.wake, reason=WakeReason.SETBACK_AFTER_DECISION)
            return await self._steps(case, tools, "following_up")
        return WakeOutcome("waiting")


def _without_closed(text: str) -> str:
    """Drop any sentence saying the case is closed."""
    sentences = re.split(r"(?<=[.!?؟])\s+", text)
    kept = [s for s in sentences if not re.search(r"\bclosed\b|مغلق|أُغلق|أغلق", s, re.IGNORECASE)]
    return " ".join(kept) or text


class InvestigationCoordinator(CaseCoordinator):
    """Reminders are written by a model (owner), falling back to the fixed text if that fails."""

    def __init__(self, *args, calls, limits, allowance, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls, self.limits, self.allowance = calls, limits, allowance

    async def _remind(self, case, deadline) -> None:
        thread = self.store.load_thread(deadline.thread_id)
        participants = {
            p.thread_id: p.role for p in self.store.participants(case.merchant_id, case.case_id)
        }
        role = participants.get(deadline.thread_id)
        visible = (
            [
                m
                for m in self.store.case_messages(case.merchant_id, case.case_id)
                if m.thread_id == thread.thread_id
            ]
            if role == CoordinationRole.BRANCH_STAFF
            else self.store.thread_messages(thread.thread_id)
        )
        conversation = _timed_conversation(visible)
        context = EvaluationContext(self.limits, self.allowance)

        def trace(kind, **data):
            self._trace(case, kind, **data)

        brief = {
            "kind": "reminder",
            "to": role.value if role else "person",
            "order_number": case.company_order_number,
            "language_known": (language := person_language(self.store, case, role, thread))
            is not None,
            "write_in": language,
            "conversation_with_them": conversation,
            "now_local": _local_time(self.clock()),
            "role_limits": role_limits_for(self.store, case),
        }
        own = [
            m
            for m in self.store.case_messages(case.merchant_id, case.case_id)
            if m.thread_id == thread.thread_id
        ]
        if own and isinstance(own[-1], InboundMessage):
            # The wait for a step's result (`step_result_wait`): they replied that they have not
            # done it yet. 2026-11-26 probe: told only "they have not replied", the writer wrote
            # "You don't need to call the customer" to a driver who said he had not called.
            brief["their_last_reply"] = (
                "They replied that they have not done what was asked yet. Ask them again, "
                "plainly, to do it now: repeat that same request (`request_to_repeat`) in a few "
                'words, such as "Please call the customer now and tell me what they say." Never '
                "withdraw it, say it is not needed, or only say you have no update."
            )
            # M208 (owner, 2026-11-26): probe 3's reminder only said "I don't have an update
            # yet". The writer now gets the request itself.
            asked = [
                m
                for m in own
                if isinstance(m, OutboundMessage) and not m.dedupe_key.startswith("reminder:")
            ]
            if asked:
                brief["request_to_repeat"] = asked[-1].request.text.removeprefix(f"{BANNER}\n")
        try:
            written = await self.calls.ask(
                "write_message",
                brief,
                context,
                trace,
                check=lambda w: _language_problem(language, w),
            )
        except DependencyFailure:
            return await super()._remind(case, deadline)
        text = written.text  # NC7: the label names the order
        if written.arabic_text and not brief["language_known"]:
            text = f"{text}{SEPARATOR}{written.arabic_text}"
        if self.policy.simulated:
            text = f"{BANNER}\n{text}"
        if role == CoordinationRole.BRANCH_STAFF:
            try:
                check_outgoing(self.store, case, role, text)
            except ToolRefused as refusal:
                trace("staff_reminder_refused", reason=str(refusal))
                return await super()._remind(case, deadline)
        await self.messenger.send(
            deadline.thread_id,
            ((case.merchant_id, case.case_id),),
            text,
            dedupe_key=f"reminder:{deadline.deadline_id}",
        )
