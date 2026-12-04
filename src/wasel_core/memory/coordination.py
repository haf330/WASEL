"""Durable Stage 4 cases, threads, claims, messages, deadlines, proposals, trace and triggers.

Merchant scope applies to every case read and write; a person's thread can span cases and
merchants, so what a thread may touch is limited to the cases it participates in. Audit
entries hold codes and references, never message text. Deciding who may be contacted about
what, beyond participation, belongs to the agent's checks.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from wasel_core import tracing
from wasel_core.domain.coordination import (
    CLOCK_TRIGGERS,
    REPLY_FROM,
    CancellationRejection,
    CaseCause,
    CaseClaim,
    CaseDeadline,
    CaseEvidence,
    CaseParticipant,
    CaseProposal,
    CaseTraceEvent,
    CaseTriggerRecord,
    CommitmentState,
    CoordinationCase,
    CoordinationRole,
    CoordinationTrigger,
    DeadlineKind,
    DeadlineState,
    DecisionCommitment,
    DelayWatch,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    PersonThread,
    ProposalState,
    WakeReason,
    reply_from,
)
from wasel_core.domain.exceptions import AttributedStatement
from wasel_core.domain.memory import AuditEntry
from wasel_core.domain.messaging import MessageRecipient, TextMessage
from wasel_core.domain.order_references import answers_with_order, hide_order, names_order
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory, MemoryConflict, MemoryNotFound
from wasel_core.memory.rows import decode, insert_audit, timestamp

INBOUND, OUTBOUND = "inbound", "outbound"
# Dedupe key prefix of the one staff resend of a message, followed by that message's id.
RESEND = "resend:"
# Outcomes that leave staff unsure whether the person has the message.
UNSENT = (OutboundState.CLAIMED, OutboundState.UNKNOWN, OutboundState.FAILED)


@dataclass(frozen=True)
class UnsentOutbound:
    """A message that may not have arrived, the open cases it is about, the person's role in
    the first of them, and the message it resends when it is the one staff resend."""

    message: OutboundMessage
    cases: tuple[CoordinationCase, ...]
    role: CoordinationRole | None
    resend_of: UUID | None


def resend_of(message: OutboundMessage) -> UUID | None:
    if not message.dedupe_key.startswith(RESEND):
        return None
    try:
        return UUID(message.dedupe_key.removeprefix(RESEND))
    except ValueError:
        return None


def _instant(at: datetime) -> str:
    # Fixed width, so stored instants compare correctly as text.
    return timestamp(at).isoformat(timespec="microseconds")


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

    def _open_case(self, con, candidate):
        row = con.execute(
            "SELECT c.* FROM coordination_triggers t JOIN coordination_cases c "
            "ON c.case_id=t.case_id WHERE t.merchant_id=? AND t.trigger_reference=?",
            (candidate.merchant_id, candidate.trigger_reference),
        ).fetchone()
        if row is not None:
            case = self._decode_case(row)
            if case.company_order_number != candidate.company_order_number:
                raise MemoryConflict("trigger reference already belongs to another order")
            return case, False, False
        row = con.execute(
            "SELECT * FROM coordination_cases WHERE merchant_id=? AND company_order_number=? "
            "AND closed_at IS NULL",
            (candidate.merchant_id, candidate.company_order_number),
        ).fetchone()
        if row is not None:
            return self._decode_case(row), False, True
        con.execute(
            "INSERT INTO coordination_cases VALUES (?,?,?,?,?,?)",
            (
                str(candidate.case_id),
                candidate.merchant_id,
                candidate.company_order_number,
                candidate.trigger_reference,
                None,
                candidate.model_dump_json(),
            ),
        )
        self._audit(con, candidate.merchant_id, "coordination.case_opened", candidate.case_id)
        return candidate, True, True

    def _save_trigger(self, con, case, trigger):
        record = CaseTriggerRecord(**trigger.model_dump(), case_id=case.case_id)
        con.execute(
            "INSERT INTO coordination_triggers VALUES (?,?,?,?)",
            (
                case.merchant_id,
                record.trigger_reference,
                str(case.case_id),
                record.model_dump_json(),
            ),
        )
        trace = CaseTraceEvent(
            case_id=case.case_id,
            kind="trigger_received",
            data=record.model_dump(mode="json"),
            recorded_at=record.recorded_at,
        )
        con.execute(
            "INSERT INTO coordination_trace (case_id,payload) VALUES (?,?)",
            (str(case.case_id), trace.model_dump_json()),
        )
        self._audit(
            con, case.merchant_id, "coordination.trigger_received", case.case_id, record.trigger
        )

    def open_case(self, case: CoordinationCase) -> tuple[CoordinationCase, bool]:
        """One open case per order; save later trigger identities without creating a second case."""
        case = CoordinationCase.model_validate_json(case.model_dump_json())
        if not case.is_open:
            raise ValueError("a new coordination case must be open")
        with self.database.transaction(write=True) as con:
            saved, created, fresh = self._open_case(con, case)
            if fresh:
                self._save_trigger(
                    con,
                    saved,
                    CoordinationTrigger(
                        merchant_id=case.merchant_id,
                        company_order_number=case.company_order_number,
                        trigger=case.trigger,
                        trigger_reference=case.trigger_reference,
                        step_sequence=case.opened_at_step,
                        occurred_at=case.opened_at,
                        recorded_at=case.opened_at,
                    ),
                )
            return saved, created

    def accept_trigger(
        self, trigger: CoordinationTrigger, *, rejection: CancellationRejection | None = None
    ) -> tuple[CoordinationCase, bool, CaseDeadline | None]:
        """Atomically attach evidence, cancellation opening if any, trace and a pending wake.

        Replays return the original case even after closure and schedule no new work.
        A pending wake can cover several attached triggers; none of their records is lost.
        """
        trigger = CoordinationTrigger.model_validate_json(trigger.model_dump_json())
        if rejection is not None and (
            trigger.trigger != "rejected_cancellation"
            or rejection.event_reference != trigger.trigger_reference
            or rejection.merchant_id != trigger.merchant_id
            or rejection.company_order_number != trigger.company_order_number
        ):
            raise ValueError("rejection must match its trigger")
        candidate = CoordinationCase(
            merchant_id=trigger.merchant_id,
            company_order_number=trigger.company_order_number,
            trigger=trigger.trigger,
            trigger_reference=trigger.trigger_reference,
            opened_at=trigger.recorded_at,
            opened_at_step=trigger.step_sequence,
            last_seen_step=trigger.step_sequence,
        )
        with self.database.transaction(write=True) as con:
            case, _, fresh = self._open_case(con, candidate)
            if not fresh:
                return case, False, None
            self._save_trigger(con, case, trigger)
            if case.delay_watch and case.delay_watch.quiet:
                # Delay triage: a new trigger ends a quiet watch; the agent investigates.
                case = case.model_copy(update={"delay_watch": None})
                self._replace_case(con, case)
            elif case.delay_watch and trigger.trigger != "rejected_cancellation":
                case = case.model_copy(
                    update={"delay_report_required": "new_trigger_after_agreement"}
                )
                self._replace_case(con, case)
            if rejection is not None:
                thread = self._thread_for(con, rejection.merchant_contact, trigger.recorded_at)
                self._add_participant(
                    con, case, thread.thread_id, CoordinationRole.MERCHANT, trigger.recorded_at
                )
                claim = CaseClaim(
                    case_id=case.case_id,
                    role=CoordinationRole.MERCHANT,
                    statement=AttributedStatement(
                        actor_reference=rejection.merchant_contact.recipient_reference,
                        text=rejection.merchant_reply,
                        source_reference=rejection.event_reference,
                        recorded_at=trigger.recorded_at,
                    ),
                )
                con.execute(
                    "INSERT INTO coordination_claims (claim_id,case_id,payload) VALUES (?,?,?)",
                    (str(claim.claim_id), str(case.case_id), claim.model_dump_json()),
                )
                self._audit(
                    con, case.merchant_id, "coordination.claim_saved", case.case_id, claim.role
                )
            # A fresh trigger overtakes a delayed retry; preserve its attempt count.
            row = con.execute(
                "SELECT * FROM coordination_deadlines WHERE case_id=? AND kind='wake' "
                "AND state='pending'",
                (str(case.case_id),),
            ).fetchone()
            pending = self._decode_deadline(row) if row else None
            if pending and (pending.note or "").startswith(REPLY_FROM):
                if pending.due_at <= trigger.recorded_at:
                    return case, True, pending
            if pending:
                self._resolve_deadline(con, pending, DeadlineState.CANCELLED, trigger.recorded_at)
            marker = CaseDeadline(
                case_id=case.case_id,
                kind=DeadlineKind.WAKE,
                due_at=trigger.recorded_at,
                created_at=trigger.recorded_at,
                note=WakeReason.CASE_OPENED
                if case.case_id == candidate.case_id
                else WakeReason.TRIGGER_RECEIVED,
                attempt=pending.attempt if pending else 0,
                # A late or no-action clock is scheduled work, not a company event: overdue
                # at night (a clock jump, a sweep after downtime), it waits for the opening.
                scheduled_follow_up=trigger.trigger in CLOCK_TRIGGERS,
            )
            con.execute(
                "INSERT INTO coordination_deadlines VALUES (?,?,?,?,?,?,?)",
                (
                    str(marker.deadline_id),
                    str(case.case_id),
                    marker.kind,
                    None,
                    _instant(marker.due_at),
                    marker.state,
                    marker.model_dump_json(),
                ),
            )
            return case, True, marker

    def case_triggers(self, merchant_id: str, case_id: UUID) -> tuple[CaseTriggerRecord, ...]:
        with self.database.transaction() as con:
            case = self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT * FROM coordination_triggers WHERE case_id=? ORDER BY rowid",
                (str(case_id),),
            ).fetchall()
            records = []
            for row in rows:
                record = (
                    decode(CaseTriggerRecord, row["payload"])
                    if row["payload"]
                    else CaseTriggerRecord(
                        case_id=case_id,
                        merchant_id=merchant_id,
                        company_order_number=case.company_order_number,
                        trigger=case.trigger,
                        trigger_reference=case.trigger_reference,
                        step_sequence=case.opened_at_step,
                        occurred_at=case.opened_at,
                        recorded_at=case.opened_at,
                        data={"legacy_opening": True},
                    )
                )
                if (
                    record.case_id != case_id
                    or record.merchant_id != merchant_id
                    or record.company_order_number != case.company_order_number
                    or record.trigger_reference != row["trigger_reference"]
                    or record.merchant_id != row["merchant_id"]
                ):
                    raise InvalidMemory("stored trigger identity mismatch")
                records.append(record)
            return tuple(records)

    # SV50: the company update feed's saved position (CC2, CC3).

    def feed_cursor(self, merchant_id: str) -> str | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT cursor FROM company_feed_positions WHERE merchant_id=?", (merchant_id,)
            ).fetchone()
        return row["cursor"] if row else None

    def save_feed_cursor(self, merchant_id: str, cursor: str | None, *, at: datetime) -> None:
        """Move the saved position; called only after a page's updates are handled."""
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO company_feed_positions (merchant_id,cursor,updated_at) VALUES "
                "(?,?,?) ON CONFLICT(merchant_id) DO UPDATE SET cursor=excluded.cursor, "
                "updated_at=excluded.updated_at",
                (merchant_id, cursor, at.isoformat()),
            )

    def feed_event_seen(self, merchant_id: str, event_id: str) -> bool:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT 1 FROM company_feed_events WHERE merchant_id=? AND event_id=?",
                (merchant_id, event_id),
            ).fetchone()
        return row is not None

    def record_feed_event(self, merchant_id, event_id, kind, number, outcome, *, at) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT OR IGNORE INTO company_feed_events "
                "(event_id,merchant_id,kind,company_order_number,outcome,at) VALUES (?,?,?,?,?,?)",
                (event_id, merchant_id, kind, number, outcome, at.isoformat()),
            )

    def record_feed_gap(self, merchant_id: str, reason: str, *, at: datetime) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO company_feed_gaps (merchant_id,reason,at) VALUES (?,?,?)",
                (merchant_id, reason, at.isoformat()),
            )
            self._audit(con, merchant_id, "coordination.feed_gap", merchant_id, reason)

    def feed_gaps(self, merchant_id: str | None = None) -> tuple[dict, ...]:
        query, values = "SELECT * FROM company_feed_gaps", ()
        if merchant_id is not None:
            query, values = query + " WHERE merchant_id=?", (merchant_id,)
        with self.database.transaction() as con:
            rows = con.execute(query + " ORDER BY sequence", values).fetchall()
        return tuple(dict(row) for row in rows)

    def note_clock_skip(self, merchant_id: str, number: str, reason: str) -> None:
        """Log missing clock inputs without inventing a case or timestamp."""
        with self.database.transaction(write=True) as con:
            self._audit(con, merchant_id, "coordination.clock_skipped", number, reason)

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

    def set_aside_open_cases(
        self, merchant_id: str, *, closed_by: str, reason: str, at: datetime
    ) -> tuple[CoordinationCase, ...]:
        """Close every open case of one merchant at once (the playground, owner 2026-12-04: a
        grader handles one order at a time). Their deadlines are cancelled, and a held reply
        whose candidates are all closed now is resolved with no clarification, so nobody is
        asked "which order?" about them again."""
        closed = []
        with self.database.transaction(write=True) as con:
            rows = con.execute(
                "SELECT * FROM coordination_cases WHERE merchant_id=? AND closed_at IS NULL",
                (merchant_id,),
            ).fetchall()
            for row in rows:
                case = self._decode_case(row)
                when = max(at, case.opened_at)  # shops keep their own clocks
                done = CoordinationCase.model_validate(
                    case.model_dump()
                    | {
                        "closed_by": closed_by,
                        "closed_at": timestamp(when),
                        "closure_reason": reason,
                    }
                )
                con.execute(
                    "UPDATE coordination_cases SET closed_at=?,payload=? WHERE case_id=?",
                    (_instant(when), done.model_dump_json(), str(case.case_id)),
                )
                self._cancel_deadlines(con, case, when, None)
                self._audit(con, merchant_id, "coordination.case_closed", case.case_id)
                closed.append(done)
            if closed:
                pending = con.execute(
                    "SELECT message_id, case_ids FROM coordination_reply_holds "
                    "WHERE state='pending'"
                ).fetchall()
                for hold in pending:
                    ids = json.loads(hold["case_ids"])
                    marks = ",".join("?" * len(ids))
                    still_open = (
                        ids
                        and con.execute(
                            f"SELECT 1 FROM coordination_cases WHERE closed_at IS NULL "
                            f"AND case_id IN ({marks})",
                            ids,
                        ).fetchone()
                    )
                    if not still_open:
                        con.execute(
                            "UPDATE coordination_reply_holds SET state='resolved', resolved_at=? "
                            "WHERE message_id=?",
                            (_instant(at), hold["message_id"]),
                        )
        return tuple(closed)

    def _replace_case(self, con, case: CoordinationCase) -> None:
        con.execute(
            "UPDATE coordination_cases SET payload=? WHERE case_id=?",
            (case.model_dump_json(), str(case.case_id)),
        )

    def watch_delay(self, merchant_id, case_id, watch: DelayWatch, *, at):
        """Persist agreement and cancel silence work atomically; preserve the wake marker."""
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            rejection = con.execute(
                "SELECT 1 FROM coordination_triggers WHERE case_id=? "
                "AND json_extract(payload,'$.trigger')='rejected_cancellation'",
                (str(case_id),),
            ).fetchone()
            if not case.is_open or rejection or case.trigger == "rejected_cancellation":
                raise MemoryConflict("Only an open delay case may wait quietly.")
            if case.delay_report_required:
                raise MemoryConflict("This delay case must report to the manager.")
            self._replace_case(con, case.model_copy(update={"delay_watch": watch}))
            rows = con.execute(
                "SELECT * FROM coordination_deadlines WHERE case_id=? "
                "AND state='pending' AND kind!='wake'",
                (str(case_id),),
            ).fetchall()
            for row in rows:
                self._resolve_deadline(con, self._decode_deadline(row), DeadlineState.CANCELLED, at)
            self._audit(con, merchant_id, "coordination.delay_watching", case_id)

    def open_delay_watches(self):
        """Recover watch scheduling after interruption, including between deadline transitions."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM coordination_cases WHERE closed_at IS NULL"
            ).fetchall()
            return tuple(case for row in rows if (case := self._decode_case(row)).delay_watch)

    def end_quiet_watch(self, merchant_id, case_id):
        """Delay triage: drop a quiet watch so the agent investigates; an agreed watch stays."""
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            if case.delay_watch and case.delay_watch.quiet:
                self._replace_case(con, case.model_copy(update={"delay_watch": None}))
                self._audit(con, merchant_id, "coordination.quiet_watch_ended", case_id)

    def require_delay_report(self, merchant_id, case_id, reason):
        with self.database.transaction(write=True) as con:
            case = self._case(con, merchant_id, case_id)
            self._replace_case(con, case.model_copy(update={"delay_report_required": reason}))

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

    def cases_for_order(self, merchant_id: str, number: str) -> tuple[CoordinationCase, ...]:
        """Every case on this order for this merchant, oldest first, open or closed."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM coordination_cases WHERE merchant_id=? AND company_order_number=? "
                "ORDER BY rowid",
                (merchant_id, number),
            ).fetchall()
            return tuple(self._decode_case(row) for row in rows)

    def order_numbers_except(self, number: str) -> tuple[str, ...]:
        """Every other order WASEL holds a case for, so a message cannot name one by mistake."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT DISTINCT company_order_number FROM coordination_cases "
                "WHERE company_order_number<>?",
                (number,),
            ).fetchall()
            return tuple(row["company_order_number"] for row in rows)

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
        with self.database.transaction(write=True) as con:
            return self._thread_for(con, recipient, at)

    def _thread_for(self, con, recipient, at):
        recipient = MessageRecipient.model_validate_json(recipient.model_dump_json())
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
            case = self._case(con, merchant_id, case_id)
            return self._add_participant(con, case, thread_id, role, at)

    def _add_participant(self, con, case, thread_id, role, at):
        self._thread(con, thread_id)
        current = self._participant(con, case.case_id, thread_id)
        if current is not None:
            if current.role != role:
                raise MemoryConflict("person already has another role in this case")
            return current
        record = CaseParticipant(case_id=case.case_id, thread_id=thread_id, role=role, added_at=at)
        con.execute(
            "INSERT INTO coordination_participants VALUES (?,?,?)",
            (str(case.case_id), str(thread_id), record.model_dump_json()),
        )
        self._audit(con, case.merchant_id, "coordination.participant_added", case.case_id, role)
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

    def message_case_ids(self, message_id: UUID) -> set[UUID]:
        """The cases a saved message belongs to (an outgoing message can serve several)."""
        with self.database.transaction() as con:
            return self._linked_cases(con, message_id)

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
        choices: tuple = (),
        matches_body: Callable[[str], bool] | None = None,
        follow_up: str | None = None,
    ) -> tuple[OutboundMessage, bool]:
        """Save a message before it is sent. False means an earlier claim stands: do not send.

        Every case must be open, include this person and be named in the text (M16). `cases`
        is (merchant id, case id) pairs, since one message can serve several cases.
        `matches_body` compares the saved text to the caller's body when a display label
        changes between concurrent calls or retries.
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
                    not (
                        message.request.text == text
                        or (matches_body is not None and matches_body(message.request.text))
                    )
                    or message.request.choices != choices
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
                if not names_order(text, case.company_order_number) and not any(
                    names_order(earlier, case.company_order_number)
                    for (earlier,) in con.execute(
                        "SELECT json_extract(payload,'$.request.text') FROM coordination_messages "
                        "WHERE thread_id=? AND direction=?",
                        (str(thread_id), OUTBOUND),
                    )
                    if earlier
                ):
                    # NC7: the first message to a person about a case names its order (the label);
                    # later ones may leave it out.
                    raise ValueError(
                        "a person's first message about a case must name its order number"
                    )
            message = OutboundMessage(
                thread_id=thread_id,
                request=TextMessage(
                    message_reference=uuid4(),
                    recipient=thread.recipient,
                    text=text,
                    conversation_id=thread_id,
                    choices=tuple(choices),
                ),
                dedupe_key=dedupe_key,
                claimed_at=at,
                follow_up=follow_up,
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

    def unsent_outbound(self) -> tuple[UnsentOutbound, ...]:
        """Messages staff should check, oldest first: claimed with no outcome (such as after a
        crash) or sent with an unknown or failed outcome, about at least one open case, not
        marked as sent and not already resent. A claim being sent right now is listed too;
        the caller tells those apart. Nothing here sends."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT m.* FROM coordination_messages m WHERE m.direction=? "
                "AND m.state IN (?,?,?) AND NOT EXISTS (SELECT 1 FROM coordination_marked_sent "
                "k WHERE k.message_id=m.message_id) AND NOT EXISTS (SELECT 1 FROM "
                "coordination_messages r WHERE r.thread_id=m.thread_id AND r.direction=? "
                "AND r.dedupe_key=?||m.message_id) ORDER BY m.sequence",
                (OUTBOUND, *UNSENT, OUTBOUND, RESEND),
            ).fetchall()
            found = []
            for row in rows:
                message = self._decode_message(row)
                cases = tuple(
                    case
                    for case in (
                        self._decode_case(r)
                        for r in con.execute(
                            "SELECT c.* FROM coordination_cases c JOIN coordination_message_cases "
                            "l ON l.case_id=c.case_id WHERE l.message_id=? ORDER BY c.rowid",
                            (str(message.message_id),),
                        ).fetchall()
                    )
                    if case.is_open
                )
                if not cases:
                    continue
                participant = self._participant(con, cases[0].case_id, message.thread_id)
                found.append(
                    UnsentOutbound(
                        message,
                        cases,
                        participant.role if participant is not None else None,
                        resend_of(message),
                    )
                )
            return tuple(found)

    def load_outbound(self, message_id: UUID) -> OutboundMessage:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT * FROM coordination_messages WHERE message_id=? AND direction=?",
                (str(message_id), OUTBOUND),
            ).fetchone()
            if row is None:
                raise MemoryNotFound("outbound message absent")
            return self._decode_message(row)

    def staff_confirmed(self, thread_id: UUID) -> dict[UUID, str]:
        """G7: this person's messages that count as sent because of staff, each with the key of
        the message it stands for: one marked as sent, and a staff resend that arrived (which
        stands for the message it resends)."""
        with self.database.transaction() as con:
            messages = [
                self._decode_message(row)
                for row in con.execute(
                    "SELECT * FROM coordination_messages WHERE thread_id=? AND direction=?",
                    (str(thread_id), OUTBOUND),
                ).fetchall()
            ]
            marked = {
                UUID(row["message_id"])
                for row in con.execute(
                    "SELECT k.message_id FROM coordination_marked_sent k JOIN "
                    "coordination_messages m ON m.message_id=k.message_id WHERE m.thread_id=?",
                    (str(thread_id),),
                ).fetchall()
            }
        keys = {m.message_id: m.dedupe_key for m in messages}
        found = {}
        for message in messages:
            original = resend_of(message)
            if message.message_id in marked or (
                original is not None and message.state == OutboundState.SENT
            ):
                found[message.message_id] = keys.get(original, message.dedupe_key)
        return found

    def mark_outbound_sent(self, message_id: UUID, *, actor: str, at: datetime) -> None:
        """Staff confirmed the person has a message whose delivery was unknown; nothing is
        sent and the message's own outcome stays as it was. Once per message."""
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_messages WHERE message_id=? AND direction=?",
                (str(message_id), OUTBOUND),
            ).fetchone()
            if row is None:
                raise MemoryNotFound("outbound message absent")
            message = self._decode_message(row)
            if message.state not in (OutboundState.CLAIMED, OutboundState.UNKNOWN):
                raise MemoryConflict("only a message whose delivery is unknown can be marked")
            if (
                con.execute(
                    "SELECT 1 FROM coordination_marked_sent WHERE message_id=?", (str(message_id),)
                ).fetchone()
                or con.execute(
                    "SELECT 1 FROM coordination_messages WHERE thread_id=? AND direction=? "
                    "AND dedupe_key=?",
                    (str(message.thread_id), OUTBOUND, f"{RESEND}{message_id}"),
                ).fetchone()
            ):
                raise MemoryConflict("this message was already marked as sent or resent")
            con.execute(
                "INSERT INTO coordination_marked_sent (message_id,actor,at) VALUES (?,?,?)",
                (str(message_id), actor, _instant(at)),
            )
            for link in con.execute(
                "SELECT c.merchant_id FROM coordination_message_cases l JOIN coordination_cases c "
                "ON c.case_id=l.case_id WHERE l.message_id=?",
                (str(message_id),),
            ).fetchall():
                self._audit(
                    con, link["merchant_id"], "coordination.message_marked_sent", message_id
                )

    def record_inbound(
        self,
        thread_id: UUID,
        text: str,
        *,
        dedupe_key: str,
        at: datetime,
        reply_to: str | None = None,
        choice: str | None = None,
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
                thread_id=thread_id,
                text=text,
                dedupe_key=dedupe_key,
                received_at=at,
                reply_to=reply_to,
                choice=choice,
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
        """Link one saved reply to one eligible case by its exact words."""
        self.attach_inbound_many(message_id, ((merchant_id, case_id, excerpt),))

    def _inbound_row(self, con, message_id: UUID) -> tuple[InboundMessage, int]:
        row = con.execute(
            "SELECT * FROM coordination_messages WHERE message_id=?", (str(message_id),)
        ).fetchone()
        if row is None:
            raise MemoryNotFound("message absent")
        message = self._decode_message(row)
        if not isinstance(message, InboundMessage):
            raise ValueError("only an inbound message can be attached")
        return message, row["sequence"]

    def _attach_rows(self, con, message: InboundMessage, routes) -> None:
        if not routes or len({case_id for _, case_id, _ in routes}) != len(routes):
            raise ValueError("reply routes must name distinct cases")
        checked = []
        for merchant_id, case_id, excerpt in routes:
            case = self._case(con, merchant_id, case_id)
            if not case.is_open:
                raise MemoryConflict("cannot attach a reply to a closed case")
            if self._participant(con, case_id, message.thread_id) is None:
                raise MemoryConflict("person is not part of this case")
            if excerpt is not None and (not excerpt.strip() or excerpt not in message.text):
                raise ValueError("excerpt must be exact words from the message")
            link = con.execute(
                "SELECT excerpt FROM coordination_message_cases WHERE message_id=? AND case_id=?",
                (str(message.message_id), str(case_id)),
            ).fetchone()
            if link is not None and link["excerpt"] != excerpt:
                raise MemoryConflict("reply is already attached with other words")
            checked.append((merchant_id, case_id, excerpt, link is None))
        for merchant_id, case_id, excerpt, new in checked:
            if new:
                con.execute(
                    "INSERT INTO coordination_message_cases VALUES (?,?,?)",
                    (str(message.message_id), str(case_id), excerpt),
                )
                self._audit(con, merchant_id, "coordination.reply_attached", message.message_id)

    def attach_inbound_many(self, message_id: UUID, routes) -> None:
        """Assign all spans atomically; a refused route leaves the whole reply unassigned."""
        with self.database.transaction(write=True) as con:
            message, _ = self._inbound_row(con, message_id)
            pending = con.execute(
                "SELECT 1 FROM coordination_reply_holds WHERE message_id=? AND state='pending'",
                (str(message_id),),
            ).fetchone()
            if pending is not None:
                raise MemoryConflict("pending reply needs a recorded clarification")
            self._attach_rows(con, message, tuple(routes))

    def hold_inbound(self, message_id: UUID, case_ids: tuple[UUID, ...]) -> None:
        """Keep an ambiguous reply pending without blocking any of its cases."""
        if not case_ids or len(set(case_ids)) != len(case_ids):
            raise ValueError("a hold needs distinct candidate cases")
        with self.database.transaction(write=True) as con:
            message, _ = self._inbound_row(con, message_id)
            linked = con.execute(
                "SELECT 1 FROM coordination_message_cases WHERE message_id=? LIMIT 1",
                (str(message_id),),
            ).fetchone()
            if linked is not None:
                raise MemoryConflict("assigned reply cannot be held")
            for case_id in case_ids:
                row = con.execute(
                    "SELECT merchant_id FROM coordination_cases WHERE case_id=?", (str(case_id),)
                ).fetchone()
                if row is None:
                    raise MemoryNotFound("candidate case absent")
                case = self._case(con, row["merchant_id"], case_id)
                if not case.is_open or self._participant(con, case_id, message.thread_id) is None:
                    raise MemoryConflict("candidate case is not open for this person")
            row = con.execute(
                "SELECT * FROM coordination_reply_holds WHERE message_id=?", (str(message_id),)
            ).fetchone()
            encoded = json.dumps([str(case_id) for case_id in case_ids])
            if row is not None:
                if row["thread_id"] != str(message.thread_id) or row["case_ids"] != encoded:
                    raise MemoryConflict("reply hold already has other candidates")
                return
            con.execute(
                "INSERT INTO coordination_reply_holds "
                "(message_id,thread_id,case_ids,state) VALUES (?,?,?,'pending')",
                (str(message_id), str(message.thread_id), encoded),
            )

    def pending_hold(self, thread_id: UUID):
        """The oldest unresolved reply for this person, or None."""
        holds = self.pending_holds(thread_id)
        return holds[0] if holds else None

    def pending_holds(self, thread_id: UUID):
        """Every unresolved reply for this person with its candidates, oldest first."""
        with self.database.transaction() as con:
            self._thread(con, thread_id)
            rows = con.execute(
                "SELECT h.*, m.sequence FROM coordination_reply_holds h "
                "JOIN coordination_messages m ON m.message_id=h.message_id "
                "WHERE h.thread_id=? AND h.state='pending' ORDER BY m.sequence",
                (str(thread_id),),
            ).fetchall()
            holds = []
            for row in rows:
                message, _ = self._inbound_row(con, UUID(row["message_id"]))
                try:
                    case_ids = tuple(UUID(value) for value in json.loads(row["case_ids"]))
                except (ValueError, TypeError) as error:
                    raise InvalidMemory("invalid held reply candidates") from error
                holds.append((message, case_ids))
            return tuple(holds)

    def resolve_hold(
        self,
        message_id: UUID,
        clarification_id: UUID,
        routes,
        *,
        at: datetime,
        anchored_case_ids: tuple[UUID, ...] = (),
    ) -> None:
        """Assign saved words and their later clarification together, exactly once."""
        routes = tuple(routes)  # merchant, case, original excerpt, clarification excerpt
        anchored = set(anchored_case_ids)
        with self.database.transaction(write=True) as con:
            hold = con.execute(
                "SELECT * FROM coordination_reply_holds WHERE message_id=?", (str(message_id),)
            ).fetchone()
            if hold is None or hold["state"] != "pending":
                raise MemoryConflict("reply has no pending hold")
            original, original_sequence = self._inbound_row(con, message_id)
            clarification, clarification_sequence = self._inbound_row(con, clarification_id)
            if (
                original.thread_id != clarification.thread_id
                or clarification_sequence <= original_sequence
            ):
                raise MemoryConflict("clarification must be a later reply from the same person")
            try:
                candidates = set(json.loads(hold["case_ids"]))
            except (ValueError, TypeError) as error:
                raise InvalidMemory("invalid held reply candidates") from error
            if not routes or any(str(case_id) not in candidates for _, case_id, _, _ in routes):
                raise MemoryConflict("resolved case was not eligible when reply was held")

            # A tapped option (M117) or verified reply anchor (M138) is explicit case evidence,
            # and so is an answer that is only the order's number ("order 000011").
            def named(merchant_id, case_id):
                number = self._case(con, merchant_id, case_id).company_order_number
                return names_order(clarification.text, number) or answers_with_order(
                    clarification.text, number
                )

            if any(
                clarification.choice != str(case_id)
                and case_id not in anchored
                and not named(merchant_id, case_id)
                for merchant_id, case_id, _, _ in routes
            ):
                raise MemoryConflict("clarification must name each selected order")
            self._attach_rows(con, original, tuple((m, c, e) for m, c, e, _ in routes))
            self._attach_rows(con, clarification, tuple((m, c, e) for m, c, _, e in routes))
            con.execute(
                "UPDATE coordination_reply_holds SET state='resolved', "
                "clarification_message_id=?,resolved_at=? WHERE message_id=?",
                (str(clarification_id), _instant(at), str(message_id)),
            )

    def case_messages(
        self, merchant_id: str, case_id: UUID
    ) -> tuple[InboundMessage | OutboundMessage, ...]:
        """Only this case's assigned words, even when the thread holds other cases."""
        with self.database.transaction() as con:
            case = self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT m.*, l.excerpt AS case_excerpt FROM coordination_messages m "
                "JOIN coordination_message_cases l "
                "ON l.message_id=m.message_id WHERE l.case_id=? ORDER BY m.sequence",
                (str(case_id),),
            ).fetchall()
            messages = []
            for row in rows:
                message = self._decode_message(row)
                if isinstance(message, InboundMessage):
                    excerpt = row["case_excerpt"]
                    if excerpt is not None and (not excerpt.strip() or excerpt not in message.text):
                        raise InvalidMemory("case excerpt is not in its source message")
                    visible = excerpt if excerpt is not None else message.text
                    other_orders = con.execute(
                        "SELECT DISTINCT c.company_order_number FROM coordination_message_cases l "
                        "JOIN coordination_cases c ON c.case_id=l.case_id "
                        "WHERE l.message_id=? AND c.case_id<>? AND c.company_order_number<>?",
                        (str(message.message_id), str(case_id), case.company_order_number),
                    ).fetchall()
                    for other in other_orders:
                        visible = hide_order(
                            visible, other["company_order_number"], "[another order]"
                        )
                    message = message.model_copy(update={"text": visible})
                elif (
                    isinstance(message, OutboundMessage)
                    and len(self._linked_cases(con, message.message_id)) > 1
                ):
                    # Combined messages may mention other orders. The original stays on the
                    # person's thread; a case agent sees only that a shared message was sent.
                    request = message.request.model_copy(
                        update={
                            "text": f"Order {case.company_order_number}: a shared message was sent."
                        }
                    )
                    message = message.model_copy(update={"request": request})
                messages.append(message)
            return tuple(messages)

    def thread_messages(self, thread_id: UUID) -> tuple[InboundMessage | OutboundMessage, ...]:
        with self.database.transaction() as con:
            self._thread(con, thread_id)
            rows = con.execute(
                "SELECT * FROM coordination_messages WHERE thread_id=? ORDER BY sequence",
                (str(thread_id),),
            ).fetchall()
            return tuple(self._decode_message(row) for row in rows)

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
                link = con.execute(
                    "SELECT excerpt FROM coordination_message_cases "
                    "WHERE message_id=? AND case_id=?",
                    (str(message.message_id), str(claim.case_id)),
                ).fetchone()
                if link is None:
                    raise MemoryConflict("cited message is not attached to this case")
                allowed_words = link["excerpt"] if link["excerpt"] is not None else message.text
                if claim.statement.text not in allowed_words:
                    raise MemoryConflict("claim words are outside this case's assigned words")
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
        self, merchant_id: str, deadline: CaseDeadline, *, replace_pending: bool = False
    ) -> tuple[CaseDeadline, bool]:
        """Save a wake-up; the same pending kind for the same person returns the existing one."""
        deadline = CaseDeadline.model_validate_json(deadline.model_dump_json())
        if deadline.trace_link is None and (link := tracing.trace_link()) is not None:
            deadline = deadline.model_copy(update={"trace_link": link})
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
                pending = self._decode_deadline(row)
                if not replace_pending:
                    return pending, False
                note = deadline.note
                # A queued manager decision still needs the manager-specific handling
                # even if another participant adds information before the wake starts.
                if (
                    pending.note == reply_from(CoordinationRole.BRANCH_MANAGER)
                    and pending.due_at <= deadline.created_at
                ):
                    note = pending.note
                deadline = deadline.model_copy(update={"attempt": pending.attempt, "note": note})
                self._resolve_deadline(con, pending, DeadlineState.CANCELLED, deadline.created_at)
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

    def restart_thread_deadlines(
        self, thread_id: UUID, hours_by_kind: dict, *, at: datetime, adjust=None
    ) -> int:
        """CR3: a person's pending reminder and silence deadlines start again from `at`.

        `adjust` may move each new due time, such as out of the night (M142).
        """
        changed = 0
        with self.database.transaction(write=True) as con:
            rows = con.execute(
                "SELECT * FROM coordination_deadlines WHERE thread_id=? AND state='pending'",
                (str(thread_id),),
            ).fetchall()
            for row in rows:
                deadline = self._decode_deadline(row)
                if deadline.kind not in hours_by_kind:
                    continue
                due = at + timedelta(hours=hours_by_kind[deadline.kind])
                moved = deadline.model_copy(update={"due_at": adjust(due) if adjust else due})
                con.execute(
                    "UPDATE coordination_deadlines SET due_at=?, payload=? WHERE deadline_id=?",
                    (_instant(moved.due_at), moved.model_dump_json(), row["deadline_id"]),
                )
                changed += 1
        return changed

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

    def _cancel_deadlines(self, con, case, at, thread_id, *, kind=None) -> int:
        rows = con.execute(
            "SELECT * FROM coordination_deadlines WHERE case_id=? AND state='pending'",
            (str(case.case_id),),
        ).fetchall()
        deadlines = [self._decode_deadline(row) for row in rows]
        chosen = [
            d
            for d in deadlines
            if (thread_id is None or d.thread_id == thread_id) and (kind is None or d.kind == kind)
        ]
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

    def move_deadline(
        self, merchant_id: str, deadline_id: UUID, *, due_at: datetime, at: datetime
    ) -> CaseDeadline:
        """Staff move one pending deadline to a new time (staff actions plan S6)."""
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_deadlines WHERE deadline_id=?", (str(deadline_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("deadline absent")
            deadline = self._decode_deadline(row)
            case = self._case(con, merchant_id, deadline.case_id)
            if not case.is_open or deadline.state != DeadlineState.PENDING:
                raise MemoryConflict("that check is no longer pending")
            moved = deadline.model_copy(update={"due_at": timestamp(due_at)})
            con.execute(
                "UPDATE coordination_deadlines SET due_at=?,payload=? WHERE deadline_id=?",
                (_instant(due_at), moved.model_dump_json(), str(deadline_id)),
            )
            self._audit(con, merchant_id, "coordination.deadline_moved", case.case_id, moved.kind)
        return moved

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

    def defer_deadline(
        self,
        merchant_id: str,
        deadline_id: UUID,
        *,
        until: datetime,
        at: datetime,
        retry_fired: bool = False,
    ) -> bool:
        """Postpone due work, or rearm work that reached closing before it could send."""
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_deadlines WHERE deadline_id=?", (str(deadline_id),)
            ).fetchone()
            if row is None:
                return False
            deadline = self._decode_deadline(row)
            case = self._case(con, merchant_id, deadline.case_id)
            if not case.is_open or deadline.due_at > timestamp(at):
                return False
            if deadline.state != DeadlineState.PENDING:
                if not retry_fired or deadline.state != DeadlineState.FIRED:
                    return False
                # A new timer for this person or case takes precedence over this replay.
                if con.execute(
                    "SELECT 1 FROM coordination_deadlines WHERE case_id=? AND kind=? "
                    "AND thread_id IS ? AND state='pending'",
                    (str(deadline.case_id), deadline.kind, row["thread_id"]),
                ).fetchone():
                    return False
            moved = deadline.model_copy(
                update={
                    "due_at": timestamp(until),
                    "state": DeadlineState.PENDING,
                    "resolved_at": None,
                }
            )
            con.execute(
                "UPDATE coordination_deadlines SET state=?,due_at=?,payload=? WHERE deadline_id=?",
                (moved.state, _instant(until), moved.model_dump_json(), str(deadline_id)),
            )
            self._audit(
                con, merchant_id, "coordination.deadline_moved", case.case_id, deadline.kind
            )
            return True

    def case_deadlines(self, merchant_id: str, case_id: UUID) -> tuple[CaseDeadline, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT * FROM coordination_deadlines WHERE case_id=? ORDER BY rowid",
                (str(case_id),),
            ).fetchall()
            return tuple(self._decode_deadline(row) for row in rows)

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

    def discard_unsent_proposal(self, merchant_id: str, proposal: CaseProposal) -> None:
        """Drop a new draft held at closing before any outbound message was claimed."""
        with self.database.transaction(write=True) as con:
            self._case(con, merchant_id, proposal.case_id)
            removed = con.execute(
                "DELETE FROM coordination_proposals WHERE case_id=? AND proposal_id=? AND state=? "
                "AND NOT EXISTS (SELECT 1 FROM coordination_messages "
                "WHERE direction=? AND dedupe_key=?)",
                (
                    str(proposal.case_id),
                    str(proposal.proposal_id),
                    ProposalState.PENDING,
                    OUTBOUND,
                    f"proposal:{proposal.proposal_id}",
                ),
            )
            if removed.rowcount:
                self._audit(
                    con, merchant_id, "coordination.proposal_deferred", proposal.proposal_id
                )

    def decide_proposal(
        self,
        merchant_id: str,
        proposal_id: UUID,
        *,
        state: ProposalState,
        decided_by: str,
        decision_message_id: UUID | None,
        decision_words: str,
        decided_at_step: int,
        at: datetime,
        recorded_by: str | None = None,
        heard_by_phone: bool = False,
        replace_changed: bool = False,
    ) -> CaseProposal:
        """Record the manager's decision once, citing the manager's saved message, or (M155)
        the words staff typed after hearing them another way, such as by phone. With
        `replace_changed`, a later message from the manager may replace a decision saved as
        changed (owner, 2026-12-02), or amend an approved one, saved as changed (owner,
        2026-12-04, decision B2); a declined plan stays final."""
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT * FROM coordination_proposals WHERE proposal_id=?", (str(proposal_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("proposal absent")
            proposal = self._decode_proposal(row)
            case = self._case(con, merchant_id, proposal.case_id)
            replacing = (
                replace_changed
                and (
                    proposal.state == ProposalState.CHANGED
                    or (proposal.state == ProposalState.APPROVED and state == ProposalState.CHANGED)
                )
                and decision_message_id is not None
                and decision_message_id != proposal.decision_message_id
            )
            if proposal.state != ProposalState.PENDING and not replacing:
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
                    "recorded_by": recorded_by,
                    "heard_by_phone": heard_by_phone,
                }
            )
            con.execute(
                "UPDATE coordination_proposals SET state=?,payload=? WHERE proposal_id=?",
                (decided.state, decided.model_dump_json(), str(proposal_id)),
            )
            # An approved replacement must not inherit the previous decision's check,
            # even if the new driver confirmation has not arrived.
            if state in (ProposalState.APPROVED, ProposalState.CHANGED) and self._cancel_deadlines(
                con, case, at, None, kind=DeadlineKind.DECISION_NOT_SEEN
            ):
                self._audit(con, merchant_id, "coordination.deadlines_cancelled", case.case_id)
            self._audit(
                con,
                merchant_id,
                "coordination.proposal_redecided" if replacing else "coordination.proposal_decided",
                proposal_id,
                state,
            )
        return decided

    def decide_after_task(
        self,
        merchant_id: str,
        task_proposal_id: UUID,
        *,
        state: ProposalState,
        decided_by: str,
        decision_message_id: UUID,
        decision_words: str,
        decided_at_step: int,
        at: datetime,
    ) -> CaseProposal:
        """M148: a decision given after a manager task, saved as its own decided record.

        The task was recorded as the report's decision (``declined``), and a decision is recorded
        once. So the later decision gets a new record with the same report and the manager's own
        words; the task's record stays as it was. Saving the same message again returns the
        record already saved.
        """
        with self.database.transaction(write=True) as con:
            rows = con.execute(
                "SELECT * FROM coordination_proposals WHERE case_id=("
                "SELECT case_id FROM coordination_proposals WHERE proposal_id=?) ORDER BY rowid",
                (str(task_proposal_id),),
            ).fetchall()
            if not rows:
                raise MemoryNotFound("proposal absent")
            proposals = [self._decode_proposal(row) for row in rows]
            task = next(p for p in proposals if p.proposal_id == task_proposal_id)
            case = self._case(con, merchant_id, task.case_id)
            already = next(
                (p for p in proposals if p.decision_message_id == decision_message_id), None
            )
            if already is not None and already.proposal_id != task_proposal_id:
                return already
            if proposals[-1].proposal_id != task_proposal_id:
                raise MemoryConflict("a newer report exists")
            if task.state != ProposalState.DECLINED:
                raise MemoryConflict("the report was not set aside for a task")
            if not case.is_open:
                raise MemoryConflict("cannot decide on a closed case")
            decided = CaseProposal(
                case_id=task.case_id,
                text=task.text,
                what_happened=task.what_happened,
                proposed_solution=task.proposed_solution,
                claim_ids=task.claim_ids,
                created_at=task.created_at,
                state=state,
                decided_by=decided_by,
                decided_at=timestamp(at),
                decision_message_id=decision_message_id,
                decision_words=decision_words,
                decided_at_step=decided_at_step,
            )
            con.execute(
                "INSERT INTO coordination_proposals VALUES (?,?,?,?)",
                (
                    str(decided.proposal_id),
                    str(decided.case_id),
                    decided.state,
                    decided.model_dump_json(),
                ),
            )
            if state in (ProposalState.APPROVED, ProposalState.CHANGED) and self._cancel_deadlines(
                con, case, at, None, kind=DeadlineKind.DECISION_NOT_SEEN
            ):
                self._audit(con, merchant_id, "coordination.deadlines_cancelled", case.case_id)
            self._audit(
                con, merchant_id, "coordination.decided_after_task", decided.proposal_id, state
            )
        return decided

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

    def trace(self, case: CoordinationCase, kind: str, at: datetime, **data) -> None:
        """Append one event to the case's trace; `data` is kept as plain JSON."""
        self.add_trace(
            case.merchant_id,
            CaseTraceEvent(
                case_id=case.case_id,
                kind=kind,
                data=json.loads(json.dumps(data, default=str, ensure_ascii=False)),
                recorded_at=at,
            ),
        )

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

    def add_evidence(self, merchant_id: str, evidence: CaseEvidence) -> int:
        """Save a finding once; the same words again return the existing number."""
        evidence = CaseEvidence.model_validate_json(evidence.model_dump_json())
        with self.database.transaction(write=True) as con:
            self._case(con, merchant_id, evidence.case_id)
            rows = con.execute(
                "SELECT payload FROM coordination_evidence WHERE case_id=? ORDER BY sequence",
                (str(evidence.case_id),),
            ).fetchall()
            existing = [decode(CaseEvidence, row["payload"]) for row in rows]
            for number, item in enumerate(existing, start=1):
                if item.summary == evidence.summary:
                    return number
            con.execute(
                "INSERT INTO coordination_evidence (case_id,payload) VALUES (?,?)",
                (str(evidence.case_id), evidence.model_dump_json()),
            )
            self._audit(con, merchant_id, "coordination.evidence_saved", evidence.case_id)
        return len(existing) + 1

    def case_evidence(self, merchant_id: str, case_id: UUID) -> tuple[CaseEvidence, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT payload FROM coordination_evidence WHERE case_id=? ORDER BY sequence",
                (str(case_id),),
            ).fetchall()
            items = tuple(decode(CaseEvidence, row["payload"]) for row in rows)
            if any(item.case_id != case_id for item in items):
                raise InvalidMemory("stored evidence belongs to another case")
            return items

    def save_cause(self, merchant_id: str, cause: CaseCause) -> CaseCause:
        """Add a cause or replace one by number; the trace keeps how it changed."""
        cause = CaseCause.model_validate_json(cause.model_dump_json())
        with self.database.transaction(write=True) as con:
            self._case(con, merchant_id, cause.case_id)
            con.execute(
                "INSERT INTO coordination_causes VALUES (?,?,?) "
                "ON CONFLICT(case_id,number) DO UPDATE SET payload=excluded.payload",
                (str(cause.case_id), cause.number, cause.model_dump_json()),
            )
            self._audit(con, merchant_id, "coordination.cause_saved", cause.case_id, cause.state)
        return cause

    def case_causes(self, merchant_id: str, case_id: UUID) -> tuple[CaseCause, ...]:
        with self.database.transaction() as con:
            self._case(con, merchant_id, case_id)
            rows = con.execute(
                "SELECT payload,number FROM coordination_causes WHERE case_id=? ORDER BY number",
                (str(case_id),),
            ).fetchall()
            causes = tuple(decode(CaseCause, row["payload"]) for row in rows)
            for cause, row in zip(causes, rows, strict=True):
                if cause.case_id != case_id or cause.number != row["number"]:
                    raise InvalidMemory("stored cause identity mismatch")
            return causes

    def pending_wake_count(self) -> int:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT COUNT(*) FROM coordination_deadlines WHERE kind='wake' AND state='pending'"
            ).fetchone()
            return int(row[0])

    def deadline_is_pending(self, merchant_id: str, deadline_id: UUID) -> bool:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT state, case_id FROM coordination_deadlines WHERE deadline_id=?",
                (str(deadline_id),),
            ).fetchone()
            if row is None:
                return False
            self._case(con, merchant_id, UUID(row["case_id"]))
            return row["state"] == DeadlineState.PENDING

    def deadline_is_due(self, merchant_id: str, deadline_id: UUID, *, at: datetime) -> bool:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT * FROM coordination_deadlines WHERE deadline_id=?",
                (str(deadline_id),),
            ).fetchone()
            if row is None:
                return False
            deadline = self._decode_deadline(row)
            self._case(con, merchant_id, deadline.case_id)
            return deadline.state == DeadlineState.PENDING and timestamp(at) >= deadline.due_at

    def case_watermark(self, merchant_id: str, case_id: UUID) -> tuple[int, int, int]:
        """Latest inbound sequence, trigger count, and feed-event count for one case."""
        with self.database.transaction() as con:
            case = self._case(con, merchant_id, case_id)
            inbound_seq = con.execute(
                "SELECT COALESCE(MAX(m.sequence), 0) FROM coordination_messages m "
                "JOIN coordination_message_cases l ON l.message_id = m.message_id "
                "WHERE l.case_id = ? AND m.direction = ?",
                (str(case_id), INBOUND),
            ).fetchone()[0]
            trigger_count = con.execute(
                "SELECT COUNT(*) FROM coordination_triggers WHERE case_id=?",
                (str(case_id),),
            ).fetchone()[0]
            feed_count = con.execute(
                "SELECT COUNT(*) FROM company_feed_events "
                "WHERE merchant_id=? AND company_order_number=?",
                (merchant_id, case.company_order_number),
            ).fetchone()[0]
            return int(inbound_seq), int(trigger_count), int(feed_count)
