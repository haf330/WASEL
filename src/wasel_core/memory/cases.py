"""Durable implementation of the existing async complete-case storage contract."""

import asyncio

from pydantic import ValidationError

from wasel_core.domain.case_storage import (
    OrderCaseKey,
    OrderCaseLoadResult,
    OrderCaseReplacement,
    OrderCaseWriteResult,
    StoredOrderCase,
)
from wasel_core.domain.cases import OrderCaseFile
from wasel_core.domain.memory import AuditEntry
from wasel_core.memory.database import (
    InvalidMemory,
    MemoryConflict,
    MemoryFailure,
    SQLiteDatabase,
    UnknownCommit,
)


def insert_audit(con, entry: AuditEntry) -> None:
    entry = AuditEntry.model_validate_json(entry.model_dump_json())
    con.execute(
        "INSERT INTO audit(event_id,merchant_id,payload) VALUES (?,?,?)",
        (str(entry.event_id), entry.merchant_id, entry.model_dump_json()),
    )


def decode_case(row) -> StoredOrderCase:
    try:
        record = StoredOrderCase(
            case=OrderCaseFile.model_validate_json(row["payload"]), revision=row["revision"]
        )
        if (
            str(record.key.draft_id) != row["draft_id"]
            or record.key.merchant_id != row["merchant_id"]
        ):
            raise ValueError("stored key mismatch")
        return record
    except (ValidationError, ValueError) as error:
        raise InvalidMemory("stored case is malformed") from error


class SQLiteCaseStorage:
    def __init__(
        self, database: SQLiteDatabase, *, actor_reference: str = "storage:unattributed"
    ) -> None:
        self.database = database
        self.actor_reference = actor_reference

    async def create_case(self, case: OrderCaseFile) -> OrderCaseWriteResult:
        case = OrderCaseFile.model_validate_json(case.model_dump_json())
        return await asyncio.to_thread(self._write, case, None)

    async def replace_case(self, request: OrderCaseReplacement) -> OrderCaseWriteResult:
        request = OrderCaseReplacement.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self._write, request.case, request)

    async def load_case(self, key: OrderCaseKey) -> OrderCaseLoadResult:
        key = OrderCaseKey.model_validate_json(key.model_dump_json())
        return await asyncio.to_thread(self._load, key)

    def _load(self, key: OrderCaseKey) -> OrderCaseLoadResult:
        try:
            with self.database.transaction() as con:
                row = con.execute(
                    "SELECT * FROM cases WHERE draft_id=? AND merchant_id=?",
                    (str(key.draft_id), key.merchant_id),
                ).fetchone()
                if row is None:
                    return OrderCaseLoadResult(key=key, status="not_found", reason="no scoped case")
                stored = decode_case(row)
            return OrderCaseLoadResult(key=key, status="found", stored=stored)
        except MemoryFailure as error:
            status = (
                "invalid_stored_data"
                if isinstance(error, InvalidMemory)
                else "temporarily_unavailable"
            )
            return OrderCaseLoadResult(key=key, status=status, reason=str(error))

    def _write(self, case: OrderCaseFile, replacement: OrderCaseReplacement | None):
        key = OrderCaseKey.for_case(case)
        fingerprint = (
            replacement.fingerprint()
            if replacement
            else OrderCaseWriteResult.fingerprint_for_create(case)
        )

        def result(status, *, stored=None, reason=None):
            return OrderCaseWriteResult(
                key=key, input_fingerprint=fingerprint, status=status, stored=stored, reason=reason
            )

        try:
            with self.database.transaction(write=True) as con:
                if replacement is None:
                    if con.execute(
                        "SELECT 1 FROM cases WHERE draft_id=?", (str(key.draft_id),)
                    ).fetchone():
                        return result("already_exists", reason="draft identity already exists")
                    revision = 1
                    con.execute(
                        "INSERT INTO cases VALUES (?,?,?,?)",
                        (str(key.draft_id), key.merchant_id, revision, case.model_dump_json()),
                    )
                    action = "case.created"
                else:
                    row = con.execute(
                        "SELECT * FROM cases WHERE draft_id=? AND merchant_id=?",
                        (str(key.draft_id), key.merchant_id),
                    ).fetchone()
                    if row is None:
                        return result("not_found", reason="no scoped case")
                    stored = decode_case(row)
                    if stored.revision != replacement.expected_revision:
                        return result("revision_conflict", reason="expected revision is stale")
                    revision = stored.revision + 1
                    con.execute(
                        "UPDATE cases SET revision=?,payload=? WHERE draft_id=? AND merchant_id=?",
                        (revision, case.model_dump_json(), str(key.draft_id), key.merchant_id),
                    )
                    action = "case.replaced"
                insert_audit(
                    con,
                    AuditEntry(
                        merchant_id=key.merchant_id,
                        actor_reference=self.actor_reference,
                        action=action,
                        subject_reference=str(key.draft_id),
                        outcome="saved",
                    ),
                )
            return result("saved", stored=StoredOrderCase(case=case, revision=revision))
        except MemoryFailure as error:
            if isinstance(error, UnknownCommit):
                status = "unknown"
            elif isinstance(error, (InvalidMemory, MemoryConflict)):
                status = "invalid_stored_data"
            else:
                status = "temporarily_unavailable"
            return result(status, reason=str(error))
