"""Staff handoffs for order changes (AM8), stored independently of coordination."""

from datetime import UTC, datetime
from sqlite3 import Connection
from uuid import UUID, uuid4

from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import MemoryConflict


def record_change_request(
    database: SQLiteDatabase,
    *,
    order_number: str,
    status: str | None,
    merchant_words: str,
    merchant_id: str,
    requested_at: datetime,
    request_id: UUID | None = None,
) -> str:
    """Keep the merchant's words verbatim. Use None when the order status is unknown.

    Pass the same ID and fields on a retry.
    """
    if requested_at.utcoffset() is None:
        raise ValueError("The request time must include a time zone.")
    key = str(request_id or uuid4())
    fields = (
        order_number,
        status,
        merchant_words,
        merchant_id,
        requested_at.astimezone(UTC).isoformat(timespec="microseconds"),
    )
    with database.transaction(write=True) as con:
        inserted = con.execute(
            "INSERT INTO change_requests (id, order_number, status, merchant_words, merchant_id, "
            "requested_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            (key, *fields),
        )
        if inserted.rowcount == 0:
            earlier = con.execute(
                "SELECT order_number, status, merchant_words, merchant_id, requested_at "
                "FROM change_requests WHERE id=?",
                (key,),
            ).fetchone()
            if tuple(earlier) != fields:
                raise MemoryConflict("change request id already records a different request")
    return key


def open_change_requests(database: SQLiteDatabase) -> list[dict]:
    with database.transaction() as con:
        rows = con.execute(
            "SELECT id, order_number, status, merchant_words, merchant_id, requested_at "
            "FROM change_requests WHERE closed_at IS NULL ORDER BY requested_at, id"
        ).fetchall()
    return [dict(row) for row in rows]


def close_change_request(con: Connection, request_id: str, actor: str, at: datetime) -> bool:
    """Close an open request in the same transaction as the staff action record."""
    closed = con.execute(
        "UPDATE change_requests SET closed_by=?, closed_at=? WHERE id=? AND closed_at IS NULL",
        (actor, at.astimezone(UTC).isoformat(), request_id),
    )
    return closed.rowcount == 1
