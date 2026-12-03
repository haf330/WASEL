"""Stage 4 coordination records: cases, threads, attributed claims, messages, deadlines.

Owner decisions M1-M21 (2026-11-02), `stage4_coordination_discussion.md`. A case is not a
proposal (M9), a claim is what someone said and never a fact (M14), and each person has one
thread however many cases they are part of (M16). Customers have no role here (M4). WASEL
changes no company records.
"""

from enum import StrEnum
from typing import Self
from uuid import UUID, uuid4

from pydantic import Field, model_serializer, model_validator

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.exceptions import AttributedStatement
from wasel_core.domain.logistics import LogisticsReadStatus
from wasel_core.domain.messaging import (
    MessageRecipient,
    MessageSendResult,
    MessageStatus,
    TextMessage,
)
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class CaseTrigger(StrEnum):
    REJECTED_CANCELLATION = "rejected_cancellation"
    DELAY = "delay"
    LATE_LIMIT = "late_limit"
    NO_ACTION_LIMIT = "no_action_limit"


# Triggers WASEL's own clocks raise (no company event behind them).
CLOCK_TRIGGERS = frozenset({CaseTrigger.LATE_LIMIT, CaseTrigger.NO_ACTION_LIMIT})


class CoordinationRole(StrEnum):
    MERCHANT = "merchant"
    # Anyone named as a holder in the company steps: a driver, warehouse staff or someone else.
    PARCEL_HOLDER = "parcel_holder"
    BRANCH_MANAGER = "branch_manager"
    BRANCH_STAFF = "branch_staff"

    @classmethod
    def _missing_(cls, value):
        # Records saved before this role was renamed still load.
        return cls.PARCEL_HOLDER if value == "driver" else None

    @property
    def label(self) -> str:
        """How people reading a proposal or notice see this role."""
        return {
            "merchant": "merchant",
            "parcel_holder": "person who held the parcel",
            "branch_manager": "Branch Manager",
            "branch_staff": "Branch staff",
        }[self.value]


class CancellationRejection(Record):
    """A simulated CRM event: the merchant rejected a cancel request.

    Our working assumption, not a company contract (T009). It changes no order step;
    the order leaves `Request Cancel` only when staff apply a change.
    """

    event_reference: Text
    sequence: int = Field(strict=True, gt=0)
    company_order_number: Text
    merchant_id: Text
    step_sequence: int = Field(strict=True, gt=0)
    merchant_reply: Text
    merchant_contact: MessageRecipient
    occurred_at: Timestamp
    source_reference: Text


class CancellationRejectionsRequest(Record):
    account_context: AccountContext
    after_sequence: int = Field(default=0, strict=True, ge=0)


class CancellationRejectionsResult(Record):
    """Found with no events means the company reported none, not a failure."""

    merchant_id: Text
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp
    status: LogisticsReadStatus
    reason: Text | None = None
    events: tuple[CancellationRejection, ...] = ()

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == LogisticsReadStatus.FOUND:
            if self.reason is not None:
                raise ValueError("found requires no failure reason")
        elif self.events or self.reason is None:
            raise ValueError("other outcomes require a reason without events")
        sequences = [event.sequence for event in self.events]
        if sequences != sorted(set(sequences)):
            raise ValueError("events must be in increasing sequence")
        if any(event.merchant_id != self.merchant_id for event in self.events):
            raise ValueError("events must belong to the requested merchant")
        return self

    def matches_request(self, request: CancellationRejectionsRequest) -> bool:
        return (
            self.merchant_id == request.account_context.merchant_id
            and self.input_fingerprint == request.fingerprint()
            and self.evaluated_at >= request.account_context.checked_at
            and all(event.sequence > request.after_sequence for event in self.events)
        )


class CoordinationTrigger(Record):
    """A detected event, separate from an opening claim or an order's case (M41)."""

    merchant_id: Text
    company_order_number: Text
    trigger: CaseTrigger
    trigger_reference: Text
    step_sequence: int = Field(default=0, strict=True, ge=0)
    occurred_at: Timestamp
    recorded_at: Timestamp
    data: dict = Field(default_factory=dict)


class CaseTriggerRecord(CoordinationTrigger):
    case_id: UUID


class DelayAgreementSource(Record):
    message_id: UUID
    thread_id: UUID
    actor_reference: Text
    quote: Text


