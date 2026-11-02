"""Durable Stage 4 cases, threads, claims, messages, deadlines, proposals, trace (schema 9).

Merchant scope applies to every case read and write; a person's thread can span cases and
merchants, so what a thread may touch is limited to the cases it participates in. Audit
entries hold codes and references, never message text. Deciding who may be contacted about
what, beyond participation, belongs to the agent's checks.
"""

import re
from datetime import datetime
from uuid import UUID, uuid4

from wasel_core.domain.coordination import (
    CaseClaim,
    CaseDeadline,
    CaseParticipant,
    CaseProposal,
    CaseTraceEvent,
    CommitmentState,
    CoordinationCase,
    CoordinationRole,
    DeadlineState,
    DecisionCommitment,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    PersonThread,
    ProposalState,
)
from wasel_core.domain.memory import AuditEntry
from wasel_core.domain.messaging import MessageRecipient, TextMessage
from wasel_core.memory.cases import insert_audit
from wasel_core.memory.database import (
    InvalidMemory,
    MemoryConflict,
    MemoryNotFound,
    SQLiteDatabase,
)
from wasel_core.memory.operations import decode, timestamp

INBOUND, OUTBOUND = "inbound", "outbound"


def _instant(at: datetime) -> str:
    # Fixed width, so stored instants compare correctly as text.
    return timestamp(at).isoformat(timespec="microseconds")


def names_order(text: str, number: str) -> bool:
    # Whole number only: one order's number can be the start of another's.
    return re.search(rf"(?<![\w-]){re.escape(number)}(?![\w-])", text) is not None


