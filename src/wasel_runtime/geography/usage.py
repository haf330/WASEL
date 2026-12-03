"""Durable usage accounting shared by model callers and geographic evaluations."""

import sqlite3
import threading
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Self
from uuid import uuid4

from wasel_core.geography.execution import LimitReached
from wasel_core.memory.database import enable_wal_mode

NO_LIMIT = "none"


def _stored(limit: Decimal | None) -> str:
    if limit is None:
        return NO_LIMIT
    if not limit.is_finite() or limit <= 0:
        raise ValueError("usage limit must be greater than zero")
    return str(limit)


class UsageLedger:
    def __init__(
        self, path: Path, expected_limit: Decimal | None, *, timeout_seconds: float = 5.0
    ) -> None:
        self.path = path
        self.limit_usd = expected_limit
        self.timeout_seconds = timeout_seconds
        self.lock_wait_failures = 0
        self._stats_lock = threading.Lock()
        if not path.is_file():
            raise ValueError("usage_ledger_missing: run budget-init explicitly")
        with self._connect() as db:
            row = db.execute("SELECT limit_usd FROM budget WHERE id=1").fetchone()
            if row is None or row[0] != _stored(expected_limit):
                raise ValueError("usage_ledger_limit_mismatch: run budget-set-limit")

    @classmethod
    def open_or_initialize(
        cls,
        path: Path,
        expected_limit: Decimal | None,
        *,
        timeout_seconds: float = 5.0,
        wal: bool = True,
    ) -> Self:
        """Create a missing ledger once; still verify any existing ledger's limit."""
        if not path.is_file():
            try:
                cls.initialize(path, expected_limit)
            except FileExistsError:
                pass
        if wal:
            enable_wal_mode(path, timeout_seconds=timeout_seconds)
        return cls(path, expected_limit, timeout_seconds=timeout_seconds)

    @staticmethod
    def initialize(path: Path, limit_usd: Decimal | None) -> None:
        stored = _stored(limit_usd)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation refuses to erase an existing campaign's usage.
        with path.open("xb"):
            pass
        db = sqlite3.connect(path)
        try:
            with db:
                db.execute(
                    "CREATE TABLE budget (id INTEGER PRIMARY KEY, limit_usd TEXT, reserved TEXT)"
                )
                db.execute("INSERT INTO budget VALUES (1, ?, '0')", (stored,))
        finally:
            db.close()

    @staticmethod
    def set_limit(path: Path, limit_usd: Decimal | None) -> None:
        """Change the stored limit explicitly; recorded reservations are kept."""
        stored = _stored(limit_usd)
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=5.0)
        try:
            with db:
                if db.execute("UPDATE budget SET limit_usd=? WHERE id=1", (stored,)).rowcount != 1:
                    raise ValueError("usage_ledger_invalid")
        finally:
            db.close()

    @contextmanager
    def _connect(self):
        # mode=rw prevents a vanished ledger becoming a new empty budget.
        db = sqlite3.connect(
            self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=self.timeout_seconds
        )
        try:
            with db:
                yield db
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                with self._stats_lock:
                    self.lock_wait_failures += 1
            raise
        finally:
            db.close()

    @property
    def reserved_usd(self) -> Decimal:
        with self._connect() as db:
            return Decimal(db.execute("SELECT reserved FROM budget WHERE id=1").fetchone()[0])

    def reserve(self, upper_bound: Decimal) -> str:
        if not upper_bound.is_finite() or upper_bound < 0:
            raise ValueError("invalid usage bound")
        reservation = uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            limit, reserved = db.execute(
                "SELECT limit_usd, reserved FROM budget WHERE id=1"
            ).fetchone()
            reserved = Decimal(reserved)
            if limit != NO_LIMIT and reserved + upper_bound > Decimal(limit):
                raise LimitReached("usage_budget_exhausted")
            # Existing ledgers keep their historical totals. Only new calls get a receipt.
            db.execute(
                "CREATE TABLE IF NOT EXISTS pending_reservations "
                "(id TEXT PRIMARY KEY, upper_bound TEXT NOT NULL)"
            )
            db.execute(
                "INSERT INTO pending_reservations VALUES (?, ?)", (reservation, str(upper_bound))
            )
            db.execute("UPDATE budget SET reserved=? WHERE id=1", (str(reserved + upper_bound),))
        return reservation

    def settle(self, reservation: str, actual: Decimal) -> None:
        """Replace one held bound with a known cost, once, even across ledger handles."""
        if not actual.is_finite() or actual < 0:
            raise ValueError("invalid usage cost")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "DELETE FROM pending_reservations WHERE id=? RETURNING upper_bound", (reservation,)
            ).fetchone()
            if row is not None:
                (reserved,) = db.execute("SELECT reserved FROM budget WHERE id=1").fetchone()
                db.execute(
                    "UPDATE budget SET reserved=? WHERE id=1",
                    (str(Decimal(reserved) - Decimal(row[0]) + actual),),
                )
