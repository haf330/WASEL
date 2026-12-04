"""Explicit SQLite lifecycle and transactions. No hidden write retry or live-data mode."""

import sqlite3
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from wasel_core.memory.errors import (
    InvalidMemory,
    MemoryConflict,
    MemoryUnavailable,
    UnknownCommit,
)

APPLICATION_ID = 0x57415345
SCHEMA_VERSION = 34
MIGRATIONS = {
    1: (
        "CREATE TABLE cases (draft_id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL, "
        "revision INTEGER NOT NULL CHECK(revision > 0), payload TEXT NOT NULL)",
    ),
    2: (
        "CREATE TABLE conversations (id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL, "
        "actor TEXT NOT NULL, channel TEXT NOT NULL, closed_at TEXT, payload TEXT NOT NULL)",
        "CREATE UNIQUE INDEX active_operation ON conversations(actor,channel) "
        "WHERE closed_at IS NULL",
        "CREATE TABLE messages (sequence INTEGER PRIMARY KEY, identity TEXT NOT NULL UNIQUE, "
        "conversation_id TEXT NOT NULL REFERENCES conversations(id), "
        "merchant_id TEXT NOT NULL, payload TEXT NOT NULL)",
        "CREATE TABLE seen_messages (identity TEXT PRIMARY KEY, recorded_at TEXT NOT NULL)",
        "CREATE TABLE audit (sequence INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, "
        "merchant_id TEXT NOT NULL, payload TEXT NOT NULL)",
        "CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
        "CREATE TABLE journals (reference TEXT PRIMARY KEY, merchant_id TEXT NOT NULL, "
        "payload TEXT NOT NULL)",
        "CREATE TRIGGER journal_no_update BEFORE UPDATE ON journals "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
        "CREATE TABLE attempts (sequence INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, "
        "attempt_id TEXT NOT NULL, reference TEXT NOT NULL REFERENCES journals(reference), "
        "kind TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(attempt_id,kind))",
        "CREATE TRIGGER attempt_no_update BEFORE UPDATE ON attempts "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    3: (
        "CREATE TABLE order_reviews (draft_id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL, "
        "revision INTEGER NOT NULL CHECK(revision > 0), payload TEXT NOT NULL)",
    ),
    4: (
        "CREATE TABLE submission_executions (draft_id TEXT PRIMARY KEY, "
        "merchant_id TEXT NOT NULL, reference TEXT NOT NULL UNIQUE REFERENCES journals(reference), "
        "payload TEXT NOT NULL)",
    ),
    5: (
        "CREATE TABLE reconciliations (draft_id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL, "
        "reference TEXT NOT NULL UNIQUE REFERENCES journals(reference), payload TEXT NOT NULL)",
    ),
    6: (
        "CREATE TABLE pickup_requests (reference TEXT PRIMARY KEY, merchant_id TEXT NOT NULL, "
        "state TEXT NOT NULL, payload TEXT NOT NULL)",
    ),
    7: (
        "CREATE TABLE coordination_cases (case_id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL, "
        "company_order_number TEXT NOT NULL, trigger_reference TEXT NOT NULL, "
        "closed_at TEXT, payload TEXT NOT NULL, UNIQUE(merchant_id,trigger_reference))",
        "CREATE TABLE coordination_threads (thread_id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
        "recipient_reference TEXT NOT NULL, payload TEXT NOT NULL, "
        "UNIQUE(channel,recipient_reference))",
        "CREATE TABLE coordination_participants ("
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), "
        "thread_id TEXT NOT NULL REFERENCES coordination_threads(thread_id), "
        "payload TEXT NOT NULL, PRIMARY KEY(case_id,thread_id))",
        "CREATE TABLE coordination_messages (sequence INTEGER PRIMARY KEY, "
        "message_id TEXT NOT NULL UNIQUE, "
        "thread_id TEXT NOT NULL REFERENCES coordination_threads(thread_id), "
        "direction TEXT NOT NULL, dedupe_key TEXT NOT NULL, state TEXT, payload TEXT NOT NULL, "
        "UNIQUE(thread_id,direction,dedupe_key))",
        "CREATE TABLE coordination_message_cases ("
        "message_id TEXT NOT NULL REFERENCES coordination_messages(message_id), "
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), "
        "excerpt TEXT, PRIMARY KEY(message_id,case_id))",
        "CREATE TABLE coordination_claims (sequence INTEGER PRIMARY KEY, "
        "claim_id TEXT NOT NULL UNIQUE, "
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), payload TEXT NOT NULL)",
        "CREATE TRIGGER coordination_claim_no_update BEFORE UPDATE ON coordination_claims "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
        "CREATE TABLE coordination_deadlines (deadline_id TEXT PRIMARY KEY, "
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), "
        "kind TEXT NOT NULL, thread_id TEXT, due_at TEXT NOT NULL, state TEXT NOT NULL, "
        "payload TEXT NOT NULL)",
        "CREATE UNIQUE INDEX one_pending_deadline ON coordination_deadlines"
        "(case_id,kind,COALESCE(thread_id,'')) WHERE state='pending'",
        "CREATE INDEX pending_deadlines_due ON coordination_deadlines(due_at) "
        "WHERE state='pending'",
    ),
    8: (
        "CREATE TABLE coordination_proposals (proposal_id TEXT PRIMARY KEY, "
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), "
        "state TEXT NOT NULL, payload TEXT NOT NULL)",
        "CREATE UNIQUE INDEX one_pending_proposal ON coordination_proposals(case_id) "
        "WHERE state='pending'",
        "CREATE TABLE coordination_trace (sequence INTEGER PRIMARY KEY, "
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), "
        "payload TEXT NOT NULL)",
        "CREATE TRIGGER coordination_trace_no_update BEFORE UPDATE ON coordination_trace "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    9: (
        "CREATE TABLE coordination_commitments ("
        "proposal_id TEXT NOT NULL REFERENCES coordination_proposals(proposal_id), "
        "thread_id TEXT NOT NULL REFERENCES coordination_threads(thread_id), "
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), "
        "state TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(proposal_id,thread_id))",
    ),
    10: (
        "CREATE TABLE coordination_reply_holds ("
        "message_id TEXT PRIMARY KEY REFERENCES coordination_messages(message_id), "
        "thread_id TEXT NOT NULL REFERENCES coordination_threads(thread_id), "
        "case_ids TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('pending','resolved')), "
        "clarification_message_id TEXT REFERENCES coordination_messages(message_id), "
        "resolved_at TEXT)",
        "CREATE INDEX pending_reply_holds ON coordination_reply_holds(thread_id) "
        "WHERE state='pending'",
    ),
    11: (
        "CREATE TABLE coordination_evidence (sequence INTEGER PRIMARY KEY, "
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), payload TEXT NOT NULL)",
        "CREATE TRIGGER coordination_evidence_no_update BEFORE UPDATE ON coordination_evidence "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
        "CREATE TABLE coordination_causes ("
        "case_id TEXT NOT NULL REFERENCES coordination_cases(case_id), "
        "number INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(case_id,number))",
    ),
    12: (
        "CREATE UNIQUE INDEX one_open_coordination_case ON coordination_cases"
        "(merchant_id,company_order_number) WHERE closed_at IS NULL",
        "CREATE TABLE coordination_triggers (merchant_id TEXT NOT NULL, "
        "trigger_reference TEXT NOT NULL,case_id TEXT NOT NULL "
        "REFERENCES coordination_cases(case_id),payload TEXT, "
        "PRIMARY KEY(merchant_id,trigger_reference))",
        # Legacy mappings prevent reprocessing an opening trigger after upgrade.
        "INSERT INTO coordination_triggers (merchant_id,trigger_reference,case_id) "
        "SELECT merchant_id,trigger_reference,case_id FROM coordination_cases",
        "CREATE TRIGGER coordination_trigger_no_update BEFORE UPDATE ON coordination_triggers "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    # CR-1: one current topic per person, and which topic each of our messages belongs to.
    13: (
        "CREATE TABLE topics (topic_id TEXT PRIMARY KEY, person TEXT NOT NULL, "
        "kind TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('active','saved','closed')), "
        "started_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
        "CREATE UNIQUE INDEX one_active_topic ON topics(person) WHERE state='active'",
        "CREATE TABLE topic_people (person TEXT PRIMARY KEY, language TEXT, pending_menu TEXT)",
        "CREATE TABLE topic_messages (provider_reference TEXT PRIMARY KEY, "
        "topic_id TEXT NOT NULL REFERENCES topics(topic_id), recorded_at TEXT NOT NULL)",
        "CREATE TABLE topic_inbound (dedupe_key TEXT PRIMARY KEY, person TEXT NOT NULL, "
        "recorded_at TEXT NOT NULL)",
    ),
    # CR-2: coordination messages held for a merchant busy in an order or pickup.
    14: (
        "ALTER TABLE topic_people ADD COLUMN notice TEXT",
        "CREATE TABLE topic_held (held_reference TEXT PRIMARY KEY, person TEXT NOT NULL, "
        "request TEXT NOT NULL, held_at TEXT NOT NULL, released_reference TEXT, "
        "released_at TEXT)",
    ),
    # CR-3: a saved task's own data, removed when the draft expires (CR7).
    15: (
        "CREATE TABLE topic_drafts (topic_id TEXT PRIMARY KEY REFERENCES topics(topic_id), "
        "payload TEXT, saved_at TEXT NOT NULL, last_change_at TEXT NOT NULL, "
        "reminded_at TEXT, deleted_at TEXT)",
    ),
    # CR-4b: active order state between turns, separate from saved-draft labels/timings.
    16: (
        "CREATE TABLE topic_order_state (topic_id TEXT PRIMARY KEY REFERENCES topics(topic_id), "
        "payload TEXT NOT NULL)",
    ),
    17: (
        "CREATE TABLE order_history (sequence INTEGER PRIMARY KEY, reference TEXT NOT NULL UNIQUE, "
        "merchant_id TEXT NOT NULL, draft_id TEXT NOT NULL, payload TEXT NOT NULL)",
        "CREATE INDEX order_history_key ON order_history(merchant_id,draft_id)",
        "CREATE TRIGGER order_history_no_update BEFORE UPDATE ON order_history "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    # OL1: a confirmed order whose company result the merchant has not been told yet.
    18: (
        "CREATE TABLE topic_results (reference TEXT PRIMARY KEY, "
        "topic_id TEXT NOT NULL REFERENCES topics(topic_id), state TEXT NOT NULL "
        "CHECK(state IN ('pending','created','not_created','unknown')))",
        "CREATE INDEX topic_results_topic ON topic_results(topic_id)",
    ),
    # MB1: a person's messages held for a short wait and handled together.
    19: (
        "CREATE TABLE topic_pending (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "person TEXT NOT NULL, dedupe_key TEXT NOT NULL UNIQUE, text TEXT NOT NULL, "
        "reply_to TEXT, received_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0)",
        "CREATE INDEX topic_pending_person ON topic_pending(person, sequence)",
        "ALTER TABLE topic_people ADD COLUMN skipped_reply INTEGER NOT NULL DEFAULT 0",
    ),
    # SV1: confirmed-order jobs live in the application database (one database, P2).
    20: (
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, merchant TEXT NOT NULL, "
        "language TEXT NOT NULL, confirmation TEXT NOT NULL, "
        "phase TEXT NOT NULL, error TEXT, changed_at TEXT)",
    ),
    # SV2: every message the local channel accepted, so a client can read what was said.
    21: (
        "CREATE TABLE channel_sent (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "provider_reference TEXT NOT NULL UNIQUE, recipient TEXT NOT NULL, "
        "request TEXT NOT NULL, sent_at TEXT NOT NULL)",
    ),
    # SN2: staff may write from the agent's number; the agent steps back for that person.
    22: (
        "ALTER TABLE topic_people ADD COLUMN staff_until TEXT",
        "CREATE TABLE staff_messages (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "person TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE, text TEXT NOT NULL, "
        "sent_at TEXT NOT NULL)",
        "CREATE TABLE staff_inbound (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "person TEXT NOT NULL, dedupe_key TEXT NOT NULL UNIQUE, text TEXT NOT NULL, "
        "reply_to TEXT, choice TEXT, received_at TEXT NOT NULL)",
    ),
    # SV5 (P7): why a job stopped, the claimed message it was sending, and every action
    # a person took in the operations view.
    23: (
        "ALTER TABLE jobs ADD COLUMN reason TEXT",
        "ALTER TABLE jobs ADD COLUMN claim TEXT",
        "ALTER TABLE jobs ADD COLUMN resends INTEGER NOT NULL DEFAULT 0",
        "CREATE TABLE operations_actions (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "action_id TEXT NOT NULL UNIQUE, actor TEXT NOT NULL, action TEXT NOT NULL, "
        "target TEXT NOT NULL, detail TEXT, result TEXT NOT NULL, at TEXT NOT NULL)",
        "CREATE TRIGGER operations_actions_no_update BEFORE UPDATE ON operations_actions "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    # K3: failed turns retry on a timer; every failure is kept; after the last retry the
    # conversation waits for the team.
    24: (
        "ALTER TABLE topic_pending ADD COLUMN tried_at TEXT",
        "ALTER TABLE topic_people ADD COLUMN team_since TEXT",
        "CREATE TABLE turn_failures (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "person TEXT NOT NULL, attempt INTEGER NOT NULL, reason TEXT NOT NULL, "
        "messages TEXT NOT NULL, at TEXT NOT NULL)",
        "CREATE TRIGGER turn_failures_no_update BEFORE UPDATE ON turn_failures "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    # SV50 (CC2, CC3): where each merchant's company updates were last read up to, the
    # update identities already handled, and every recorded gap in what was read.
    25: (
        "CREATE TABLE company_feed_positions (merchant_id TEXT PRIMARY KEY, cursor TEXT, "
        "updated_at TEXT NOT NULL)",
        "CREATE TABLE company_feed_events (event_id TEXT NOT NULL, merchant_id TEXT NOT NULL, "
        "kind TEXT NOT NULL, company_order_number TEXT NOT NULL, outcome TEXT NOT NULL, "
        "at TEXT NOT NULL, PRIMARY KEY (merchant_id, event_id))",
        "CREATE TABLE company_feed_gaps (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "merchant_id TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL)",
        "CREATE TRIGGER company_feed_gaps_no_update BEFORE UPDATE ON company_feed_gaps "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    # SV53 (CC5): whether the company connection is failing, since when, and whether the
    # operations contacts were told; one row, kept across restarts.
    26: (
        "CREATE TABLE company_connection_state (id INTEGER PRIMARY KEY CHECK (id = 1), "
        "last_checked_at TEXT, last_ok_at TEXT, failing_since TEXT, last_reason TEXT, "
        "alerted_at TEXT, alert_error TEXT)",
    ),
    # FZ1–FZ6: the Frinzo connection. Every incoming event is saved before it is answered
    # and handled from here (so a restart finishes it); every send and its last known result;
    # people owed an apology for a late reply.
    27: (
        "CREATE TABLE frinzo_events (event_id TEXT PRIMARY KEY, type TEXT NOT NULL, "
        "person TEXT, occurred_at TEXT, received_at TEXT NOT NULL, payload TEXT NOT NULL, "
        "outcome TEXT, handled_at TEXT)",
        "CREATE TABLE frinzo_sends (client_reference TEXT PRIMARY KEY, recipient TEXT NOT NULL, "
        "provider_message_id TEXT, status TEXT NOT NULL, reason TEXT, updated_at TEXT NOT NULL)",
        "CREATE TABLE frinzo_apologies (person TEXT PRIMARY KEY, since TEXT NOT NULL)",
    ),
    # Tracing 2d: a confirmed-order job keeps the step that queued it, so its run links back.
    28: ("ALTER TABLE jobs ADD COLUMN trace_link TEXT",),
    # A coordination message that may not have arrived, which staff marked as sent from the
    # operations page; nothing was sent. One mark per message, never changed.
    29: (
        "CREATE TABLE coordination_marked_sent (message_id TEXT PRIMARY KEY "
        "REFERENCES coordination_messages(message_id), actor TEXT NOT NULL, at TEXT NOT NULL)",
        "CREATE TRIGGER coordination_marked_sent_no_update BEFORE UPDATE ON "
        "coordination_marked_sent BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    # Scorecard test runs on invented stories (owner, 2026-11-21). Never real cases. A saved run
    # is not edited afterwards.
    30: (
        "CREATE TABLE evaluation_runs (run_id TEXT PRIMARY KEY, finished_at TEXT NOT NULL, "
        "story_set TEXT NOT NULL, tries INTEGER NOT NULL CHECK(tries > 0), "
        "stories INTEGER NOT NULL CHECK(stories >= 0), "
        "passed_every_try INTEGER NOT NULL CHECK(passed_every_try >= 0), "
        "graded INTEGER NOT NULL CHECK(graded IN (0,1)), total_usd TEXT NOT NULL, "
        "payload TEXT NOT NULL)",
        "CREATE INDEX evaluation_runs_finished ON evaluation_runs(finished_at)",
        "CREATE TABLE evaluation_tries (run_id TEXT NOT NULL REFERENCES evaluation_runs(run_id), "
        "story TEXT NOT NULL, try_number INTEGER NOT NULL CHECK(try_number > 0), "
        "passed INTEGER NOT NULL CHECK(passed IN (0,1)), payload TEXT NOT NULL, "
        "PRIMARY KEY(run_id, story, try_number))",
        "CREATE TABLE evaluation_messages (run_id TEXT NOT NULL, story TEXT NOT NULL, "
        "try_number INTEGER NOT NULL, message_number INTEGER NOT NULL "
        "CHECK(message_number > 0), all_passed INTEGER CHECK(all_passed IN (0,1)), "
        "payload TEXT NOT NULL, PRIMARY KEY(run_id, story, try_number, message_number), "
        "FOREIGN KEY(run_id, story, try_number) "
        "REFERENCES evaluation_tries(run_id, story, try_number))",
        *(
            f"CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'append_only'); END"
            for table in ("evaluation_runs", "evaluation_tries", "evaluation_messages")
        ),
    ),
    # The weekly weakness report (owner, 2026-11-22), one per week, kept unchanged.
    31: (
        "CREATE TABLE insights_weekly (week TEXT PRIMARY KEY, made_at TEXT NOT NULL, "
        "payload TEXT NOT NULL)",
        "CREATE TRIGGER insights_weekly_no_update BEFORE UPDATE ON insights_weekly "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    # Releases (owner, 2026-11-22, release plan R3): each version let through the gate, kept
    # unchanged with its verdict, who released it and any written reason.
    32: (
        "CREATE TABLE releases (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "release_id TEXT NOT NULL UNIQUE, fingerprint TEXT NOT NULL, released_at TEXT NOT NULL, "
        "released_by TEXT NOT NULL, overridden INTEGER NOT NULL, payload TEXT NOT NULL)",
        "CREATE INDEX releases_fingerprint ON releases(fingerprint)",
        "CREATE TRIGGER releases_no_update BEFORE UPDATE ON releases "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    # Ratings (owner, 2026-11-22, rating plan T5): people's and the grader's marks on agent
    # messages and people's ticks on cases, kept unchanged; each rater's latest one counts.
    33: (
        "CREATE TABLE ratings (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "rating_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL CHECK(kind IN ('message','case')), "
        "subject TEXT NOT NULL, source TEXT NOT NULL, rater TEXT NOT NULL, at TEXT NOT NULL, "
        "payload TEXT NOT NULL)",
        "CREATE INDEX ratings_subject ON ratings(kind, subject)",
        "CREATE TRIGGER ratings_no_update BEFORE UPDATE ON ratings "
        "BEGIN SELECT RAISE(ABORT, 'append_only'); END",
    ),
    34: (
        "CREATE TABLE change_requests (id TEXT PRIMARY KEY NOT NULL, order_number TEXT NOT NULL, "
        "status TEXT, merchant_words TEXT NOT NULL, merchant_id TEXT NOT NULL, "
        "requested_at TEXT NOT NULL, closed_by TEXT, closed_at TEXT, "
        "CHECK ((closed_at IS NULL) = (closed_by IS NULL)))",
        "CREATE INDEX open_change_requests ON change_requests(requested_at, id) "
        "WHERE closed_at IS NULL",
    ),
}


def enable_wal_mode(path: Path, *, timeout_seconds: float = 5.0) -> None:
    """Enable SQLite WAL mode once if not already set; keeps reads concurrent with short writes."""
    con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=timeout_seconds)
    try:
        row = con.execute("PRAGMA journal_mode").fetchone()
        if row is None or str(row[0]).lower() != "wal":
            con.execute("PRAGMA journal_mode=WAL")
    finally:
        con.close()


# A read-only view of part of the data (owner, 2026-12-04: a grader's dashboards show only the
# recorded history and the cases they played; staff see only real data). While set, every read
# transaction first runs these statements, which create temporary views named like the tables
# they filter: SQLite resolves an unqualified name to the temporary one first, so every query
# reads only the rows in view. Write transactions never use them. Set per request by
# `wasel_runtime.viewer_scope`; background work never sets it.
READ_VIEWS: ContextVar[tuple[tuple[str, tuple], ...] | None] = ContextVar(
    "wasel_read_views", default=None
)


class SQLiteDatabase:
    def __init__(
        self, path: Path, *, dataset: str, timeout_seconds: float = 5.0, wal: bool = False
    ) -> None:
        if dataset != "synthetic":
            raise ValueError("real-data storage is disabled; T001 and retention remain open")
        if timeout_seconds <= 0:
            raise ValueError("database timeout must be positive")
        self.path = path.resolve()
        self.timeout_seconds = timeout_seconds
        self.lock_wait_failures = 0
        self._stats_lock = threading.Lock()
        with self.transaction():
            pass
        if wal:
            enable_wal_mode(self.path, timeout_seconds=self.timeout_seconds)

    @classmethod
    def initialize(cls, path: Path, *, dataset: str, version: int = SCHEMA_VERSION) -> None:
        if dataset != "synthetic" or version not in MIGRATIONS:
            raise ValueError("only supported synthetic database versions can be initialized")
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive file creation cannot overwrite an existing database, even an empty file.
        with path.open("xb"):
            pass
        con = sqlite3.connect(path)
        try:
            con.execute("BEGIN IMMEDIATE")
            for number in range(1, version + 1):
                for statement in MIGRATIONS[number]:
                    con.execute(statement)
            con.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            con.execute(f"PRAGMA user_version = {version}")
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    @classmethod
    def upgrade(cls, path: Path, *, dataset: str) -> None:
        if dataset != "synthetic":
            raise ValueError("real-data storage is disabled")
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True)
        try:
            con.execute("BEGIN IMMEDIATE")
            if con.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                raise InvalidMemory("not a WASEL application database")
            current = con.execute("PRAGMA user_version").fetchone()[0]
            if current not in MIGRATIONS:
                raise InvalidMemory("unsupported database version")
            for number in range(current + 1, SCHEMA_VERSION + 1):
                if (
                    number == 12
                    and con.execute(
                        "SELECT 1 FROM coordination_cases WHERE closed_at IS NULL "
                        "GROUP BY merchant_id,company_order_number HAVING COUNT(*)>1 LIMIT 1"
                    ).fetchone()
                ):
                    raise InvalidMemory(
                        "duplicate open coordination cases; resolve them before upgrading"
                    )
                for statement in MIGRATIONS[number]:
                    con.execute(statement)
            con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            con.commit()
        finally:
            con.close()

    @contextmanager
    def transaction(self, *, write: bool = False):
        con = None
        committing = False
        try:
            con = sqlite3.connect(
                f"{self.path.as_uri()}?mode=rw", uri=True, timeout=self.timeout_seconds
            )
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys=ON")
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if con.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                raise InvalidMemory("not a WASEL application database")
            if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise InvalidMemory("database schema needs an explicit upgrade")
            views = READ_VIEWS.get()
            if views and not write:
                for statement, values in views:
                    con.execute(statement, values)
            yield con
            if write:
                committing = True
                con.commit()
        except sqlite3.Error as error:
            if committing:
                raise UnknownCommit(
                    "database commitment is uncertain; do not blindly retry"
                ) from error
            if isinstance(error, sqlite3.IntegrityError):
                raise MemoryConflict(
                    "database constraint conflict; no changes committed"
                ) from error
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if write and code == sqlite3.SQLITE_IOERR:
                raise UnknownCommit(
                    "storage I/O outcome is uncertain; do not blindly retry"
                ) from error
            if code in (
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
                sqlite3.SQLITE_CANTOPEN,
                sqlite3.SQLITE_READONLY,
                sqlite3.SQLITE_FULL,
            ):
                if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    with self._stats_lock:
                        self.lock_wait_failures += 1
                raise MemoryUnavailable("database unavailable; no changes committed") from error
            raise InvalidMemory("database is unusable; no changes committed") from error
        finally:
            if con is not None:
                con.close()  # Uncommitted work is rolled back, including exceptions from callers.
