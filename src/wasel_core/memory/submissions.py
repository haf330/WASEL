"""Atomic synthetic submission ownership, journal, attempts, case and audit."""

from wasel_core.domain.cases import OrderCaseFile, OrderSubmission
from wasel_core.domain.memory import AuditEntry, SubmissionAttempt, SubmissionJournal
from wasel_core.domain.submission import SubmissionExecution, SubmissionRefused
from wasel_core.memory.cases import decode_case, insert_audit
from wasel_core.memory.database import InvalidMemory, MemoryConflict, SQLiteDatabase
from wasel_core.memory.operations import decode
from wasel_core.memory.order_reviews import SQLiteOrderReviews


class SQLiteSubmissions:
    def __init__(self, database: SQLiteDatabase, *, actor_reference="storage:unattributed"):
        self.database, self.actor_reference = database, actor_reference

    def load_review(self, key):
        return SQLiteOrderReviews(self.database).load(key)

    def _load(self, con, key):
        row = con.execute(
            "SELECT * FROM submission_executions WHERE draft_id=? AND merchant_id=?",
            (str(key.draft_id), key.merchant_id),
        ).fetchone()
        if row is None:
            return None
        record = decode(SubmissionExecution, row["payload"])
        if (
            record.key != key
            or str(record.journal.request.submission_reference) != row["reference"]
        ):
            raise InvalidMemory("stored execution identity mismatch")
        journal = con.execute(
            "SELECT payload FROM journals WHERE reference=? AND merchant_id=?",
            (row["reference"], key.merchant_id),
        ).fetchone()
        if journal is None or decode(SubmissionJournal, journal["payload"]) != record.journal:
            raise InvalidMemory("stored execution journal mismatch")
        return record

    def load(self, key):
        with self.database.transaction() as con:
            return self._load(con, key)

    def _audit(self, con, execution, action, outcome, at):
        insert_audit(
            con,
            AuditEntry(
                merchant_id=execution.key.merchant_id,
                actor_reference=self.actor_reference,
                action=action,
                subject_reference=str(execution.journal.request.submission_reference),
                outcome=outcome,
                recorded_at=at,
            ),
        )

    def _attempt(self, con, execution, kind, at, result=None):
        event = SubmissionAttempt(
            attempt_id=execution.attempt_id,
            submission_reference=execution.journal.request.submission_reference,
            kind=kind,
            recorded_at=at,
            result=result,
        )
        con.execute(
            "INSERT INTO attempts(event_id,attempt_id,reference,kind,payload) VALUES (?,?,?,?,?)",
            (
                str(event.event_id),
                str(event.attempt_id),
                str(event.submission_reference),
                kind,
                event.model_dump_json(),
            ),
        )

    def claim(self, execution):
        execution = SubmissionExecution.model_validate_json(execution.model_dump_json())
        if execution.result is not None or execution.interrupted_at is not None:
            raise ValueError("new claim cannot contain an outcome")
        key, journal = execution.key, execution.journal
        reference = str(journal.request.submission_reference)
        with self.database.transaction(write=True) as con:
            existing = self._load(con, key)
            if existing is not None:
                return existing, False
            # Atomic comparison closes the load/translate/claim race with review
            # correction or invalidation. Never hold a DB transaction over I/O.
            current = SQLiteOrderReviews(self.database)._load(con, key)
            if current.fingerprint() != execution.review.fingerprint():
                raise SubmissionRefused("review_changed")
            for row in con.execute(
                "SELECT payload FROM journals WHERE merchant_id=?", (key.merchant_id,)
            ):
                prior = decode(SubmissionJournal, row["payload"])
                if prior.request.order.draft_id == key.draft_id:
                    raise SubmissionRefused("prior_journal_requires_reconciliation")
            row = con.execute(
                "SELECT * FROM cases WHERE draft_id=?", (str(key.draft_id),)
            ).fetchone()
            stored = decode_case(row) if row else None
            if stored is not None and (
                stored.key.merchant_id != key.merchant_id
                or stored.case.order.model_dump(mode="json")
                != journal.request.order.model_dump(mode="json")
                or stored.case.submission_status != "not_attempted"
                or stored.case.company_order_number is not None
            ):
                raise SubmissionRefused("case_already_submitted_or_changed")
            revision = stored.revision + 1 if stored else 1
            execution = SubmissionExecution.model_validate(
                execution.model_dump() | {"case_revision": revision}
            )
            request, at = journal.request, journal.recorded_at
            case = OrderCaseFile(
                order=request.order,
                country_context=request.country_context,
                geo_resolution=request.geo_resolution,
                confirmation=request.confirmation,
                submission=OrderSubmission(
                    status="pending",
                    submission_reference=request.submission_reference,
                    submitted_order=request.order,
                    submitted_geo_resolution=request.geo_resolution,
                    country_context=request.country_context,
                    recorded_at=at,
                ),
                created_at=stored.case.created_at if stored else at,
                updated_at=at,
            )
            con.execute(
                "INSERT INTO journals VALUES (?,?,?)",
                (reference, key.merchant_id, journal.model_dump_json()),
            )
            con.execute(
                "INSERT INTO submission_executions VALUES (?,?,?,?)",
                (str(key.draft_id), key.merchant_id, reference, execution.model_dump_json()),
            )
            if stored:
                con.execute(
                    "UPDATE cases SET revision=?,payload=? WHERE draft_id=?",
                    (revision, case.model_dump_json(), str(key.draft_id)),
                )
            else:
                con.execute(
                    "INSERT INTO cases VALUES (?,?,?,?)",
                    (str(key.draft_id), key.merchant_id, revision, case.model_dump_json()),
                )
            self._attempt(con, execution, "prepared", at)
            # Means permission to start possible dispatch, not proof of network
            # delivery. A process crash here must never cause automatic resend.
            self._attempt(con, execution, "dispatch_started", at)
            self._audit(con, execution, "submission.claimed", "pending", at)
        return execution, True

    def finish(self, execution, result):
        replacement = SubmissionExecution.model_validate(
            execution.model_dump() | {"result": result}
        )
        with self.database.transaction(write=True) as con:
            current = self._load(con, execution.key)
            if (
                current != execution
                or current.result is not None
                or current.interrupted_at is not None
            ):
                raise MemoryConflict("execution changed; do not overwrite its outcome")
            row = con.execute(
                "SELECT * FROM cases WHERE draft_id=? AND merchant_id=?",
                (str(execution.key.draft_id), execution.key.merchant_id),
            ).fetchone()
            if row is None:
                raise InvalidMemory("claimed case is missing")
            stored = decode_case(row)
            if stored.revision != execution.case_revision or (
                stored.case.submission_status != "pending"
                or stored.case.submission.submission_reference
                != execution.journal.request.submission_reference
            ):
                raise MemoryConflict("claimed case changed; reconciliation required")
            case = OrderCaseFile.model_validate(
                stored.case.model_dump()
                | {
                    "submission": result.submission,
                    "company_order_number": result.company_order_number,
                    "updated_at": result.submission.recorded_at,
                }
            )
            con.execute(
                "UPDATE cases SET revision=?,payload=? WHERE draft_id=? AND merchant_id=?",
                (
                    stored.revision + 1,
                    case.model_dump_json(),
                    str(execution.key.draft_id),
                    execution.key.merchant_id,
                ),
            )
            con.execute(
                "UPDATE submission_executions SET payload=? WHERE draft_id=? AND merchant_id=?",
                (
                    replacement.model_dump_json(),
                    str(execution.key.draft_id),
                    execution.key.merchant_id,
                ),
            )
            self._attempt(con, replacement, "result", result.submission.recorded_at, result)
            self._audit(
                con,
                replacement,
                "submission.result",
                result.submission.status,
                result.submission.recorded_at,
            )
        return replacement

    def interrupt(self, execution, at):
        replacement = SubmissionExecution.model_validate(
            execution.model_dump() | {"interrupted_at": at}
        )
        with self.database.transaction(write=True) as con:
            if self._load(con, execution.key) != execution:
                raise MemoryConflict("execution changed; cannot mark interrupted")
            con.execute(
                "UPDATE submission_executions SET payload=? WHERE draft_id=? AND merchant_id=?",
                (
                    replacement.model_dump_json(),
                    str(execution.key.draft_id),
                    execution.key.merchant_id,
                ),
            )
            self._attempt(con, replacement, "interrupted", at)
            self._audit(con, replacement, "submission.interrupted", "lookup_required", at)
