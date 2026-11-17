"""Durable atomic reservations shared by every geographic evaluation.

The ledger always records conservative upper bounds before dispatch. A limit is
optional: without one, spending is recorded but nothing is refused.
"""

import sqlite3
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Self

from wasel_core.geography.execution import LimitReached

NO_LIMIT = "none"


def _stored(limit: Decimal | None) -> str:
    if limit is None:
        return NO_LIMIT
    if not limit.is_finite() or limit <= 0:
        raise ValueError("usage limit must be greater than zero")
    return str(limit)


class UsageLedger:
    def __init__(self, path: Path, expected_limit: Decimal | None) -> None:
        self.path = path
        self.limit_usd = expected_limit
        if not path.is_file():
            raise ValueError("usage_ledger_missing: run budget-init explicitly")
        with self._connect() as db:
            row = db.execute("SELECT limit_usd FROM budget WHERE id=1").fetchone()
            if row is None or row[0] != _stored(expected_limit):
                raise ValueError("usage_ledger_limit_mismatch: run budget-set-limit")

    @classmethod
    def open_or_initialize(cls, path: Path, expected_limit: Decimal | None) -> Self:
        """Create a missing ledger once; still verify any existing ledger's limit."""
        if not path.is_file():
            try:
                cls.initialize(path, expected_limit)
            except FileExistsError:
                pass
        return cls(path, expected_limit)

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
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=1)
        try:
            with db:
                if db.execute("UPDATE budget SET limit_usd=? WHERE id=1", (stored,)).rowcount != 1:
                    raise ValueError("usage_ledger_invalid")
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
            limit, reserved = db.execute(
                "SELECT limit_usd, reserved FROM budget WHERE id=1"
            ).fetchone()
            reserved = Decimal(reserved)
            if limit != NO_LIMIT and reserved + upper_bound > Decimal(limit):
                raise LimitReached("usage_budget_exhausted")
            db.execute("UPDATE budget SET reserved=? WHERE id=1", (str(reserved + upper_bound),))
