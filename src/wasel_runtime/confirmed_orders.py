"""Durable synthetic confirmed-order jobs; company creation retains its existing claim.

Explicit initialization, one lock per job, no incomplete-message persistence.
Provider adapters own their existing bounded retries; job recovery never resends a
claimed company creation or an uncertain notification. Real adapters are not supplied.
"""

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.messaging import TextMessage
from wasel_core.domain.order_review import ReviewKey
from wasel_core.intake.replies import submission_reply


@contextmanager
def exclusive(path):
    """OS releases the lock on process death, including during geographic I/O."""
    with open(path, "a+b") as file:
        if file.tell() == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            file.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_UN)


class ConfirmedOrders:
    def __init__(self, path, reviewer, checker, submitter, *, geography_context=None):
        self.path = Path(path)
        self.reviewer, self.checker, self.submitter = reviewer, checker, submitter
        self.geography_context = geography_context
        if not self.path.is_file():
            raise ValueError("Initialize confirmed-order jobs explicitly")

    @staticmethod
    def initialize(path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, merchant TEXT NOT NULL, "
                "language TEXT NOT NULL, confirmation TEXT NOT NULL, "
                "phase TEXT NOT NULL, error TEXT)"
            )

    def enqueue(self, key, language="en"):
        review = self.reviewer.store.load(key)
        if not review.confirmation_usable:
            raise ValueError("Current confirmation required")
        identity = hashlib.sha256(review.confirmation.model_dump_json().encode()).hexdigest()
        with sqlite3.connect(self.path) as con:
            con.execute(
                "INSERT OR IGNORE INTO jobs VALUES (?,?,?,?,?,NULL)",
                (str(key.draft_id), key.merchant_id, language, identity, "queued"),
            )
            row = con.execute(
                "SELECT merchant,confirmation FROM jobs WHERE id=?", (str(key.draft_id),)
            ).fetchone()
            if row != (key.merchant_id, identity):
                raise ValueError("Confirmed job identity changed")

    def jobs(self):
        with sqlite3.connect(self.path) as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute("SELECT * FROM jobs ORDER BY rowid")]

    def _phase(self, job, phase, error=None):
        with sqlite3.connect(self.path) as con:
            con.execute(
                "UPDATE jobs SET phase=?,error=? WHERE id=? AND merchant=?",
                (phase, error, job["id"], job["merchant"]),
            )

    async def run_pending(self):
        for job in self.jobs():
            if job["phase"] in ("done", "blocked", "notification_claimed"):
                continue
            with exclusive(str(self.path) + "." + job["id"] + ".lock") as owned:
                if not owned:
                    continue
                # Re-read after acquiring the cross-process lock.
                current = next(j for j in self.jobs() if j["id"] == job["id"])
                try:
                    await self._run(current)
                except Exception as error:
                    # Stop for investigation; adapter retries are already bounded.
                    self._phase(current, "blocked", type(error).__name__)

    async def _run(self, job):
        key = ReviewKey(draft_id=job["id"], merchant_id=job["merchant"])
        review = self.reviewer.store.load(key)
        if (
            not review.confirmation_usable
            or hashlib.sha256(review.confirmation.model_dump_json().encode()).hexdigest()
            != job["confirmation"]
        ):
            raise ValueError("Confirmed snapshot changed; separate amendment required")
        if job["phase"] == "queued":
            request = review.request
            if self.geography_context:
                request = request.model_copy(
                    update={"company_geography": self.geography_context(request.order)}
                )
            checker = self.checker
            if hasattr(checker.geography, "resolve_with_context"):
                geo, snapshot = await checker.geography.resolve_with_context(
                    request.geographic_request()
                )
                request = request.model_copy(update={"company_geography": snapshot})
                from wasel_core.checking import OrderChecker

                class EvaluatedGeography:
                    async def resolve_geography(self, _request):
                        return geo

                checker = OrderChecker(EvaluatedGeography(), checker.company_validation)
            checks = await checker.check_order(request)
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
                    request
                )
            if checks.blocks_submission:
                raise ValueError("Background company validation blocked; correction required")
            # No business values change; retain exact merchant approval and summary.
            self.reviewer.attach_background_checks(
                review.key, checks, expected_revision=review.revision
            )
            self._phase(job, "ready")
            job["phase"] = "ready"
        if job["phase"] == "ready":
            outcome = await self.submitter.submit(key)
            if outcome.persistence != "confirmed":
                raise ValueError("Submission persistence unconfirmed; reconciliation required")
            self._phase(job, "submitted")
            job["phase"] = "submitted"
        if job["phase"] == "submitted":
            outcome = await self.submitter.submit(key)  # Existing durable claim; zero resend.
            from uuid import uuid4

            message = TextMessage(
                message_reference=uuid4(),
                recipient=review.recipient,
                conversation_id=review.conversation_id,
                text=submission_reply(outcome, language=job["language"]),
            )
            # Claim before I/O. Crash/unknown delivery never automatically resends.
            self._phase(job, "notification_claimed")
            result = await self.reviewer.messaging.send_text(message)
            if not result.matches_request(message) or result.status != "accepted":
                raise ValueError("Notification delivery unconfirmed")
            self._phase(job, "done")