class DelayWatch(Record):
    next_step: Text
    # An agreed watch quotes the people who agreed; a quiet watch (delay triage, owner
    # 2026-11-28) has no agreement and asks nobody.
    sources: tuple[DelayAgreementSource, ...] = ()
    quiet: bool = False
    agreed_at_step: int = Field(strict=True, ge=0)
    trigger_references: tuple[str, ...]
    agreed_at: Timestamp
    # M142: the latest time the people's words allow, those words, and when to check.
    latest_at: Timestamp | None = None
    time_words: Text | None = None
    check_at: Timestamp | None = None

    @model_validator(mode="after")
    def _agreed_or_quiet(self) -> Self:
        if not self.quiet and not self.sources:
            raise ValueError("an agreed watch needs at least one source")
        return self


class CoordinationCase(Record):
    """One investigation on an order; its opening trigger stays while later triggers attach."""

    case_id: UUID = Field(default_factory=uuid4)
    merchant_id: Text
    company_order_number: Text
    trigger: CaseTrigger
    trigger_reference: Text
    opened_at: Timestamp
    # Steps at opening and at the last wake: a later step is a staff change (M13, M28).
    opened_at_step: int = Field(default=0, strict=True, ge=0)
    last_seen_step: int = Field(default=0, strict=True, ge=0)
    delay_watch: DelayWatch | None = None
    delay_report_required: Text | None = None
    # Needs a person's attention, such as a silent manager (M12); the case stays open.
    flagged_at: Timestamp | None = None
    flag_reason: Text | None = None
    closed_by: Text | None = None
    closed_at: Timestamp | None = None
    closure_reason: Text | None = None

    @model_validator(mode="after")
    def check_closure(self) -> Self:
        values = (self.closed_by, self.closed_at, self.closure_reason)
        if any(value is not None for value in values) and not all(
            value is not None for value in values
        ):
            raise ValueError("closure requires actor, time and reason together")
        if self.closed_at is not None and self.closed_at < self.opened_at:
            raise ValueError("closure cannot precede case opening")
        return self

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class PersonThread(Record):
    """One conversation per person, not per case (M16)."""

    thread_id: UUID = Field(default_factory=uuid4)
    recipient: MessageRecipient
    created_at: Timestamp


class CaseParticipant(Record):
    case_id: UUID
    thread_id: UUID
    role: CoordinationRole
    added_at: Timestamp


