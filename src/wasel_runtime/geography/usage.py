"""Durable atomic reservations shared across screening/development/final commands."""

import sqlite3
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from wasel_core.geography.execution import LimitReached


class UsageLedger:
    def __init__(self, path: Path, expected_limit: Decimal) -> None:
        self.path = path
        self.limit_usd = expected_limit
        if not path.is_file():
            raise ValueError("usage_ledger_missing: run budget-init explicitly")
        with self._connect() as db:
            row = db.execute("SELECT limit_usd FROM budget WHERE id=1").fetchone()
            if row is None or Decimal(row[0]) != expected_limit:
                raise ValueError("usage_ledger_limit_mismatch")

    @staticmethod
    def initialize(path: Path, limit_usd: Decimal) -> None:
        if not limit_usd.is_finite() or not Decimal("0") < limit_usd <= Decimal("10"):
            raise ValueError("usage limit must be greater than zero and at most ten dollars")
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
                db.execute("INSERT INTO budget VALUES (1, ?, '0')", (str(limit_usd),))
        finally:
            db.close()

    @contextmanager
    def _connect(self):
        # mode=rw prevents a vanished ledger becoming a new empty budget.
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=1)
        try:
            with db:
                yield db
        finally:
            db.close()

    @property
    def reserved_usd(self) -> Decimal:
        with self._connect() as db:
            return Decimal(db.execute("SELECT reserved FROM budget WHERE id=1").fetchone()[0])

    def reserve(self, upper_bound: Decimal) -> None:
        if not upper_bound.is_finite() or upper_bound < 0:
            raise ValueError("invalid usage bound")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            limit, reserved = map(
                Decimal, db.execute("SELECT limit_usd, reserved FROM budget WHERE id=1").fetchone()
            )
            if reserved + upper_bound > limit:
                raise LimitReached("usage_budget_exhausted")
            db.execute("UPDATE budget SET reserved=? WHERE id=1", (str(reserved + upper_bound),))
