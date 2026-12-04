"""Process-local credentials for isolated synthetic Playground sessions."""

import re
import secrets
import threading
import time
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime

PREFIX = "playground-session:"
KEY_FORMAT = re.compile(r"sk-or-v1-[A-Za-z0-9_-]{16,120}")
_current: ContextVar[tuple["GraderKeys", str, str | None] | None] = ContextVar(
    "wasel_grader_model_scope", default=None
)


def event_scope(dedupe_key: str) -> str:
    return dedupe_key.split(":", 2)[1] if dedupe_key.startswith(PREFIX) else ""


def model_key(default: str | None) -> str | None:
    scope = _current.get()
    return default if scope is None else scope[0].key(scope[1], default)


@dataclass
class GraderLease:
    shop: str
    expires_at: float
    key: str | None = field(default=None, repr=False)


class GraderKeys:
    def __init__(self, seconds: int, database, draft_for_order):
        self.seconds = seconds
        self.database = database
        self.draft_for_order = draft_for_order
        self._lock = threading.RLock()
        self._leases: dict[str, GraderLease] = {}
        self.clock_scope = lambda _shop: nullcontext()

    def sweep(self) -> None:
        with self._lock:
            now = time.time()
            for lease in list(self._leases):
                if self._leases[lease].expires_at <= now:
                    self._leases.pop(lease)

    def lease(self, identifier: str | None) -> GraderLease | None:
        self.sweep()
        with self._lock:
            return self._leases.get(identifier)

    def allocate(self, choose, previous: str | None = None):
        with self._lock:
            self.sweep()
            old = self._leases.get(previous)
            if previous and old is None:
                return None
            used = {lease.shop for lease in self._leases.values()}
            assigned = choose(used)
            if assigned is None:
                return None
            identifier = secrets.token_urlsafe(24)
            self._leases[identifier] = GraderLease(
                assigned[0], time.time() + self.seconds, old.key if old else None
            )
            if previous is not None:
                self._leases.pop(previous, None)
            return identifier, assigned

    def end(self, identifier: str | None) -> None:
        with self._lock:
            self._leases.pop(identifier, None)

    def set_key(self, identifier: str, key: str | None) -> bool:
        with self._lock:
            lease = self.lease(identifier)
            if lease is None:
                return False
            lease.key = key
            return True

    def key(self, identifier: str, default: str | None) -> str | None:
        with self._lock:
            lease = self.lease(identifier)
            return (lease.key or default) if lease else None

    def status(self, identifier: str | None) -> bool:
        with self._lock:
            lease = self.lease(identifier)
            return bool(lease and lease.key)

    @contextmanager
    def scope(self, identifier: str):
        lease = self.lease(identifier) if identifier else None
        token = _current.set(
            (self, identifier, lease.shop if lease else None) if identifier else None
        )
        try:
            yield not identifier or lease is not None
        finally:
            _current.reset(token)

    @contextmanager
    def turn(self, dedupe_key: str):
        identifier = event_scope(dedupe_key)
        lease = self.lease(identifier) if identifier else None
        clock = self.clock_scope(lease.shop) if lease is not None else nullcontext()
        with clock, self.scope(identifier) as active:
            yield active

    def scoped(self) -> bool:
        return _current.get() is not None

    def allow_merchant(self, merchant: str) -> bool:
        scope = _current.get()
        return scope is None or scope[2] == merchant

    def allow_case(self, case) -> bool:
        scope = _current.get()
        if scope is None:
            return True
        with self._lock:
            lease = self.lease(scope[1])
        return bool(lease and lease.shop == case.merchant_id and self._case_owner(case) == scope[1])

    def case_scope(self, case):
        return self.scope(self._case_owner(case))

    def _case_owner(self, case) -> str:
        merchant, number = case.merchant_id, case.company_order_number
        owner = self._owner("order", merchant, number)
        if owner:
            return owner
        draft = self.draft_for_order(merchant, number)
        return self._owner("draft", merchant, draft) if draft else ""

    def _owner(self, kind: str, merchant: str, reference: str) -> str:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT detail FROM operations_actions WHERE action_id=?",
                (f"{PREFIX}{kind}:{merchant}:{reference}",),
            ).fetchone()
        return row[0] if row else ""

    def _bind(self, kind: str, merchant: str, reference: str) -> None:
        scope = _current.get()
        if scope is None or scope[2] != merchant:
            return
        # Store only an opaque owner ID so old work can fail closed after a restart.
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT OR IGNORE INTO operations_actions "
                "(action_id, actor, action, target, detail, result, at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"{PREFIX}{kind}:{merchant}:{reference}",
                    "playground",
                    "playground_model_scope",
                    reference,
                    scope[1],
                    "bound",
                    datetime.now(UTC).isoformat(),
                ),
            )

    def bind_order(self, merchant: str, number: str) -> None:
        self._bind("order", merchant, number)

    def bind_draft(self, merchant: str, draft: str) -> None:
        self._bind("draft", merchant, draft)
