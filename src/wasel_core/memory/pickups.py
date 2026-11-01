"""Durable synthetic pickup requests: claim once, then record one send outcome."""

from uuid import UUID

from wasel_core.domain.memory import AuditEntry
from wasel_core.domain.pickup import PickupRequest, PickupRequestState
from wasel_core.memory.cases import insert_audit
from wasel_core.memory.database import (
    InvalidMemory,
    MemoryConflict,
    MemoryNotFound,
    SQLiteDatabase,
)
from wasel_core.memory.operations import decode


class SQLitePickupRequests:
    def __init__(self, database: SQLiteDatabase, *, actor_reference="storage:unattributed"):
        self.database = database
        self.actor_reference = actor_reference

    def _load(self, con, merchant_id, reference):
        row = con.execute(
            "SELECT state,payload FROM pickup_requests WHERE reference=? AND merchant_id=?",
            (str(reference), merchant_id),
        ).fetchone()
        if row is None:
            raise MemoryNotFound("pickup request absent in supplied merchant scope")
        request = decode(PickupRequest, row["payload"])
        if (
            request.pickup_reference != reference
            or request.merchant_id != merchant_id
            or request.state != row["state"]
        ):
            raise InvalidMemory("stored pickup request identity/state mismatch")
        return request

    def load(self, merchant_id: str, reference: UUID) -> PickupRequest:
        with self.database.transaction() as con:
            return self._load(con, merchant_id, reference)

    def _audit(self, con, request):
        insert_audit(
            con,
            AuditEntry(
                merchant_id=request.merchant_id,
                actor_reference=self.actor_reference,
                action="pickup.saved",
                subject_reference=str(request.pickup_reference),
                outcome=str(request.state),
            ),
        )

    def create(self, request: PickupRequest) -> PickupRequest:
        """Save a held or claimed request; an existing reference is a conflict."""
        request = PickupRequest.model_validate_json(request.model_dump_json())
        if request.state not in (PickupRequestState.HELD, PickupRequestState.CLAIMED):
            raise ValueError("new pickup request must be held or claimed")
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO pickup_requests VALUES (?,?,?,?)",
                (
                    str(request.pickup_reference),
                    request.merchant_id,
                    request.state,
                    request.model_dump_json(),
                ),
            )
            self._audit(con, request)
        return request

    def record_outcome(self, request: PickupRequest) -> PickupRequest:
        """Replace a claimed request with its send outcome, once."""
        request = PickupRequest.model_validate_json(request.model_dump_json())
        if request.state in (PickupRequestState.HELD, PickupRequestState.CLAIMED):
            raise ValueError("outcome must be sent, failed or unknown")
        with self.database.transaction(write=True) as con:
            current = self._load(con, request.merchant_id, request.pickup_reference)
            if current.state != PickupRequestState.CLAIMED:
                raise MemoryConflict("pickup outcome already recorded")
            claimed = request.model_dump(exclude={"state", "send_result", "detail"})
            if current.model_dump(exclude={"state", "send_result", "detail"}) != claimed:
                raise MemoryConflict("outcome does not match the claimed pickup request")
            con.execute(
                "UPDATE pickup_requests SET state=?,payload=? WHERE reference=? AND merchant_id=?",
                (
                    request.state,
                    request.model_dump_json(),
                    str(request.pickup_reference),
                    request.merchant_id,
                ),
            )
            self._audit(con, request)
        return request
