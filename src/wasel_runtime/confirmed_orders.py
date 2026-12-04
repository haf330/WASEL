"""Durable synthetic confirmed-order jobs; company creation retains its existing claim.

Explicit initialization, one lock per job, no incomplete-message persistence.
Provider adapters own their existing bounded retries; job recovery never resends a
claimed company creation or an uncertain notification. Real adapters are not supplied.

OL1: with `results` (a front door) the outcome goes out under the order's label with the
merchant's next step. With `reconcile` as well, an unknown outcome promises a check, runs the
saved one-claim lookup on a later pass and sends one follow-up. When the lookup should run and
whether it may repeat are not decided; an unverified result stops the job for investigation.

SV5 (P7): a stopped job keeps a reason code (`JobStopped.code`) and, while a result message
is being sent, the claimed message itself (`claim`), so the operations view can offer the one
safe action for that stop without guessing.
"""

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path

from wasel_core import tracing
from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.messaging import TextMessage
from wasel_core.domain.order_review import ReviewKey
from wasel_core.intake.replies import outcome_notice, submission_reply
from wasel_core.memory.database import enable_wal_mode


class JobStopped(ValueError):
    """A job stops for a person to look at. `code` names why; the operations view keys its
    safe action on it."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# The stops where the company result is not known to us, so a person may check by hand.
UNVERIFIED = ("submission_unconfirmed", "lookup_unconfirmed", "outcome_unverified")


@contextmanager
def exclusive(path):
    """OS releases the lock on process death, including during geographic I/O."""
    if os.name == "nt":
        import msvcrt

        file = open(path, "a+b")
        locked = False
        try:
            if file.tell() == 0:
                file.write(b"0")
                file.flush()
            file.seek(0)
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                file.close()
                yield False
                return
            yield True
        finally:
            if locked:
                try:
                    file.seek(0)
                    msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
                file.close()
                try:
                    os.unlink(path)
                except OSError:
                    pass
            elif not file.closed:
                file.close()
        return

    import fcntl

    file = None
    for _ in range(5):
        candidate = open(path, "a+b")
        try:
            if candidate.tell() == 0:
                candidate.write(b"0")
                candidate.flush()
            candidate.seek(0)
            try:
                fcntl.flock(candidate.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                candidate.close()
                yield False
                return
            try:
                same = os.fstat(candidate.fileno()).st_ino == os.stat(path).st_ino
            except FileNotFoundError:
                same = False
            if same:
                file = candidate
                break
            try:
                fcntl.flock(candidate.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            candidate.close()
        except BaseException:
            candidate.close()
            raise
    if file is None:
        yield False
        return
    try:
        yield True
    finally:
        try:
            try:
                if os.fstat(file.fileno()).st_ino == os.stat(path).st_ino:
                    os.unlink(path)
            except OSError:
                pass
            file.seek(0)
            try:
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        finally:
            file.close()


class ConfirmedOrders:
    def __init__(
        self,
        path,
        reviewer,
        checker,
        submitter,
        *,
        geography_context=None,
        results=None,
        reconcile=None,
        lookup_wait_seconds: float = 0,
        clock=None,
        timeout_seconds: float = 5.0,
        wal: bool = False,
    ):
        self.path = Path(path)
        if not self.path.is_file():
            raise ValueError("Initialize confirmed-order jobs explicitly")
        self.reviewer, self.checker, self.submitter = reviewer, checker, submitter
        self.geography_context = geography_context
        # results: awaits_result(reference) and report_result(...), e.g. FrontDoorRuntime.
        # reconcile: async (ReviewKey) -> ReconciliationOutcome, the host's saved lookup.
        self.results, self.reconcile = results, reconcile
        # SV1 (C1): wait this long after an unknown result before the single lookup.
        self.lookup_wait_seconds = lookup_wait_seconds
        self.clock = clock or (lambda: datetime.now(UTC))
        self.clock_scope = lambda _merchant: nullcontext()
        self.timeout_seconds = timeout_seconds
        self.lock_wait_failures = 0
        self._stats_lock = threading.Lock()
        if wal:
            enable_wal_mode(self.path, timeout_seconds=self.timeout_seconds)
        with self._connect() as con:
            columns = {row[1] for row in con.execute("PRAGMA table_info(jobs)")}
        self.timed = "changed_at" in columns  # older job files have no phase time
        self.operable = "claim" in columns  # SV5: reasons and claimed messages are kept

    @contextmanager
    def _connect(self, *, write: bool = False):
        con = sqlite3.connect(self.path, timeout=self.timeout_seconds)
        con.row_factory = sqlite3.Row
        try:
            if write:
                con.execute("BEGIN IMMEDIATE")
            yield con
            if write:
                con.commit()
        except sqlite3.Error as error:
            con.rollback()
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                with self._stats_lock:
                    self.lock_wait_failures += 1
            raise
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    @staticmethod
    def initialize(path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        try:
            with con:
                con.execute(
                    "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, merchant TEXT NOT NULL, "
                    "language TEXT NOT NULL, confirmation TEXT NOT NULL, "
                    "phase TEXT NOT NULL, error TEXT, changed_at TEXT, reason TEXT, claim TEXT, "
                    "resends INTEGER NOT NULL DEFAULT 0, trace_link TEXT)"
                )
        finally:
            con.close()

    def enqueue(self, key, language="en"):
        review = self.reviewer.store.load(key)
        if not review.confirmation_usable:
            raise ValueError("Current confirmation required")
        identity = hashlib.sha256(review.confirmation.model_dump_json().encode()).hexdigest()
        with self._connect(write=True) as con:
            con.execute(
                "INSERT OR IGNORE INTO jobs (id,merchant,language,confirmation,phase,trace_link) "
                "VALUES (?,?,?,?,?,?)",
                (
                    str(key.draft_id),
                    key.merchant_id,
                    language,
                    identity,
                    "queued",
                    tracing.trace_link(),
                ),
            )
            row = con.execute(
                "SELECT merchant,confirmation FROM jobs WHERE id=?", (str(key.draft_id),)
            ).fetchone()
            if tuple(row) != (key.merchant_id, identity):
                raise ValueError("Confirmed job identity changed")

    def _phase_of(self, job_id: str) -> str | None:
        with self._connect() as con:
            row = con.execute("SELECT phase FROM jobs WHERE id=?", (job_id,)).fetchone()
        return row[0] if row else None

    def jobs(self):
        with self._connect() as con:
            return [dict(row) for row in con.execute("SELECT * FROM jobs ORDER BY rowid")]

    def job(self, job_id: str) -> dict | None:
        return next((job for job in self.jobs() if job["id"] == job_id), None)

    def set_phase(self, job, phase, *, reason=None, claim=None, error=None) -> None:
        """SV5: a person's action moves a stopped job (called under `lock`)."""
        self._phase(job, phase, error, reason=reason, claim=claim)

    def use_resend(self, job_id: str) -> bool:
        """SV5: claim the one resend of the claimed message; False if it was used."""
        with self._connect(write=True) as con:
            changed = con.execute(
                "UPDATE jobs SET resends=resends+1 WHERE id=? AND resends=0", (job_id,)
            ).rowcount
        return changed == 1

    def reset_resends(self, job_id: str) -> None:
        with self._connect(write=True) as con:
            con.execute("UPDATE jobs SET resends=0 WHERE id=?", (job_id,))

    def lock(self, job_id: str):
        """The job's cross-process lock; held while the worker or a person acts on it."""
        return exclusive(str(self.path) + "." + job_id + ".lock")

    def _phase(self, job, phase, error=None, *, reason=None, claim=None):
        with self._connect(write=True) as con:
            con.execute(
                "UPDATE jobs SET phase=?,error=? WHERE id=? AND merchant=?",
                (phase, error, job["id"], job["merchant"]),
            )
            if self.operable:
                con.execute(
                    "UPDATE jobs SET reason=? WHERE id=? AND merchant=?",
                    (reason, job["id"], job["merchant"]),
                )
                if claim is not None:
                    con.execute(
                        "UPDATE jobs SET claim=? WHERE id=? AND merchant=?",
                        (json.dumps(claim), job["id"], job["merchant"]),
                    )
            if self.timed:
                con.execute(
                    "UPDATE jobs SET changed_at=? WHERE id=? AND merchant=?",
                    (self.clock().isoformat(), job["id"], job["merchant"]),
                )

    async def run_pending(self):
        for job in self.jobs():
            if job["phase"] in ("done", "blocked", "notification_claimed", "followup_claimed"):
                continue
            with self.clock_scope(job["merchant"]), self.lock(job["id"]) as owned:
                if not owned:
                    continue
                # Re-read after acquiring the cross-process lock.
                current = next(j for j in self.jobs() if j["id"] == job["id"])
                if current["phase"] in (
                    "done",
                    "blocked",
                    "notification_claimed",
                    "followup_claimed",
                ):
                    continue
                try:
                    # Tracing 2d: each pass on a job is a trace linked to the turn that queued it.
                    with tracing.step(
                        "order_job",
                        layer="order_job",
                        link=current.get("trace_link"),
                        job=current["id"],
                        phase=current["phase"],
                    ) as span:
                        await self._run(current)
                        span.set_attribute("wasel.phase_after", self._phase_of(current["id"]))
                except Exception as error:
                    # Stop for investigation; adapter retries are already bounded.
                    if isinstance(error, JobStopped):
                        reason = error.code
                    else:  # a failure during a claimed send leaves its delivery unknown
                        stored = next(j for j in self.jobs() if j["id"] == job["id"])["phase"]
                        claimed = stored in ("notification_claimed", "followup_claimed")
                        reason = "delivery_unconfirmed" if claimed else "unexpected"
                    self._phase(current, "blocked", type(error).__name__, reason=reason)

    async def _run(self, job):
        key = ReviewKey(draft_id=job["id"], merchant_id=job["merchant"])
        review = self.reviewer.store.load(key)
        if (
            not review.confirmation_usable
            or hashlib.sha256(review.confirmation.model_dump_json().encode()).hexdigest()
            != job["confirmation"]
        ):
            raise JobStopped(
                "confirmation_changed", "Confirmed snapshot changed; separate amendment required"
            )
        if job["phase"] == "queued":
            request = review.request
            if self.geography_context:
                request = request.model_copy(
                    update={"company_geography": self.geography_context(request.order)}
                )
            # The checker uses the snapshot a search-based resolver returns.
            with tracing.step("job_check", layer="order_job") as step:
                checks = await self.checker.check_order(request)
                step.set_attribute("wasel.geography", str(checks.geo_resolution.status))
                step.set_attribute("wasel.blocks_submission", bool(checks.blocks_submission))
            geo = checks.geo_resolution
            if geo.status == "failed":
                # Keep partial findings and technical reasons; the external status is unresolved.
                geo = GeoResolution.model_validate(
                    geo.model_dump()
                    | {
                        "status": "unresolved",
                        "reasons": tuple(dict.fromkeys((*geo.reasons, "evaluation_incomplete"))),
                    }
                )
                # Company validation fingerprints include geography: rerun it for this exact result.
                from wasel_core.checking import OrderChecker

                class Fixed:
                    async def resolve_geography(self, _request):
                        return geo

                checks = await OrderChecker(Fixed(), self.checker.company_validation).check_order(
                    checks.request
                )
            if checks.blocks_submission:
                raise JobStopped(
                    "validation_blocked",
                    "Background company validation blocked; correction required",
                )
            # No business values change; retain exact merchant approval and summary.
            self.reviewer.attach_background_checks(
                review.key, checks, expected_revision=review.revision
            )
            self._phase(job, "ready")
            job["phase"] = "ready"
        if job["phase"] == "ready":
            with tracing.step("job_submit", layer="order_job") as step:
                outcome = await self.submitter.submit(key)
                step.set_attribute("wasel.submission", str(outcome.status))
                step.set_attribute("wasel.persistence", str(outcome.persistence))
            if outcome.persistence != "confirmed":
                raise JobStopped(
                    "submission_unconfirmed",
                    "Submission persistence unconfirmed; reconciliation required",
                )
            self._phase(job, "submitted")
            job["phase"] = "submitted"
        if job["phase"] == "submitted":
            outcome = await self.submitter.submit(key)  # Existing durable claim; zero resend.
            with tracing.step(
                "job_result_message", layer="order_job", submission=str(outcome.status)
            ):
                checking = outcome.status == "unknown" and self.reconcile is not None
                checking = checking and await self._notify(
                    job, review, outcome, checking=True, after="checking"
                )
                if not checking:
                    await self._notify(job, review, outcome, after="done")
            self._phase(job, "checking" if checking else "done")
            job["phase"] = "checking" if checking else "done"
            if checking:
                return  # The promised check runs on a later pass.
        if job["phase"] == "checking":
            since = job.get("changed_at")
            if self.lookup_wait_seconds and since:
                waited = (self.clock() - datetime.fromisoformat(since)).total_seconds()
                if waited < self.lookup_wait_seconds:
                    return  # the company may not show a new order at once
            with tracing.step("job_lookup", layer="order_job") as step:
                found = await self.reconcile(key)
                step.set_attribute("wasel.persistence", str(found.persistence))
            if found.persistence != "confirmed":
                raise JobStopped(
                    "lookup_unconfirmed", "Lookup persistence unconfirmed; investigation required"
                )
            known = found.status in ("found", "not_created")
            after = "done" if known else "unverified"
            await self._notify(job, review, found, claim="followup_claimed", after=after)
            if not known:
                raise JobStopped("outcome_unverified", "Order outcome unverified after lookup")
            self._phase(job, "done")

    async def _notify(
        self, job, review, outcome, *, checking=False, claim="notification_claimed", after="done"
    ):
        """One claimed send. False (nothing sent) when a promised check needs a front door
        that is not waiting for this order. `after` is the phase a delivered message leads to
        ("unverified": the job then stops for a manual check)."""
        from uuid import uuid4

        fronted = self.results is not None and await asyncio.to_thread(
            self.results.awaits_result, job["id"]
        )
        if checking and not fronted:
            return False
        reference = uuid4()
        if fronted:
            text, state = outcome_notice(outcome, language=job["language"], checking=checking)
        else:
            text, state = submission_reply(outcome, language=job["language"]), None
        # Claim before I/O. Crash/unknown delivery never automatically resends; the claimed
        # message is kept so a person can resend it once or mark it as told (SV5).
        self._phase(
            job,
            claim,
            claim={
                "text": text,
                "state": state,
                "next": after,
                "from": "pending",
                "fronted": fronted,
            },
        )
        if fronted:
            result = await asyncio.to_thread(
                self.results.report_result,
                job["id"],
                text,
                state=state,
                message_reference=reference,
            )
            matches = result.message_reference == reference
        else:
            message = TextMessage(
                message_reference=reference,
                recipient=review.recipient,
                conversation_id=review.conversation_id,
                text=text,
            )
            result = await self.reviewer.messaging.send_text(message)
            matches = result.matches_request(message)
        if not matches or result.status != "accepted":
            raise JobStopped("delivery_unconfirmed", "Notification delivery unconfirmed")
        return True
