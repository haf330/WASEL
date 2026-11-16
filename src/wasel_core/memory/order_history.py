"""Immutable synthetic confirmation archives and a trusted local timeline read."""

from wasel_core.domain.order_history import ConfirmedOrderHistory
from wasel_core.memory.database import InvalidMemory, MemoryConflict
from wasel_core.memory.operations import decode
from wasel_core.memory.submissions import SQLiteSubmissions


class SQLiteOrderHistory:
    def __init__(self, database):
        self.database = database

    def save(self, history: ConfirmedOrderHistory):
        history = ConfirmedOrderHistory.model_validate_json(history.model_dump_json())
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT payload FROM order_history WHERE reference=?", (history.reference,)
            ).fetchone()
            if row:
                if decode(ConfirmedOrderHistory, row["payload"]) != history:
                    raise MemoryConflict("confirmation archive already contains different evidence")
                return history
            con.execute(
                "INSERT INTO order_history(reference,merchant_id,draft_id,payload) "
                "VALUES (?,?,?,?)",
                (
                    history.reference,
                    history.key.merchant_id,
                    str(history.key.draft_id),
                    history.model_dump_json(),
                ),
            )
        return history

    def load(self, key):
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM order_history WHERE merchant_id=? AND draft_id=? ORDER BY sequence",
                (key.merchant_id, str(key.draft_id)),
            ).fetchall()
            histories = []
            for row in rows:
                history = decode(ConfirmedOrderHistory, row["payload"])
                if history.key != key or history.reference != row["reference"]:
                    raise InvalidMemory("stored history identity mismatch")
                histories.append(history)
            return tuple(histories)

    def timeline(self, key):
        """Existing submission evidence stays authoritative; absent legacy history is explicit.

        Call after the serialized turn. These two reads are not a live transaction snapshot.
        """
        histories = self.load(key)
        execution = SQLiteSubmissions(self.database).load(key)
        matching = next(
            (
                h.reference
                for h in histories
                if execution and h.confirmation == execution.review.confirmation
            ),
            None,
        )
        return {
            "confirmations": histories,
            "submission": execution,
            "submission_history_reference": matching,
            "history_available": bool(histories),
        }