class SQLiteCoordinationStore:
    def __init__(self, database: SQLiteDatabase, *, actor_reference="storage:unattributed"):
        self.database = database
        self.actor_reference = actor_reference

    def _audit(self, con, merchant_id, action, subject, outcome="saved"):
        insert_audit(
            con,
            AuditEntry(
                merchant_id=merchant_id,
                actor_reference=self.actor_reference,
                action=action,
                subject_reference=str(subject),
                outcome=str(outcome),
            ),
        )

    # Cases

    def _decode_case(self, row) -> CoordinationCase:
        case = decode(CoordinationCase, row["payload"])
        if (
            str(case.case_id) != row["case_id"]
            or case.merchant_id != row["merchant_id"]
            or case.company_order_number != row["company_order_number"]
            or case.trigger_reference != row["trigger_reference"]
            or case.is_open != (row["closed_at"] is None)
        ):
            raise InvalidMemory("stored coordination case identity mismatch")
        return case

    def _case(self, con, merchant_id, case_id) -> CoordinationCase:
        row = con.execute(
            "SELECT * FROM coordination_cases WHERE case_id=? AND merchant_id=?",
            (str(case_id), merchant_id),
        ).fetchone()
        if row is None:
            raise MemoryNotFound("coordination case absent in supplied merchant scope")
        return self._decode_case(row)

    def open_case(self, case: CoordinationCase) -> tuple[CoordinationCase, bool]:
        """Save a new case; a repeated trigger reference returns the saved case unchanged."""
        case = CoordinationCase.model_validate_json(case.model_dump_json())
        if not case.is_open:
            raise ValueError("a new coordination case must be open")
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_cases WHERE merchant_id=? AND trigger_reference=?",
                (case.merchant_id, case.trigger_reference),
            ).fetchone()
            if row is not None:
                return self._decode_case(row), False
            con.execute(
                "INSERT INTO coordination_cases VALUES (?,?,?,?,?,?)",
                (
                    str(case.case_id),
                    case.merchant_id,
                    case.company_order_number,
                    case.trigger_reference,
                    None,
                    case.model_dump_json(),
                ),
            )
            self._audit(con, case.merchant_id, "coordination.case_opened", case.case_id)
        return case, True

    def load_case(self, merchant_id: str, case_id: UUID) -> CoordinationCase:
        with self.database.transaction() as con:
            return self._case(con, merchant_id, case_id)

    def close_case(
        self, merchant_id: str, case_id: UUID, *, closed_by: str, reason: str, at: datetime
    ) -> CoordinationCase:
        """Close once, cancelling the case's pending deadlines in the same transaction."""
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            if not case.is_open:
                raise MemoryConflict("coordination case is already closed")
            closed = CoordinationCase.model_validate(
                case.model_dump()
                | {"closed_by": closed_by, "closed_at": timestamp(at), "closure_reason": reason}
            )
            con.execute(
                "UPDATE coordination_cases SET closed_at=?,payload=? WHERE case_id=?",
                (_instant(at), closed.model_dump_json(), str(case_id)),
            )
            self._cancel_deadlines(con, case, at, None)
            self._audit(con, merchant_id, "coordination.case_closed", case_id)
        return closed

    def _replace_case(self, con, case: CoordinationCase) -> None:
        con.execute(
            "UPDATE coordination_cases SET payload=? WHERE case_id=?",
            (case.model_dump_json(), str(case.case_id)),
        )

    def note_seen_step(self, merchant_id: str, case_id: UUID, step: int) -> None:
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            if step != case.last_seen_step:
                self._replace_case(con, case.model_copy(update={"last_seen_step": step}))

    def flag_case(
        self, merchant_id: str, case_id: UUID, *, reason: str, at: datetime
    ) -> CoordinationCase:
        """Mark an open case as needing a person. The first reason and time stay."""
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            if not case.is_open or case.flagged_at is not None:
                return case
            flagged = CoordinationCase.model_validate(
                case.model_dump() | {"flagged_at": timestamp(at), "flag_reason": reason}
            )
            self._replace_case(con, flagged)
            self._audit(con, merchant_id, "coordination.case_flagged", case_id)
        return flagged

    def clear_flag(self, merchant_id: str, case_id: UUID) -> None:
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            if case.flagged_at is not None:
                cleared = {"flagged_at": None, "flag_reason": None}
                self._replace_case(con, case.model_copy(update=cleared))
                self._audit(con, merchant_id, "coordination.flag_cleared", case_id)

    def order_numbers_except(self, number: str) -> tuple[str, ...]:
        """Every other order WASEL holds a case for, so a message cannot name one by mistake."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT DISTINCT company_order_number FROM coordination_cases "
                "WHERE company_order_number<>?",
                (number,),
            ).fetchall()
            return tuple(row["company_order_number"] for row in rows)

    # Threads and participants

    def _decode_thread(self, row) -> PersonThread:
        thread = decode(PersonThread, row["payload"])
        if (
            str(thread.thread_id) != row["thread_id"]
            or thread.recipient.channel != row["channel"]
            or thread.recipient.recipient_reference != row["recipient_reference"]
        ):
            raise InvalidMemory("stored person thread identity mismatch")
        return thread

    def _thread(self, con, thread_id) -> PersonThread:
        row = con.execute(
            "SELECT * FROM coordination_threads WHERE thread_id=?", (str(thread_id),)
        ).fetchone()
        if row is None:
            raise MemoryNotFound("person thread absent")
        return self._decode_thread(row)

    def thread_for(self, recipient: MessageRecipient, *, at: datetime) -> PersonThread:
        """The person's one thread, created the first time they are needed (M16)."""
        recipient = MessageRecipient.model_validate_json(recipient.model_dump_json())
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_threads WHERE channel=? AND recipient_reference=?",
                (recipient.channel, recipient.recipient_reference),
            ).fetchone()
            if row is not None:
                return self._decode_thread(row)
            thread = PersonThread(recipient=recipient, created_at=at)
            con.execute(
                "INSERT INTO coordination_threads VALUES (?,?,?,?)",
                (
                    str(thread.thread_id),
                    recipient.channel,
                    recipient.recipient_reference,
                    thread.model_dump_json(),
                ),
            )
        return thread

    def find_thread(self, recipient: MessageRecipient) -> PersonThread | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT * FROM coordination_threads WHERE channel=? AND recipient_reference=?",
                (recipient.channel, recipient.recipient_reference),
            ).fetchone()
            return None if row is None else self._decode_thread(row)

    def load_thread(self, thread_id: UUID) -> PersonThread:
        with self.database.transaction() as con:
            return self._thread(con, thread_id)

    def _participant(self, con, case_id, thread_id) -> CaseParticipant | None:
        row = con.execute(
            "SELECT payload FROM coordination_participants WHERE case_id=? AND thread_id=?",
            (str(case_id), str(thread_id)),
        ).fetchone()
        if row is None:
            return None
        record = decode(CaseParticipant, row["payload"])
        if record.case_id != case_id or record.thread_id != thread_id:
            raise InvalidMemory("stored case participant identity mismatch")
        return record

    def add_participant(
        self,
        merchant_id: str,
        case_id: UUID,
        thread_id: UUID,
        role: CoordinationRole,
        *,
        at: datetime,
    ) -> CaseParticipant:
        """Add a person to a case; the same role again is harmless, another is a conflict."""
        with self.database.transaction(write=True) as con:
            self._case(con, merchant_id, case_id)
            self._thread(con, thread_id)
            current = self._participant(con, case_id, thread_id)
            if current is not None:
                if current.role != role:
                    raise MemoryConflict("person already has another role in this case")
                return current
            record = CaseParticipant(case_id=case_id, thread_id=thread_id, role=role, added_at=at)
            con.execute(
                "INSERT INTO coordination_participants VALUES (?,?,?)",
                (str(case_id), str(thread_id), record.model_dump_json()),
            )
            self._audit(con, merchant_id, "coordination.participant_added", case_id, role)
        return record

    def participants(self, merchant_id: str, case_id: UUID) -> tuple[CaseParticipant, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT thread_id FROM coordination_participants WHERE case_id=? ORDER BY rowid",
                (str(case_id),),
            ).fetchall()
            return tuple(self._participant(con, case_id, UUID(row["thread_id"])) for row in rows)

    def open_cases_for_thread(self, thread_id: UUID) -> tuple[CoordinationCase, ...]:
        """Only the open cases this person takes part in, oldest first."""
        with self.database.transaction() as con:
            self._thread(con, thread_id)
            rows = con.execute(
                "SELECT c.* FROM coordination_cases c JOIN coordination_participants p "
                "ON p.case_id=c.case_id WHERE p.thread_id=? AND c.closed_at IS NULL "
                "ORDER BY c.rowid",
                (str(thread_id),),
            ).fetchall()
            return tuple(self._decode_case(row) for row in rows)

    # Messages

    def _decode_message(self, row) -> InboundMessage | OutboundMessage:
        if row["direction"] == INBOUND:
            message = decode(InboundMessage, row["payload"])
            state = None
        elif row["direction"] == OUTBOUND:
            message = decode(OutboundMessage, row["payload"])
            state = message.state
        else:
            raise InvalidMemory("stored message direction is unknown")
        if (
            str(message.message_id) != row["message_id"]
            or str(message.thread_id) != row["thread_id"]
            or message.dedupe_key != row["dedupe_key"]
            or state != row["state"]
        ):
            raise InvalidMemory("stored message identity mismatch")
        return message

    def _linked_cases(self, con, message_id) -> set[UUID]:
        rows = con.execute(
            "SELECT case_id FROM coordination_message_cases WHERE message_id=?",
            (str(message_id),),
        )
        return {UUID(row["case_id"]) for row in rows}

    def claim_outbound(
        self,
        thread_id: UUID,
        cases: tuple[tuple[str, UUID], ...],
        text: str,
        *,
        dedupe_key: str,
        at: datetime,
    ) -> tuple[OutboundMessage, bool]:
        """Save a message before it is sent. False means an earlier claim stands: do not send.

        Every case must be open, include this person and be named in the text (M16). `cases`
        is (merchant id, case id) pairs, since one message can serve several cases.
        """
        if not cases:
            raise ValueError("an outbound message must belong to at least one case")
        if len({case_id for _, case_id in cases}) != len(cases):
            raise ValueError("an outbound message cannot name a case twice")
        with self.database.transaction(write=True) as con:
            thread = self._thread(con, thread_id)
            row = con.execute(
                "SELECT * FROM coordination_messages WHERE thread_id=? AND direction=? "
                "AND dedupe_key=?",
                (str(thread_id), OUTBOUND, dedupe_key),
            ).fetchone()
            if row is not None:
                message = self._decode_message(row)
                wanted = {case_id for _, case_id in cases}
                if (
                    message.request.text != text
                    or self._linked_cases(con, message.message_id) != wanted
                ):
                    raise MemoryConflict("dedupe key already used for a different message")
                return message, False
            for merchant_id, case_id in cases:
                case = self._case(con, merchant_id, case_id)
                if not case.is_open:
                    raise MemoryConflict("cannot message about a closed case")
                if self._participant(con, case_id, thread_id) is None:
                    raise MemoryConflict("person is not part of this case")
                if not names_order(text, case.company_order_number):
                    raise ValueError("every agent message must name its order number")
            message = OutboundMessage(
                thread_id=thread_id,
                request=TextMessage(
                    message_reference=uuid4(),
                    recipient=thread.recipient,
                    text=text,
                    conversation_id=thread_id,
                ),
                dedupe_key=dedupe_key,
                claimed_at=at,
            )
            con.execute(
                "INSERT INTO coordination_messages (message_id,thread_id,direction,dedupe_key,"
                "state,payload) VALUES (?,?,?,?,?,?)",
                (
                    str(message.message_id),
                    str(thread_id),
                    OUTBOUND,
                    dedupe_key,
                    message.state,
                    message.model_dump_json(),
                ),
            )
            for merchant_id, case_id in cases:
                con.execute(
                    "INSERT INTO coordination_message_cases VALUES (?,?,NULL)",
                    (str(message.message_id), str(case_id)),
                )
                self._audit(con, merchant_id, "coordination.message_claimed", message.message_id)
        return message, True

    def record_send_outcome(self, message: OutboundMessage) -> OutboundMessage:
        """Replace a claimed message with its outcome, once."""
        message = OutboundMessage.model_validate_json(message.model_dump_json())
        if message.state == OutboundState.CLAIMED:
            raise ValueError("outcome must be sent, failed or unknown")
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_messages WHERE message_id=?",
                (str(message.message_id),),
            ).fetchone()
            if row is None:
                raise MemoryNotFound("claimed message absent")
            current = self._decode_message(row)
            if not isinstance(current, OutboundMessage) or current.state != OutboundState.CLAIMED:
                raise MemoryConflict("message outcome already recorded")
            outcome_fields = {"state", "send_result", "detail"}
            if current.model_dump(exclude=outcome_fields) != message.model_dump(
                exclude=outcome_fields
            ):
                raise MemoryConflict("outcome does not match the claimed message")
            con.execute(
                "UPDATE coordination_messages SET state=?,payload=? WHERE message_id=?",
                (message.state, message.model_dump_json(), str(message.message_id)),
            )
            for link in con.execute(
                "SELECT c.merchant_id FROM coordination_message_cases l JOIN coordination_cases c "
                "ON c.case_id=l.case_id WHERE l.message_id=?",
                (str(message.message_id),),
            ).fetchall():
                self._audit(
                    con,
                    link["merchant_id"],
                    "coordination.message_outcome",
                    message.message_id,
                    message.state,
                )
        return message

    def outbound_by_key(self, thread_id: UUID, dedupe_key: str) -> OutboundMessage | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT * FROM coordination_messages WHERE thread_id=? AND direction=? "
                "AND dedupe_key=?",
                (str(thread_id), OUTBOUND, dedupe_key),
            ).fetchone()
            return None if row is None else self._decode_message(row)

    def unresolved_outbound(self) -> tuple[OutboundMessage, ...]:
        """Claims with no recorded outcome, such as after a crash. Never resend these."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM coordination_messages WHERE direction=? AND state=? "
                "ORDER BY sequence",
                (OUTBOUND, OutboundState.CLAIMED),
            ).fetchall()
            return tuple(self._decode_message(row) for row in rows)

    def record_inbound(
        self, thread_id: UUID, text: str, *, dedupe_key: str, at: datetime
    ) -> tuple[InboundMessage, bool]:
        """Save a person's message in arrival order; a repeated delivery is saved once."""
        with self.database.transaction(write=True) as con:
            self._thread(con, thread_id)
            row = con.execute(
                "SELECT * FROM coordination_messages WHERE thread_id=? AND direction=? "
                "AND dedupe_key=?",
                (str(thread_id), INBOUND, dedupe_key),
            ).fetchone()
            if row is not None:
                return self._decode_message(row), False
            message = InboundMessage(
                thread_id=thread_id, text=text, dedupe_key=dedupe_key, received_at=at
            )
            con.execute(
                "INSERT INTO coordination_messages (message_id,thread_id,direction,dedupe_key,"
                "state,payload) VALUES (?,?,?,?,NULL,?)",
                (
                    str(message.message_id),
                    str(thread_id),
                    INBOUND,
                    dedupe_key,
                    message.model_dump_json(),
                ),
            )
        return message, True

    def attach_inbound(
        self, merchant_id: str, case_id: UUID, message_id: UUID, *, excerpt: str | None = None
    ) -> None:
        """Link a saved reply to an open case of its sender, optionally by its exact words.

        A reply refused here stays saved on the thread. It only does not join the case.
        """
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            row = con.execute(
                "SELECT * FROM coordination_messages WHERE message_id=?", (str(message_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("message absent")
            message = self._decode_message(row)
            if not isinstance(message, InboundMessage):
                raise ValueError("only an inbound message can be attached")
            if not case.is_open:
                raise MemoryConflict("cannot attach a reply to a closed case")
            if self._participant(con, case_id, message.thread_id) is None:
                raise MemoryConflict("person is not part of this case")
            if excerpt is not None and (not excerpt.strip() or excerpt not in message.text):
                raise ValueError("excerpt must be exact words from the message")
            link = con.execute(
                "SELECT excerpt FROM coordination_message_cases WHERE message_id=? AND case_id=?",
                (str(message_id), str(case_id)),
            ).fetchone()
            if link is not None:
                if link["excerpt"] != excerpt:
                    raise MemoryConflict("reply is already attached with other words")
                return
            con.execute(
                "INSERT INTO coordination_message_cases VALUES (?,?,?)",
                (str(message_id), str(case_id), excerpt),
            )
            self._audit(con, merchant_id, "coordination.reply_attached", message_id)

    def case_messages(
        self, merchant_id: str, case_id: UUID
    ) -> tuple[InboundMessage | OutboundMessage, ...]:
        """Only messages linked to this case, even when their threads hold others."""
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT m.* FROM coordination_messages m JOIN coordination_message_cases l "
                "ON l.message_id=m.message_id WHERE l.case_id=? ORDER BY m.sequence",
                (str(case_id),),
            ).fetchall()
            return tuple(self._decode_message(row) for row in rows)

    def thread_messages(self, thread_id: UUID) -> tuple[InboundMessage | OutboundMessage, ...]:
        with self.database.transaction() as con:
            self._thread(con, thread_id)
            rows = con.execute(
                "SELECT * FROM coordination_messages WHERE thread_id=? ORDER BY sequence",
                (str(thread_id),),
            ).fetchall()
            return tuple(self._decode_message(row) for row in rows)

    # Claims

    def add_claim(self, merchant_id: str, claim: CaseClaim) -> CaseClaim:
        """Save what someone said. A cited message must be theirs and attached to this case."""
        claim = CaseClaim.model_validate_json(claim.model_dump_json())
        with self.database.transaction(write=True) as con:
            self._case(con, merchant_id, claim.case_id)
            if claim.source_message_id is not None:
                row = con.execute(
                    "SELECT * FROM coordination_messages WHERE message_id=?",
                    (str(claim.source_message_id),),
                ).fetchone()
                if row is None:
                    raise MemoryNotFound("cited message absent")
                message = self._decode_message(row)
                if not isinstance(message, InboundMessage):
                    raise ValueError("a claim can only cite a message from a person")
                if claim.case_id not in self._linked_cases(con, message.message_id):
                    raise MemoryConflict("cited message is not attached to this case")
                speaker = self._thread(con, message.thread_id).recipient.recipient_reference
                if claim.statement.actor_reference != speaker:
                    raise MemoryConflict("claim must be attributed to the message's sender")
                participant = self._participant(con, claim.case_id, message.thread_id)
                if participant is None or participant.role != claim.role:
                    raise MemoryConflict("claim role must match the sender's role in this case")
            con.execute(
                "INSERT INTO coordination_claims (claim_id,case_id,payload) VALUES (?,?,?)",
                (str(claim.claim_id), str(claim.case_id), claim.model_dump_json()),
            )
            self._audit(con, merchant_id, "coordination.claim_saved", claim.case_id, claim.role)
        return claim

    def case_claims(self, merchant_id: str, case_id: UUID) -> tuple[CaseClaim, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT payload FROM coordination_claims WHERE case_id=? ORDER BY sequence",
                (str(case_id),),
            ).fetchall()
            claims = tuple(decode(CaseClaim, row["payload"]) for row in rows)
            if any(claim.case_id != case_id for claim in claims):
                raise InvalidMemory("stored claim belongs to another case")
            return claims

    # Deadlines

    def _decode_deadline(self, row) -> CaseDeadline:
        deadline = decode(CaseDeadline, row["payload"])
        if (
            str(deadline.deadline_id) != row["deadline_id"]
            or str(deadline.case_id) != row["case_id"]
            or deadline.state != row["state"]
        ):
            raise InvalidMemory("stored deadline identity mismatch")
        return deadline

    def schedule_deadline(
        self, merchant_id: str, deadline: CaseDeadline
    ) -> tuple[CaseDeadline, bool]:
        """Save a wake-up; the same pending kind for the same person returns the existing one."""
        deadline = CaseDeadline.model_validate_json(deadline.model_dump_json())
        if deadline.state != DeadlineState.PENDING:
            raise ValueError("a new deadline must be pending")
        thread = None if deadline.thread_id is None else str(deadline.thread_id)
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, deadline.case_id)
            if not case.is_open:
                raise MemoryConflict("cannot schedule a deadline on a closed case")
            if (
                thread is not None
                and self._participant(con, case.case_id, deadline.thread_id) is None
            ):
                raise MemoryConflict("person is not part of this case")
            row = con.execute(
                "SELECT * FROM coordination_deadlines WHERE case_id=? AND kind=? "
                "AND COALESCE(thread_id,'')=? AND state='pending'",
                (str(deadline.case_id), deadline.kind, thread or ""),
            ).fetchone()
            if row is not None:
                return self._decode_deadline(row), False
            con.execute(
                "INSERT INTO coordination_deadlines VALUES (?,?,?,?,?,?,?)",
                (
                    str(deadline.deadline_id),
                    str(deadline.case_id),
                    deadline.kind,
                    thread,
                    _instant(deadline.due_at),
                    deadline.state,
                    deadline.model_dump_json(),
                ),
            )
            self._audit(con, merchant_id, "coordination.deadline_set", case.case_id, deadline.kind)
        return deadline, True

    def due_deadlines(self, at: datetime) -> tuple[CaseDeadline, ...]:
        """Pending deadlines due by this instant, soonest first, for a trusted waking loop."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM coordination_deadlines WHERE state='pending' AND due_at<=? "
                "ORDER BY due_at,rowid",
                (_instant(at),),
            ).fetchall()
            return tuple(self._decode_deadline(row) for row in rows)

    def fire_deadline(self, merchant_id: str, deadline_id: UUID, *, at: datetime) -> bool:
        """Take a due deadline once. False means someone already handled or cancelled it."""
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_deadlines WHERE deadline_id=?", (str(deadline_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("deadline absent")
            deadline = self._decode_deadline(row)
            self._case(con, merchant_id, deadline.case_id)
            if deadline.state != DeadlineState.PENDING:
                return False
            if timestamp(at) < deadline.due_at:
                raise MemoryConflict("deadline is not due yet")
            self._resolve_deadline(con, deadline, DeadlineState.FIRED, at)
            self._audit(con, merchant_id, "coordination.deadline_fired", deadline.case_id)
        return True

    def _resolve_deadline(self, con, deadline, state, at) -> None:
        resolved = CaseDeadline.model_validate(
            deadline.model_dump() | {"state": state, "resolved_at": timestamp(at)}
        )
        con.execute(
            "UPDATE coordination_deadlines SET state=?,payload=? WHERE deadline_id=?",
            (state, resolved.model_dump_json(), str(deadline.deadline_id)),
        )

    def _cancel_deadlines(self, con, case, at, thread_id) -> int:
        rows = con.execute(
            "SELECT * FROM coordination_deadlines WHERE case_id=? AND state='pending'",
            (str(case.case_id),),
        ).fetchall()
        deadlines = [self._decode_deadline(row) for row in rows]
        chosen = [d for d in deadlines if thread_id is None or d.thread_id == thread_id]
        for deadline in chosen:
            self._resolve_deadline(con, deadline, DeadlineState.CANCELLED, at)
        return len(chosen)

    def cancel_deadlines(
        self, merchant_id: str, case_id: UUID, *, at: datetime, thread_id: UUID | None = None
    ) -> int:
        """Cancel the case's pending deadlines, or only those waiting on one person."""
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            count = self._cancel_deadlines(con, case, at, thread_id)
            if count:
                self._audit(con, merchant_id, "coordination.deadlines_cancelled", case_id)
        return count

    def due_work(self, at: datetime) -> tuple[tuple[CaseDeadline, CoordinationCase], ...]:
        """Due deadlines with their cases, for the trusted waking loop."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM coordination_deadlines WHERE state='pending' AND due_at<=? "
                "ORDER BY due_at,rowid",
                (_instant(at),),
            ).fetchall()
            work = []
            for row in rows:
                deadline = self._decode_deadline(row)
                case_row = con.execute(
                    "SELECT * FROM coordination_cases WHERE case_id=?", (row["case_id"],)
                ).fetchone()
                work.append((deadline, self._decode_case(case_row)))
            return tuple(work)

    def cancel_deadline(self, merchant_id: str, deadline_id: UUID, *, at: datetime) -> None:
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_deadlines WHERE deadline_id=?", (str(deadline_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("deadline absent")
            deadline = self._decode_deadline(row)
            self._case(con, merchant_id, deadline.case_id)
            if deadline.state == DeadlineState.PENDING:
                self._resolve_deadline(con, deadline, DeadlineState.CANCELLED, at)

    def case_deadlines(self, merchant_id: str, case_id: UUID) -> tuple[CaseDeadline, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT * FROM coordination_deadlines WHERE case_id=? ORDER BY rowid",
                (str(case_id),),
            ).fetchall()
            return tuple(self._decode_deadline(row) for row in rows)

    # Proposals

    def _decode_proposal(self, row) -> CaseProposal:
        proposal = decode(CaseProposal, row["payload"])
        if (
            str(proposal.proposal_id) != row["proposal_id"]
            or str(proposal.case_id) != row["case_id"]
            or proposal.state != row["state"]
        ):
            raise InvalidMemory("stored proposal identity mismatch")
        return proposal

    def save_proposal(self, merchant_id: str, proposal: CaseProposal) -> CaseProposal:
        """Save a new pending proposal; a second pending one in a case is a conflict."""
        proposal = CaseProposal.model_validate_json(proposal.model_dump_json())
        if proposal.state != ProposalState.PENDING:
            raise ValueError("a new proposal must be pending")
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, proposal.case_id)
            if not case.is_open:
                raise MemoryConflict("cannot propose on a closed case")
            con.execute(
                "INSERT INTO coordination_proposals VALUES (?,?,?,?)",
                (
                    str(proposal.proposal_id),
                    str(proposal.case_id),
                    proposal.state,
                    proposal.model_dump_json(),
                ),
            )
            self._audit(con, merchant_id, "coordination.proposal_saved", proposal.proposal_id)
        return proposal

    def case_proposals(self, merchant_id: str, case_id: UUID) -> tuple[CaseProposal, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT * FROM coordination_proposals WHERE case_id=? ORDER BY rowid",
                (str(case_id),),
            ).fetchall()
            return tuple(self._decode_proposal(row) for row in rows)

    def decide_proposal(
        self,
        merchant_id: str,
        proposal_id: UUID,
        *,
        state: ProposalState,
        decided_by: str,
        decision_message_id: UUID,
        decision_words: str,
        decided_at_step: int,
        at: datetime,
    ) -> CaseProposal:
        """Record the manager's decision once, citing the manager's saved message."""
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_proposals WHERE proposal_id=?", (str(proposal_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("proposal absent")
            proposal = self._decode_proposal(row)
            self._case(con, merchant_id, proposal.case_id)
            if proposal.state != ProposalState.PENDING:
                raise MemoryConflict("proposal already decided")
            decided = CaseProposal.model_validate(
                proposal.model_dump()
                | {
                    "state": state,
                    "decided_by": decided_by,
                    "decided_at": timestamp(at),
                    "decision_message_id": decision_message_id,
                    "decision_words": decision_words,
                    "decided_at_step": decided_at_step,
                }
            )
            con.execute(
                "UPDATE coordination_proposals SET state=?,payload=? WHERE proposal_id=?",
                (decided.state, decided.model_dump_json(), str(proposal_id)),
            )
            self._audit(con, merchant_id, "coordination.proposal_decided", proposal_id, state)
        return decided

    # Commitments

    def _decode_commitment(self, row) -> DecisionCommitment:
        record = decode(DecisionCommitment, row["payload"])
        if (
            str(record.proposal_id) != row["proposal_id"]
            or str(record.thread_id) != row["thread_id"]
            or str(record.case_id) != row["case_id"]
            or record.state != row["state"]
        ):
            raise InvalidMemory("stored commitment identity mismatch")
        return record

    def save_commitment(self, merchant_id: str, record: DecisionCommitment) -> DecisionCommitment:
        """Start waiting for someone's answer; asking again keeps the first record."""
        record = DecisionCommitment.model_validate_json(record.model_dump_json())
        with self.database.transaction(write=True) as con:
            self._case(con, merchant_id, record.case_id)
            row = con.execute(
                "SELECT * FROM coordination_commitments WHERE proposal_id=? AND thread_id=?",
                (str(record.proposal_id), str(record.thread_id)),
            ).fetchone()
            if row is not None:
                return self._decode_commitment(row)
            con.execute(
                "INSERT INTO coordination_commitments VALUES (?,?,?,?,?)",
                (
                    str(record.proposal_id),
                    str(record.thread_id),
                    str(record.case_id),
                    record.state,
                    record.model_dump_json(),
                ),
            )
            self._audit(con, merchant_id, "coordination.commitment_asked", record.case_id)
        return record

    def settle_commitment(
        self,
        merchant_id: str,
        record: DecisionCommitment,
        *,
        state: CommitmentState,
        at: datetime | None = None,
        source_message_id: UUID | None = None,
        words: str | None = None,
    ) -> DecisionCommitment:
        """Replace a waiting record once with its answer, or with no answer."""
        with self.database.transaction(write=True) as con:
            self._case(con, merchant_id, record.case_id)
            row = con.execute(
                "SELECT * FROM coordination_commitments WHERE proposal_id=? AND thread_id=?",
                (str(record.proposal_id), str(record.thread_id)),
            ).fetchone()
            if row is None:
                raise MemoryNotFound("commitment absent")
            current = self._decode_commitment(row)
            # A real answer after silence still replaces no_answer; nothing replaces an answer.
            if current.state not in (CommitmentState.AWAITING, CommitmentState.NO_ANSWER):
                raise MemoryConflict("commitment already answered")
            answered = DecisionCommitment.model_validate(
                current.model_dump()
                | {
                    "state": state,
                    "answered_at": timestamp(at) if at is not None else None,
                    "source_message_id": source_message_id,
                    "words": words,
                }
            )
            con.execute(
                "UPDATE coordination_commitments SET state=?,payload=? "
                "WHERE proposal_id=? AND thread_id=?",
                (
                    answered.state,
                    answered.model_dump_json(),
                    str(record.proposal_id),
                    str(record.thread_id),
                ),
            )
            self._audit(con, merchant_id, "coordination.commitment_settled", record.case_id, state)
        return answered

    def case_commitments(self, merchant_id: str, case_id: UUID) -> tuple[DecisionCommitment, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT * FROM coordination_commitments WHERE case_id=? ORDER BY rowid",
                (str(case_id),),
            ).fetchall()
            return tuple(self._decode_commitment(row) for row in rows)

    # Trace

    def add_trace(self, merchant_id: str, event: CaseTraceEvent) -> None:
        event = CaseTraceEvent.model_validate_json(event.model_dump_json())
        with self.database.transaction(write=True) as con:
            self._case(con, merchant_id, event.case_id)
            con.execute(
                "INSERT INTO coordination_trace (case_id,payload) VALUES (?,?)",
                (str(event.case_id), event.model_dump_json()),
            )

    def case_trace(self, merchant_id: str, case_id: UUID) -> tuple[CaseTraceEvent, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT payload FROM coordination_trace WHERE case_id=? ORDER BY sequence",
                (str(case_id),),
            ).fetchall()
            return tuple(decode(CaseTraceEvent, row["payload"]) for row in rows)
