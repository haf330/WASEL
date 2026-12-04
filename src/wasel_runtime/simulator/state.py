"""Independent synthetic-company database. Reset changes its order-number namespace."""

import json
import sqlite3
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from wasel_core.memory.database import enable_wal_mode
from wasel_core.memory.errors import InvalidMemory, MemoryUnavailable

SIMULATOR_ID = 0x5753494D
SCHEMA_VERSION = 5
# Version 2 adds synthetic entry source and pickup status. Not company statuses.
# Version 3 adds synthetic order steps, delivery branch and CRM rejection events.
# Version 4 adds synthetic current and first-submitted order details.
# Version 5 adds synthetic order changes (AM1-AM9, assumed; T003).
UPGRADES = {
    2: (
        "ALTER TABLE orders ADD COLUMN source TEXT NOT NULL DEFAULT 'wasel'",
        "ALTER TABLE orders ADD COLUMN pickup_status TEXT NOT NULL DEFAULT 'awaiting_pickup'",
        "CREATE INDEX merchant_orders ON orders(merchant,pickup_status)",
    ),
    3: (
        "ALTER TABLE orders ADD COLUMN delivery_branch TEXT",
        "CREATE TABLE order_steps (id INTEGER PRIMARY KEY,number TEXT NOT NULL, "
        "sequence INTEGER NOT NULL,payload TEXT NOT NULL,UNIQUE(number,sequence))",
        "CREATE TABLE cancellation_rejections (sequence INTEGER PRIMARY KEY, "
        "reference TEXT UNIQUE NOT NULL,number TEXT NOT NULL,merchant TEXT NOT NULL, "
        "step_sequence INTEGER NOT NULL,payload TEXT NOT NULL,UNIQUE(number,step_sequence))",
    ),
    4: (
        "CREATE TABLE order_details (number TEXT PRIMARY KEY,current TEXT NOT NULL, "
        "submitted TEXT)",
    ),
    5: (
        "CREATE TABLE order_changes (sequence INTEGER PRIMARY KEY,reference TEXT UNIQUE NOT NULL, "
        "number TEXT NOT NULL,fingerprint TEXT NOT NULL,change TEXT NOT NULL, "
        "applied INTEGER NOT NULL,payload TEXT NOT NULL)",
        "CREATE INDEX order_change_numbers ON order_changes(number,applied)",
    ),
}
PICKUP_STATUSES = ("awaiting_pickup", "collected")
SHOP_CLOCK = "playground_clock:"
BEIRUT = ZoneInfo("Asia/Beirut")


