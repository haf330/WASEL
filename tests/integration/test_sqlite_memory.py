import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from wasel_core.domain.case_storage import OrderCaseKey, OrderCaseReplacement
from wasel_core.domain.memory import (
    Conversation,
    ConversationMessage,
    MessageIdentity,
    SubmissionAttempt,
)
from wasel_core.memory.cases import SQLiteCaseStorage
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import (
    InvalidMemory,
    MemoryConflict,
    MemoryNotFound,
    MemoryUnavailable,
)
from wasel_core.memory.operations import SQLiteOperationMemory


def test_case_restart_scope_and_exact_decimal(database, sample_case):
    store = SQLiteCaseStorage(database)
    result = asyncio.run(store.create_case(sample_case))
    assert result.matches_create(sample_case) and result.stored.revision == 1
    reopened = SQLiteCaseStorage(SQLiteDatabase(database.path, dataset="synthetic"))
    loaded = asyncio.run(reopened.load_case(result.key))
    assert loaded.stored.case.model_dump_json() == sample_case.model_dump_json()
    assert str(loaded.stored.case.order.order_price) == "12.30"
    foreign = OrderCaseKey(draft_id=sample_case.draft_id, merchant_id="other")
    assert asyncio.run(reopened.load_case(foreign)).status == "not_found"
    assert asyncio.run(reopened.create_case(sample_case)).status == "already_exists"


def test_atomic_revision_with_two_writers(database, sample_case):
    store = SQLiteCaseStorage(database)
    asyncio.run(store.create_case(sample_case))
    request = OrderCaseReplacement(case=sample_case, expected_revision=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(asyncio.run, store.replace_case(request)) for _ in range(2)]
        statuses = sorted(f.result().status for f in futures)
    assert statuses == ["revision_conflict", "saved"]
    assert asyncio.run(store.load_case(request.key)).stored.revision == 2


def test_corruption_is_not_absence(database, sample_case):
    store = SQLiteCaseStorage(database)
    saved = asyncio.run(store.create_case(sample_case))
    with database.transaction(write=True) as con:
        con.execute("UPDATE cases SET payload='{}'")
    assert asyncio.run(store.load_case(saved.key)).status == "invalid_stored_data"
    request = OrderCaseReplacement(case=sample_case, expected_revision=1)
    assert asyncio.run(store.replace_case(request)).status == "invalid_stored_data"


def test_case_and_audit_rollback_together(database, sample_case):
    with database.transaction(write=True) as con:
        con.execute(
            "CREATE TRIGGER fail_audit BEFORE INSERT ON audit BEGIN "
            "SELECT RAISE(ABORT, 'injected'); END"
        )
    store = SQLiteCaseStorage(database)
    assert asyncio.run(store.create_case(sample_case)).status != "saved"
    assert asyncio.run(store.load_case(OrderCaseKey.for_case(sample_case))).status == "not_found"


def test_uncertain_commit_does_not_claim_failure(database, sample_case, monkeypatch):
    original = sqlite3.connect

    class LostAcknowledgment(sqlite3.Connection):
        def commit(self):
            super().commit()
            raise sqlite3.OperationalError("injected acknowledgment loss")

    def connect(*args, **kwargs):
        return original(*args, **kwargs, factory=LostAcknowledgment)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect)
        result = asyncio.run(SQLiteCaseStorage(database).create_case(sample_case))
    assert result.status == "unknown" and result.stored is None
    assert asyncio.run(SQLiteCaseStorage(database).load_case(result.key)).status == "found"


def test_locked_database_returns_without_hidden_retry(database, sample_case):
    bounded = SQLiteDatabase(database.path, dataset="synthetic", timeout_seconds=0.01)
    with database.transaction(write=True):
        result = asyncio.run(SQLiteCaseStorage(bounded).create_case(sample_case))
    assert result.status == "temporarily_unavailable"
    assert asyncio.run(SQLiteCaseStorage(database).load_case(result.key)).status == "not_found"


def test_explicit_setup_and_upgrade(tmp_path, sample_case):
    path = tmp_path / "old.sqlite3"
    with pytest.raises(MemoryUnavailable):
        SQLiteDatabase(path, dataset="synthetic")
    assert not path.exists()
    SQLiteDatabase.initialize(path, dataset="synthetic", version=1)
    with sqlite3.connect(path) as con:
        con.execute(
            "INSERT INTO cases VALUES (?,?,?,?)",
            (
                str(sample_case.draft_id),
                sample_case.order.merchant_id,
                1,
                sample_case.model_dump_json(),
            ),
        )
    with pytest.raises(InvalidMemory, match="upgrade"):
        SQLiteDatabase(path, dataset="synthetic")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    database = SQLiteDatabase(path, dataset="synthetic")
    assert (
        asyncio.run(
            SQLiteCaseStorage(database).load_case(OrderCaseKey.for_case(sample_case))
        ).status
        == "found"
    )
    with pytest.raises(FileExistsError):
        SQLiteDatabase.initialize(path, dataset="synthetic")


