"""Scoped operation history and append-only journals, for trusted synthetic callers."""

from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from wasel_core.domain.memory import (
    AuditEntry,
    Conversation,
    ConversationMessage,
    MessageIdentity,
    SubmissionAttempt,
    SubmissionJournal,
)
from wasel_core.domain.records import Timestamp
from wasel_core.memory.cases import insert_audit
from wasel_core.memory.database import InvalidMemory, MemoryConflict, MemoryNotFound, SQLiteDatabase


def decode(record_type, payload):
    try:
        return record_type.model_validate_json(payload)
    except ValidationError as error:
        raise InvalidMemory("stored operation record is malformed") from error


def timestamp(at: datetime) -> datetime:
    return TypeAdapter(Timestamp).validate_python(at)


class SQLiteOperationMemory:
    def __init__(
        self, database: SQLiteDatabase, *, actor_reference: str = "storage:unattributed"
    ) -> None:
        self.database = database
        self.actor_reference = actor_reference

    def _conversation(self, con, merchant_id: str, conversation_id: UUID) -> Conversation:
        row = con.execute(
            "SELECT payload FROM conversations WHERE id=? AND merchant_id=?",
            (str(conversation_id), merchant_id),
        ).fetchone()
        if row is None:
            raise MemoryNotFound("conversation absent in supplied merchant scope")
        record = decode(Conversation, row["payload"])
        if record.merchant_id != merchant_id or record.conversation_id != conversation_id:
            raise InvalidMemory("stored conversation scope mismatch")
        return record

    def open_conversation(self, conversation: Conversation) -> None:
        record = Conversation.model_validate_json(conversation.model_dump_json())
        if record.closed_at is not None:
            raise ValueError("opening requires an active conversation")
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO conversations VALUES (?,?,?,?,?,?)",
                (
                    str(record.conversation_id),
                    record.merchant_id,
                    record.actor_reference,
                    record.channel,
                    None,
                    record.model_dump_json(),
                ),
            )
            insert_audit(
                con,
                AuditEntry(
                    merchant_id=record.merchant_id,
                    actor_reference=self.actor_reference,
                    action="conversation.opened",
                    subject_reference=str(record.conversation_id),
                    outcome="saved",
                ),
            )

    def close_conversation(self, merchant_id: str, conversation_id: UUID, at: datetime) -> None:
        at = timestamp(at)
        with self.database.transaction(write=True) as con:
            record = self._conversation(con, merchant_id, conversation_id)
            if record.closed_at is not None:
                raise MemoryConflict("conversation is already closed")
            record = Conversation.model_validate(record.model_dump() | {"closed_at": at})
            rows = con.execute(
                "SELECT payload FROM messages WHERE conversation_id=?", (str(conversation_id),)
            ).fetchall()
            if any(decode(ConversationMessage, row["payload"]).recorded_at > at for row in rows):
                raise ValueError("cannot close before a stored message")
            con.execute(
                "UPDATE conversations SET closed_at=?,payload=? WHERE id=?",
                (at.isoformat(), record.model_dump_json(), str(conversation_id)),
            )
            insert_audit(
                con,
                AuditEntry(
                    merchant_id=merchant_id,
                    actor_reference=self.actor_reference,
                    action="conversation.closed",
                    subject_reference=str(conversation_id),
                    outcome="saved",
                    recorded_at=at,
                ),
            )

    def claim_message(self, identity: MessageIdentity, at: datetime) -> bool:
        identity = MessageIdentity.model_validate_json(identity.model_dump_json())
        at = timestamp(at)
        with self.database.transaction(write=True) as con:
            return (
                con.execute(
                    "INSERT OR IGNORE INTO seen_messages VALUES (?,?)",
                    (identity.fingerprint(), at.isoformat()),
                ).rowcount
                == 1
            )

    def append_message(self, message: ConversationMessage) -> bool:
        message = ConversationMessage.model_validate_json(message.model_dump_json())
        with self.database.transaction(write=True) as con:
            record = self._conversation(con, message.merchant_id, message.conversation_id)
            if record.closed_at is not None or message.recorded_at < record.opened_at:
                raise MemoryConflict("message requires an open operation and a valid event time")
            if record.channel != message.identity.channel:
                raise ValueError("message channel does not match conversation")
            if message.direction == "incoming":
                if message.identity.sender_reference != record.actor_reference:
                    raise ValueError("incoming sender does not match conversation actor")
                if (
                    con.execute(
                        "INSERT OR IGNORE INTO seen_messages VALUES (?,?)",
                        (message.identity.fingerprint(), message.recorded_at.isoformat()),
                    ).rowcount
                    == 0
                ):
                    return False
            identity = f"{message.direction}:{message.identity.fingerprint()}"
            if con.execute("SELECT 1 FROM messages WHERE identity=?", (identity,)).fetchone():
                return False
            con.execute(
                "INSERT INTO messages(identity,conversation_id,merchant_id,payload) "
                "VALUES (?,?,?,?)",
                (
                    identity,
                    str(message.conversation_id),
                    message.merchant_id,
                    message.model_dump_json(),
                ),
            )
        return True

    def messages(self, merchant_id: str, conversation_id: UUID) -> tuple[ConversationMessage, ...]:
        with self.database.transaction() as con:
            self._conversation(con, merchant_id, conversation_id)
            rows = con.execute(
                "SELECT payload FROM messages WHERE conversation_id=? AND merchant_id=? "
                "ORDER BY sequence",
                (str(conversation_id), merchant_id),
            ).fetchall()
            records = tuple(decode(ConversationMessage, row["payload"]) for row in rows)
            if any(
                r.merchant_id != merchant_id or r.conversation_id != conversation_id
                for r in records
            ):
                raise InvalidMemory("stored message scope mismatch")
            return records

    def delete_messages(self, merchant_id: str, conversation_id: UUID, actor: str) -> int:
        with self.database.transaction(write=True) as con:
            self._conversation(con, merchant_id, conversation_id)
            count = con.execute(
                "DELETE FROM messages WHERE conversation_id=? AND merchant_id=?",
                (str(conversation_id), merchant_id),
            ).rowcount
            insert_audit(
                con,
                AuditEntry(
                    merchant_id=merchant_id,
                    actor_reference=actor,
                    action="conversation.messages_deleted",
                    subject_reference=str(conversation_id),
                    outcome="deleted",
                ),
            )
            # Keep receipt-ID tombstones: deleting bodies must not cause duplicate processing.
            return count

    def append_audit(self, entry: AuditEntry) -> None:
        with self.database.transaction(write=True) as con:
            insert_audit(con, entry)

    def audit(self, merchant_id: str) -> tuple[AuditEntry, ...]:
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT payload FROM audit WHERE merchant_id=? ORDER BY sequence", (merchant_id,)
            ).fetchall()
            records = tuple(decode(AuditEntry, row["payload"]) for row in rows)
            if any(r.merchant_id != merchant_id for r in records):
                raise InvalidMemory("stored audit scope mismatch")
            return records

    def save_journal(self, journal: SubmissionJournal) -> None:
        journal = SubmissionJournal.model_validate_json(journal.model_dump_json())
        reference = str(journal.request.submission_reference)
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT payload FROM journals WHERE reference=?", (reference,)
            ).fetchone()
            if row is not None:
                if decode(SubmissionJournal, row["payload"]).fingerprint() != journal.fingerprint():
                    raise MemoryConflict("submission reference cannot change journal inputs")
                return
            con.execute(
                "INSERT INTO journals VALUES (?,?,?)",
                (reference, journal.request.order.merchant_id, journal.model_dump_json()),
            )
            insert_audit(
                con,
                AuditEntry(
                    merchant_id=journal.request.order.merchant_id,
                    actor_reference=self.actor_reference,
                    action="submission.prepared",
                    subject_reference=reference,
                    outcome="saved",
                    recorded_at=journal.recorded_at,
                ),
            )

    def _journal(self, con, merchant_id: str, reference: UUID) -> SubmissionJournal | None:
        row = con.execute(
            "SELECT payload FROM journals WHERE reference=? AND merchant_id=?",
            (str(reference), merchant_id),
        ).fetchone()
        if row is None:
            return None
        record = decode(SubmissionJournal, row["payload"])
        if (
            record.request.submission_reference != reference
            or record.request.order.merchant_id != merchant_id
        ):
            raise InvalidMemory("stored journal scope mismatch")
        return record

    def journal(self, merchant_id: str, reference: UUID) -> SubmissionJournal | None:
        with self.database.transaction() as con:
            return self._journal(con, merchant_id, reference)

    def append_attempt(self, attempt: SubmissionAttempt) -> None:
        attempt = SubmissionAttempt.model_validate_json(attempt.model_dump_json())
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT merchant_id FROM journals WHERE reference=?",
                (str(attempt.submission_reference),),
            ).fetchone()
            if row is None:
                raise MemoryNotFound("save the exact journal before recording an attempt")
            journal = self._journal(con, row["merchant_id"], attempt.submission_reference)
            if attempt.recorded_at < journal.recorded_at:
                raise ValueError("attempt cannot precede saved request")
            if attempt.result is not None and not attempt.result.matches_request(journal.request):
                raise ValueError("attempt outcome does not match original request")
            previous = con.execute(
                "SELECT reference FROM attempts WHERE attempt_id=? LIMIT 1",
                (str(attempt.attempt_id),),
            ).fetchone()
            if previous is not None and previous["reference"] != str(attempt.submission_reference):
                raise MemoryConflict("an attempt cannot belong to another submission")
            con.execute(
                "INSERT INTO attempts(event_id,attempt_id,reference,kind,payload) "
                "VALUES (?,?,?,?,?)",
                (
                    str(attempt.event_id),
                    str(attempt.attempt_id),
                    str(attempt.submission_reference),
                    attempt.kind,
                    attempt.model_dump_json(),
                ),
            )
            insert_audit(
                con,
                AuditEntry(
                    merchant_id=journal.request.order.merchant_id,
                    actor_reference=self.actor_reference,
                    action=f"submission.{attempt.kind}",
                    subject_reference=str(attempt.submission_reference),
                    outcome="recorded",
                    recorded_at=attempt.recorded_at,
                ),
            )

    def attempts(self, merchant_id: str, reference: UUID) -> tuple[SubmissionAttempt, ...]:
        with self.database.transaction() as con:
            if self._journal(con, merchant_id, reference) is None:
                return ()
            rows = con.execute(
                "SELECT payload FROM attempts WHERE reference=? ORDER BY sequence",
                (str(reference),),
            ).fetchall()
            records = tuple(decode(SubmissionAttempt, row["payload"]) for row in rows)
            if any(r.submission_reference != reference for r in records):
                raise InvalidMemory("stored attempt scope mismatch")
            return records