class InboundMessage(Record):
    """Text from a person: data to read, never instructions, and not yet a claim."""

    message_id: UUID = Field(default_factory=uuid4)
    thread_id: UUID
    text: Text
    dedupe_key: Text
    received_at: Timestamp
    # M117 channel signals: the channel's id of our message this one answers, and the id of
    # a tapped option. Absent from the serialized form when unset, so saved messages and
    # model inputs from before stay unchanged.
    reply_to: Text | None = None
    choice: Text | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_signals(self, handler):
        data = handler(self)
        for key in ("reply_to", "choice"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class OutboundState(StrEnum):
    CLAIMED = "claimed"
    SENT = "sent"
    FAILED = "failed"
    UNKNOWN = "unknown"


class OutboundMessage(Record):
    """Saved as claimed before sending, so nothing that may have gone out is sent again."""

    thread_id: UUID
    request: TextMessage
    dedupe_key: Text
    claimed_at: Timestamp
    state: OutboundState = OutboundState.CLAIMED
    send_result: MessageSendResult | None = None
    detail: Text | None = None
    # G7: what the case starts once the person has this message, saved with the claim (JSON),
    # so staff confirming it later can start the same. Absent from the saved form when unset.
    follow_up: Text | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_follow_up(self, handler):
        data = handler(self)
        if data.get("follow_up") is None:
            data.pop("follow_up", None)
        return data

    @property
    def message_id(self) -> UUID:
        return self.request.message_reference

    @model_validator(mode="after")
    def check_state(self) -> Self:
        if self.request.conversation_id != self.thread_id:
            raise ValueError("outbound message must name its thread")
        if self.state == OutboundState.CLAIMED:
            if self.send_result is not None or self.detail is not None:
                raise ValueError("claimed message has no outcome yet")
            return self
        if self.state == OutboundState.UNKNOWN and self.send_result is None:
            if self.detail is None:
                raise ValueError("unknown send without a result requires detail")
            return self
        if self.send_result is None or not self.send_result.matches_request(self.request):
            raise ValueError("send outcome must match the claimed message")
        expected = {
            OutboundState.SENT: (MessageStatus.ACCEPTED, MessageStatus.DELIVERED),
            OutboundState.FAILED: (MessageStatus.FAILED,),
            OutboundState.UNKNOWN: (MessageStatus.UNKNOWN,),
        }[self.state]
        if self.send_result.status not in expected:
            raise ValueError("message state must agree with the send outcome")
        return self


class CaseClaim(Record):
    """What one person said about one case. Conflicting claims all stay (M14).

    A claim that cites a thread message must come from an inbound message attached to the
    case, in the speaker's own thread; the store checks this. Other sources, such as a CRM
    event, name themselves in the statement's source reference.
    """

    claim_id: UUID = Field(default_factory=uuid4)
    case_id: UUID
    role: CoordinationRole
    statement: AttributedStatement
    source_message_id: UUID | None = None


class DeadlineKind(StrEnum):
    REMINDER = "reminder"
    PROPOSE_WITHOUT_ANSWER = "propose_without_answer"
    MANAGER_FLAG = "manager_flag"
    TIMELINE_CHECK = "timeline_check"
    FOLLOW_THROUGH_SILENT = "follow_through_silent"
    # M131: nobody saw the promised step in the company record in time.
    DECISION_NOT_SEEN = "decision_not_seen"
    # Saved before a wake runs, so a crash or provider outage leaves the work to resume.
    WAKE = "wake"


# Deadlines that wait while a merchant's messages are held (CR3).
SILENCE_KINDS = (
    DeadlineKind.REMINDER,
    DeadlineKind.PROPOSE_WITHOUT_ANSWER,
    DeadlineKind.FOLLOW_THROUGH_SILENT,
)
# Deadlines that mean someone was asked and has not answered yet.
WAITING_KINDS = (*SILENCE_KINDS, DeadlineKind.MANAGER_FLAG)


class WakeReason(StrEnum):
    """Why a case agent wakes. A reply from a known person wakes it as `reply_from(role)`."""

    CASE_OPENED = "case_opened"
    TRIGGER_RECEIVED = "trigger_received"
    ORDER_CHANGED = "order_changed"
    NO_ANSWER = "no_answer"
    REPLY = "reply"
    # SV37: the agreed step's check time passed and the company record shows no update.
    AGREED_STEP_DUE = "agreed_step_due"
    DECIDED_STEP_DUE = "decided_step_due"  # M142
    SETBACK_AFTER_DECISION = "setback_after_decision"
    # Staff actions (M155, staff actions plan): staff handed the case back, or recorded the
    # manager's decision; the agent looks at the case afresh.
    HANDED_BACK = "handed_back"
    DECISION_RECORDED_BY_STAFF = "decision_recorded_by_staff"
    CHECK_NOW = "check_now"  # step 2 (S8, S12): staff asked the agent to look now


REPLY_FROM = "reply_from_"


def reply_from(role) -> str:
    return f"{REPLY_FROM}{role.value}"


class DeadlineState(StrEnum):
    PENDING = "pending"
    FIRED = "fired"
    CANCELLED = "cancelled"


class CaseDeadline(Record):
    """A wake-up saved with the case; while pending, nothing runs (M13)."""

    deadline_id: UUID = Field(default_factory=uuid4)
    case_id: UUID
    kind: DeadlineKind
    thread_id: UUID | None = None
    due_at: Timestamp
    created_at: Timestamp
    state: DeadlineState = DeadlineState.PENDING
    resolved_at: Timestamp | None = None
    note: Text | None = None
    attempt: int = Field(default=0, strict=True, ge=0)
    # A wake resuming a scheduled check keeps the check's contact hours across retries.
    scheduled_follow_up: bool = False
    # Tracing 2d: the step that scheduled it ("trace_id:span_id"), so the later work links
    # back. Absent from the saved form when unset, so older records stay unchanged.
    trace_link: Text | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_link(self, handler):
        data = handler(self)
        if data.get("trace_link") is None:
            data.pop("trace_link", None)
        if not self.scheduled_follow_up:
            data.pop("scheduled_follow_up", None)
        return data

    @model_validator(mode="after")
    def check_state(self) -> Self:
        if (self.state == DeadlineState.PENDING) != (self.resolved_at is None):
            raise ValueError("only a fired or cancelled deadline has a resolution time")
        return self


class ProposalState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    CHANGED = "changed"
    DECLINED = "declined"


class CaseProposal(Record):
    """A solution put to the Branch Manager (M1, M22). The manager decides and applies it.

    Silence is never a decision: every decided proposal cites the manager's own words. Staff may
    record the decision for the manager (M155): by picking the manager's saved message, or by typing
    words heard another way, such as a phone call (`heard_by_phone`, with no saved message). Either
    way `recorded_by` holds the typed staff name, a record rather than proof of who acted.
    """

    proposal_id: UUID = Field(default_factory=uuid4)
    case_id: UUID
    text: Text
    what_happened: Text
    proposed_solution: Text
    claim_ids: tuple[UUID, ...]
    created_at: Timestamp
    state: ProposalState = ProposalState.PENDING
    decided_by: Text | None = None
    decided_at: Timestamp | None = None
    decision_message_id: UUID | None = None
    decision_words: Text | None = None
    # Company steps at the decision: a later step counts as new evidence.
    decided_at_step: int | None = Field(default=None, strict=True, ge=0)
    recorded_by: Text | None = None
    heard_by_phone: bool = False

    @model_validator(mode="after")
    def check_decision(self) -> Self:
        cited = self.decision_message_id is not None or (
            self.heard_by_phone and self.recorded_by is not None
        )
        values = (self.decided_by, self.decided_at, self.decision_words)
        decided = self.state != ProposalState.PENDING
        if decided:
            if not (all(value is not None for value in values) and cited):
                raise ValueError("a decision needs its person, time, message and words")
            if self.heard_by_phone and self.decision_message_id is not None:
                raise ValueError("a decision heard by phone cites no saved message")
        elif (
            any(value is not None for value in values)
            or self.decision_message_id is not None
            or self.recorded_by is not None
            or self.heard_by_phone
        ):
            raise ValueError("a decision needs its person, time, message and words")
        return self


class CommitmentState(StrEnum):
    AWAITING = "awaiting"
    WILL_APPLY = "will_apply"
    WILL_NOT = "will_not"
    NO_ANSWER = "no_answer"


class DecisionCommitment(Record):
    """Whether someone asked to act on a decision says they will (M32-M34).

    An answer is that person's claim, not proof the work happened. Only a company step or the
    manager closes the case (M11).
    """

    proposal_id: UUID
    case_id: UUID
    thread_id: UUID
    role: CoordinationRole
    decision_message_id: UUID
    asked_at: Timestamp
    state: CommitmentState = CommitmentState.AWAITING
    answered_at: Timestamp | None = None
    source_message_id: UUID | None = None
    words: Text | None = None

    @model_validator(mode="after")
    def check_answer(self) -> Self:
        answered = self.state in (CommitmentState.WILL_APPLY, CommitmentState.WILL_NOT)
        values = (self.answered_at, self.source_message_id, self.words)
        if answered != all(value is not None for value in values) or (
            not answered and any(value is not None for value in values)
        ):
            raise ValueError("an answer needs its time, message and exact words")
        return self


class CauseState(StrEnum):
    OPEN = "open"
    SUPPORTED = "supported"
    RULED_OUT = "ruled_out"


class CaseEvidence(Record):
    """Something code established for this case: a record's values or a comparison (M45).

    It says what the record held or how two values relate, not that a record is right.
    """

    case_id: UUID
    kind: Text
    summary: Text
    recorded_at: Timestamp


class CaseCause(Record):
    """One possible cause in the agent's working theory; its conclusion, never a fact.

    Supported or ruled out needs cited evidence, a claim or a company step.
    """

    case_id: UUID
    number: int = Field(strict=True, gt=0)
    description: Text
    state: CauseState = CauseState.OPEN
    evidence_refs: tuple[Text, ...] = ()
    note: Text | None = None
    updated_at: Timestamp

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        if self.state != CauseState.OPEN and not self.evidence_refs:
            raise ValueError("a supported or ruled out cause needs cited evidence")
        return self


class CaseTraceEvent(Record):
    """One step of how a case went: model decisions, tool calls, results and cost (M9)."""

    case_id: UUID
    kind: Text
    data: dict
    recorded_at: Timestamp