def test_real_dataset_cannot_open(database):
    with pytest.raises(ValueError, match="real-data"):
        SQLiteDatabase(database.path, dataset="real")


def test_conversation_scope_dedup_close_and_delete(database):
    memory = SQLiteOperationMemory(database)
    now = datetime.now(UTC)
    conversation = Conversation(
        merchant_id="m", actor_reference="a", channel="whatsapp", operation="intake", opened_at=now
    )
    memory.open_conversation(conversation)
    with pytest.raises(MemoryConflict):
        memory.open_conversation(
            Conversation(
                merchant_id="other", actor_reference="a", channel="whatsapp", operation="intake"
            )
        )
    message = ConversationMessage(
        conversation_id=conversation.conversation_id,
        merchant_id="m",
        identity=MessageIdentity(
            channel="whatsapp",
            integration_reference="fixture",
            sender_reference="a",
            message_id="message-1",
        ),
        direction="incoming",
        text="Exact synthetic message  text",
        reply_to_message_id="earlier",
        recorded_at=now,
    )
    assert memory.append_message(message)
    assert not memory.append_message(message)
    reopened = SQLiteOperationMemory(SQLiteDatabase(database.path, dataset="synthetic"))
    assert reopened.messages("m", conversation.conversation_id) == (message,)
    with pytest.raises(MemoryNotFound):
        reopened.messages("foreign", conversation.conversation_id)
    memory.close_conversation("m", conversation.conversation_id, now + timedelta(seconds=1))
    memory.open_conversation(
        Conversation(
            merchant_id="other", actor_reference="a", channel="whatsapp", operation="intake"
        )
    )
    assert memory.delete_messages("m", conversation.conversation_id, "admin") == 1
    assert memory.messages("m", conversation.conversation_id) == ()
    assert memory.audit("m")[-1].action == "conversation.messages_deleted"
    assert not memory.claim_message(message.identity, now)
    assert "Exact synthetic" not in str(memory.audit("m"))


def test_journal_restart_binding_and_atomic_audit(database, submission_journal):
    memory = SQLiteOperationMemory(database)
    memory.save_journal(submission_journal)
    reference = submission_journal.request.submission_reference
    attempt = SubmissionAttempt(
        attempt_id=uuid4(),
        submission_reference=reference,
        kind="dispatch_started",
        recorded_at=datetime.now(UTC),
    )
    memory.append_attempt(attempt)
    reopened = SQLiteOperationMemory(SQLiteDatabase(database.path, dataset="synthetic"))
    assert (
        reopened.journal(submission_journal.request.order.merchant_id, reference)
        == submission_journal
    )
    assert reopened.attempts(submission_journal.request.order.merchant_id, reference) == (attempt,)
    assert reopened.journal("foreign", reference) is None
    assert reopened.attempts("foreign", reference) == ()
    with database.transaction(write=True) as con:
        con.execute(
            "CREATE TRIGGER fail_audit BEFORE INSERT ON audit BEGIN "
            "SELECT RAISE(ABORT, 'injected'); END"
        )
    next_event = SubmissionAttempt(
        attempt_id=uuid4(),
        submission_reference=reference,
        kind="prepared",
        recorded_at=datetime.now(UTC),
    )
    with pytest.raises(MemoryConflict):
        reopened.append_attempt(next_event)
    assert reopened.attempts(submission_journal.request.order.merchant_id, reference) == (attempt,)


def test_journal_requires_prepare_and_is_immutable(database, submission_journal):
    from wasel_core.domain.memory import SubmissionJournal

    memory = SQLiteOperationMemory(database)
    reference = submission_journal.request.submission_reference
    attempt = SubmissionAttempt(
        attempt_id=uuid4(),
        submission_reference=reference,
        kind="prepared",
        recorded_at=datetime.now(UTC),
    )
    with pytest.raises(MemoryNotFound):
        memory.append_attempt(attempt)
    memory.save_journal(submission_journal)
    changed = SubmissionJournal.model_validate(
        submission_journal.model_dump() | {"translated_parameters_json": '{"changed":true}'}
    )
    with pytest.raises(MemoryConflict):
        memory.save_journal(changed)
    with pytest.raises(MemoryConflict):
        with database.transaction(write=True) as con:
            con.execute("UPDATE audit SET payload='{}'")


def test_audit_attributes_storage_caller_not_order_creator(
    database, sample_case, submission_journal
):
    store = SQLiteCaseStorage(database, actor_reference="fixture:storage-writer")
    assert asyncio.run(store.create_case(sample_case)).status == "saved"
    memory = SQLiteOperationMemory(database, actor_reference="fixture:journal-writer")
    memory.save_journal(submission_journal)
    entries = memory.audit(sample_case.order.merchant_id)
    assert entries[0].actor_reference == "fixture:storage-writer"
    assert entries[1].actor_reference == "fixture:journal-writer"