class SimulatorState:
    def __init__(self, path: Path, *, timeout_seconds: float = 5.0, wal: bool = False) -> None:
        self.path = path.resolve()
        self.timeout_seconds = timeout_seconds
        self.lock_wait_failures = 0
        self._stats_lock = threading.Lock()
        self._shop: ContextVar[str | None] = ContextVar("simulator_shop", default=None)
        self._upgrade()
        with self.transaction():
            pass
        if wal:
            enable_wal_mode(self.path, timeout_seconds=self.timeout_seconds)

    def _upgrade(self) -> None:
        """Upgrade older synthetic files in place; existing orders await pickup."""
        con = None
        try:
            con = sqlite3.connect(
                f"{self.path.as_uri()}?mode=rw", uri=True, timeout=self.timeout_seconds
            )
            con.execute("BEGIN IMMEDIATE")
            if con.execute("PRAGMA application_id").fetchone()[0] != SIMULATOR_ID:
                return
            current = con.execute("PRAGMA user_version").fetchone()[0]
            if not 1 <= current < SCHEMA_VERSION:
                return
            for number in range(current + 1, SCHEMA_VERSION + 1):
                for statement in UPGRADES[number]:
                    con.execute(statement)
            con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            con.commit()
        except sqlite3.Error as error:
            raise MemoryUnavailable("synthetic state upgrade failed") from error
        finally:
            if con is not None:
                con.close()

    @classmethod
    def initialize(cls, path: Path) -> None:
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb"):
            pass
        con = sqlite3.connect(path)
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
            con.execute("CREATE TABLE permissions (actor TEXT PRIMARY KEY,payload TEXT NOT NULL)")
            con.execute(
                "CREATE TABLE orders (sequence INTEGER PRIMARY KEY,number TEXT UNIQUE NOT NULL, "
                "reference TEXT NOT NULL,merchant TEXT NOT NULL,fingerprint TEXT NOT NULL, "
                "request TEXT NOT NULL,visible_at TEXT NOT NULL)"
            )
            con.execute("CREATE INDEX submission_orders ON orders(reference,merchant)")
            con.execute(
                "CREATE TABLE final_outcomes (reference TEXT PRIMARY KEY, "
                "fingerprint TEXT NOT NULL,payload TEXT NOT NULL)"
            )
            for number in sorted(UPGRADES):
                for statement in UPGRADES[number]:
                    con.execute(statement)
            con.executemany(
                "INSERT INTO meta VALUES (?,?)", [("epoch", uuid4().hex), ("offset", "0")]
            )
            con.execute(f"PRAGMA application_id={SIMULATOR_ID}")
            con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            con.commit()
        finally:
            con.close()

    @contextmanager
    def transaction(self, *, write=False):
        con = None
        try:
            con = sqlite3.connect(
                f"{self.path.as_uri()}?mode=rw", uri=True, timeout=self.timeout_seconds
            )
            con.row_factory = sqlite3.Row
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if con.execute("PRAGMA application_id").fetchone()[0] != SIMULATOR_ID:
                raise InvalidMemory("not a synthetic-company database")
            if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise InvalidMemory("unsupported simulator schema")
            yield con
            if write:
                con.commit()
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                with self._stats_lock:
                    self.lock_wait_failures += 1
            raise MemoryUnavailable("synthetic state operation failed") from error
        finally:
            if con is not None:
                con.close()

    def now(self, con=None):
        if con is None:
            with self.transaction() as connection:
                return self.now(connection)
        return datetime.now(UTC) + timedelta(seconds=self._offset(con, self.current_shop))

    @property
    def current_shop(self) -> str | None:
        return self._shop.get()

    @contextmanager
    def shop_clock(self, merchant: str | None):
        token = self._shop.set(merchant)
        try:
            yield
        finally:
            self._shop.reset(token)

    def start_shop_clock(self, merchant: str, *, returning: bool) -> datetime:
        """Start a lease at 10:00 Beirut. A reused shop always starts after its old lease."""
        with self.transaction(write=True) as con:
            wall = datetime.now(UTC)
            morning = wall.astimezone(BEIRUT).replace(hour=10, minute=0, second=0, microsecond=0)
            if returning:
                previous = (wall + timedelta(seconds=self._offset(con, merchant))).astimezone(
                    BEIRUT
                )
                if morning <= previous:
                    morning = previous.replace(hour=10, minute=0, second=0, microsecond=0)
                    if morning <= previous:
                        morning += timedelta(days=1)
            con.execute(
                "INSERT OR REPLACE INTO meta VALUES (?,?)",
                (SHOP_CLOCK + merchant, str((morning.astimezone(UTC) - wall).total_seconds())),
            )
            return morning.astimezone(UTC)

    def clock_shops(self) -> tuple[str, ...]:
        with self.transaction() as con:
            keys = con.execute("SELECT key FROM meta WHERE key GLOB ?", (SHOP_CLOCK + "*",))
            return tuple(row[0].removeprefix(SHOP_CLOCK) for row in keys)

    def latest_clock(self) -> datetime:
        with self.transaction() as con:
            latest = con.execute(
                "SELECT MAX(CAST(value AS REAL)) FROM meta WHERE key='offset' OR key GLOB ?",
                (SHOP_CLOCK + "*",),
            ).fetchone()[0]
        return datetime.now(UTC) + timedelta(seconds=latest)

    def _offset(self, con, merchant: str | None) -> float:
        if merchant is not None:
            found = con.execute("SELECT value FROM meta WHERE key=?", (SHOP_CLOCK + merchant,))
            row = found.fetchone()
            if row is not None:
                return float(row[0])
        return float(con.execute("SELECT value FROM meta WHERE key='offset'").fetchone()[0])

    def advance(self, seconds: int) -> datetime:
        if type(seconds) is not int or seconds < 0 or seconds > 31536000:
            raise ValueError("advance requires 0–31536000 whole seconds")
        with self.transaction(write=True) as con:
            key = SHOP_CLOCK + self.current_shop if self.current_shop else "offset"
            offset = self._offset(con, self.current_shop) + seconds
            con.execute(
                "INSERT OR REPLACE INTO meta VALUES (?,?)",
                (key, str(offset if self.current_shop else int(offset))),
            )
            return self.now(con)

    def reset(self) -> None:
        with self.transaction(write=True) as con:
            for table in (
                "orders",
                "permissions",
                "final_outcomes",
                "order_steps",
                "cancellation_rejections",
                "order_details",
                "order_changes",
            ):
                con.execute(f"DELETE FROM {table}")
            con.execute("UPDATE meta SET value=? WHERE key='epoch'", (uuid4().hex,))
            con.execute("UPDATE meta SET value='0' WHERE key='offset'")
            con.execute("DELETE FROM meta WHERE key GLOB ?", (SHOP_CLOCK + "*",))

    def add_portal_order(self, merchant_id: str) -> str:
        """Seed an order as if entered outside WASEL; it has no WASEL submission."""
        with self.transaction(write=True) as con:
            epoch = con.execute("SELECT value FROM meta WHERE key='epoch'").fetchone()[0]
            sequence = con.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM orders").fetchone()[0]
            number = f"SIM-{epoch}-{sequence:06d}"
            con.execute(
                "INSERT INTO orders (sequence,number,reference,merchant,fingerprint,request,"
                "visible_at,source) VALUES (?,?,?,?,?,?,?,'portal')",
                (
                    sequence,
                    number,
                    f"portal:{uuid4()}",
                    merchant_id,
                    "portal",
                    "{}",
                    self.now(con).isoformat(),
                ),
            )
            return number

    def draft_for_order(self, merchant: str, number: str) -> str | None:
        """The draft that created a simulated order, when it came from intake."""
        with self.transaction() as con:
            row = con.execute(
                "SELECT json_extract(request, '$.order.draft_id') FROM orders "
                "WHERE merchant=? AND number=?",
                (merchant, number),
            ).fetchone()
        return row[0] if row else None

    def set_pickup_status(self, number: str, status: str) -> None:
        if status not in PICKUP_STATUSES:
            raise ValueError("unknown synthetic pickup status")
        with self.transaction(write=True) as con:
            if not con.execute(
                "UPDATE orders SET pickup_status=? WHERE number=?", (status, number)
            ).rowcount:
                raise ValueError("unknown synthetic order number")

    def permissions(self, actor: str, con=None):
        if con is None:
            with self.transaction() as connection:
                return self.permissions(actor, connection)
        row = con.execute("SELECT payload FROM permissions WHERE actor=?", (actor,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_permissions(self, actor: str, merchant_ids: tuple[str, ...], enabled: bool):
        with self.transaction(write=True) as con:
            con.execute(
                "INSERT INTO permissions VALUES (?,?) ON CONFLICT(actor) DO UPDATE "
                "SET payload=excluded.payload",
                (actor, json.dumps({"merchant_ids": merchant_ids, "enabled": enabled})),
            )
