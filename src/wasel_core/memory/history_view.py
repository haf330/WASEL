"""Read-only, merchant-scoped snapshots of existing synthetic business evidence."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from wasel_core.domain.memory import SubmissionAttempt
from wasel_core.domain.order_review import ReviewKey
from wasel_core.memory.cases import decode_case
from wasel_core.memory.database import (
    APPLICATION_ID,
    SCHEMA_VERSION,
    InvalidMemory,
    MemoryNotFound,
    MemoryUnavailable,
)
from wasel_core.memory.operations import decode
from wasel_core.memory.order_history import SQLiteOrderHistory
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.memory.submissions import SQLiteSubmissions


class _Snapshot:
    """Let existing validated stores share one read transaction; deny write requests."""

    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def transaction(self, *, write=False):
        if write:
            raise ValueError("history viewer is read-only")
        yield self.connection


class HistoryView:
    def __init__(self, path: Path, merchant_id: str, *, dataset: str):
        if dataset != "synthetic":
            raise ValueError("history viewer requires synthetic data")
        if not merchant_id.strip():
            raise ValueError("select one merchant at startup")
        self.path = path.resolve()
        self.merchant_id = merchant_id
        # Validate eagerly. Never create or upgrade a database.
        with self.snapshot():
            pass

    @contextmanager
    def snapshot(self):
        con = None
        try:
            con = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=1)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only=ON")
            con.execute("BEGIN")
            if con.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                raise InvalidMemory("not a WASEL application database")
            if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise InvalidMemory("database needs an explicit upgrade outside the viewer")
            yield _Snapshot(con)
        except sqlite3.Error as error:
            if (getattr(error, "sqlite_errorcode", 0) & 0xFF) in (
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
                sqlite3.SQLITE_CANTOPEN,
            ):
                raise MemoryUnavailable("history database unavailable") from error
            raise InvalidMemory("history database is unusable") from error
        finally:
            if con is not None:
                con.close()

    def _read(self, db, key):
        histories = SQLiteOrderHistory(db).load(key)
        submission = SQLiteSubmissions(db).load(key)
        reconciliation = SQLiteReconciliations(db).load(key)
        try:
            review = SQLiteOrderReviews(db).load(key)
        except MemoryNotFound:
            review = None
        con = db.connection
        row = con.execute(
            "SELECT * FROM cases WHERE merchant_id=? AND draft_id=?",
            (key.merchant_id, str(key.draft_id)),
        ).fetchone()
        case = decode_case(row).case if row else None
        # A legacy confirmed review/case is selectable without inventing an archive.
        if histories:
            confirmation = histories[-1].confirmation
            order = histories[-1].summaries[-1].order
        elif submission:
            confirmation = submission.review.confirmation
            order = submission.journal.request.order
        elif review and review.confirmation:
            confirmation, order = review.confirmation, review.request.order
        elif case and case.confirmation:
            confirmation, order = case.confirmation, case.order
        else:
            return None
        attempts = ()
        if submission:
            reference = str(submission.journal.request.submission_reference)
            attempts = tuple(
                decode(SubmissionAttempt, row["payload"])
                for row in con.execute(
                    "SELECT payload FROM attempts WHERE reference=? ORDER BY sequence", (reference,)
                )
            )
            for attempt in attempts:
                if (
                    str(attempt.submission_reference) != reference
                    or attempt.attempt_id != submission.attempt_id
                    or (attempt.kind == "result" and attempt.result != submission.result)
                    or (
                        attempt.kind in ("prepared", "dispatch_started")
                        and attempt.recorded_at != submission.journal.recorded_at
                    )
                    or (
                        attempt.kind == "interrupted"
                        and attempt.recorded_at != submission.interrupted_at
                    )
                ):
                    raise InvalidMemory("submission attempt evidence mismatch")
        return {
            "key": key,
            "order": order,
            "confirmation": confirmation,
            "histories": histories,
            "submission": submission,
            "attempts": attempts,
            "reconciliation": reconciliation,
            "company_order_number": (
                reconciliation.result.company_order_number
                if reconciliation
                and reconciliation.result
                and reconciliation.result.status == "found"
                else submission.result.company_order_number
                if submission and submission.result
                else case.company_order_number
                if case
                else None
            ),
            "submission_history_reference": next(
                (
                    h.reference
                    for h in histories
                    if submission and h.confirmation == submission.review.confirmation
                ),
                None,
            ),
        }

    def read(self, draft_id: UUID | None = None, *, query=""):
        """List and selected detail come from one SQLite snapshot, including legacy records."""
        with self.snapshot() as db:
            keys = db.connection.execute(
                "SELECT draft_id FROM order_history WHERE merchant_id=? UNION "
                "SELECT draft_id FROM order_reviews WHERE merchant_id=? UNION "
                "SELECT draft_id FROM cases WHERE merchant_id=? UNION "
                "SELECT draft_id FROM submission_executions WHERE merchant_id=?",
                (self.merchant_id,) * 4,
            ).fetchall()
            orders, selected = [], None
            for row in keys:
                try:
                    key = ReviewKey(merchant_id=self.merchant_id, draft_id=row["draft_id"])
                except ValueError as error:
                    raise InvalidMemory("invalid stored order identifier") from error
                item = self._read(db, key)
                if item is None:
                    continue
                if key.draft_id == draft_id:
                    selected = item
                orders.append(item)
            if draft_id is not None and selected is None:
                raise MemoryNotFound("confirmed order not found in this merchant scope")
            orders.sort(
                key=lambda item: (item["confirmation"].confirmed_at, str(item["key"].draft_id)),
                reverse=True,
            )
            query = query.casefold().strip()
            orders = [
                item
                for item in orders
                if query
                in " ".join(
                    (
                        item["order"].customer_name,
                        str(item["key"].draft_id),
                        item["company_order_number"] or "",
                        item["confirmation"].confirmed_at.isoformat(),
                    )
                ).casefold()
            ]
            return orders, selected
