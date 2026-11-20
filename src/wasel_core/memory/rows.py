"""Row helpers shared by the SQLite stores: decoding records, cases and times, writing audit."""

from datetime import datetime

from pydantic import TypeAdapter, ValidationError

from wasel_core.domain.case_storage import StoredOrderCase
from wasel_core.domain.cases import OrderCaseFile
from wasel_core.domain.memory import AuditEntry
from wasel_core.domain.records import Timestamp
from wasel_core.memory.errors import InvalidMemory


def decode(record_type, payload):
    try:
        return record_type.model_validate_json(payload)
    except ValidationError as error:
        raise InvalidMemory("stored operation record is malformed") from error


def timestamp(at: datetime) -> datetime:
    return TypeAdapter(Timestamp).validate_python(at)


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
