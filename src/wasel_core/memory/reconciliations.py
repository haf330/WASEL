"""Durable single-claim lookup evidence and conditional case reconciliation."""

from wasel_core.domain.cases import OrderCaseFile, OrderSubmission
from wasel_core.domain.lookup import CompanyOrderLookupRequest
from wasel_core.domain.memory import AuditEntry, SubmissionAttempt
from wasel_core.domain.reconciliation import ReconciliationExecution, ReconciliationRefused
from wasel_core.memory.cases import decode_case, insert_audit
from wasel_core.memory.database import InvalidMemory, MemoryConflict, SQLiteDatabase
from wasel_core.memory.operations import decode
from wasel_core.memory.submissions import SQLiteSubmissions


def exact(left, right):
    return left.model_dump(mode="json") == right.model_dump(mode="json")


class SQLiteReconciliations:
    def __init__(self, database: SQLiteDatabase, *, actor_reference="storage:unattributed"):
        self.database, self.actor_reference = database, actor_reference

    def _submission(self, con, key):
        source = SQLiteSubmissions(self.database)._load(con, key)
        if source is None:
            raise ReconciliationRefused("submission_not_found")
        if source.result is None or source.result.submission.status != "unknown":
            raise ReconciliationRefused("saved_unknown_required")
        events = [
            decode(SubmissionAttempt, row["payload"])
            for row in con.execute(
                "SELECT payload FROM attempts WHERE reference=? ORDER BY sequence",
                (str(source.journal.request.submission_reference),),
            )
        ]
        if (
            [event.kind for event in events] != ["prepared", "dispatch_started", "result"]
            or any(
                event.attempt_id != source.attempt_id
                or event.submission_reference != source.journal.request.submission_reference
                for event in events
            )
            or any(event.recorded_at != source.journal.recorded_at for event in events[:2])
            or not exact(events[2].result, source.result)
            or events[2].recorded_at != source.result.submission.recorded_at
        ):
            raise InvalidMemory("original attempt evidence is inconsistent")
        return source

    def _load(self, con, key):
        row = con.execute(
            "SELECT * FROM reconciliations WHERE draft_id=? AND merchant_id=?",
            (str(key.draft_id), key.merchant_id),
        ).fetchone()
        if row is None:
            return None
        record = decode(ReconciliationExecution, row["payload"])
        if (
            record.key != key
            or str(record.submission.journal.request.submission_reference) != row["reference"]
        ):
            raise InvalidMemory("stored reconciliation identity mismatch")
        try:
            source = self._submission(con, key)
        except ReconciliationRefused as error:
            raise InvalidMemory("reconciliation source is missing or changed") from error
        if not exact(record.submission, source):
            raise InvalidMemory("reconciliation changed original creation evidence")
        return record

    def load(self, key):
        with self.database.transaction() as con:
            return self._load(con, key)

    def _case(self, con, key):
        row = con.execute(
            "SELECT * FROM cases WHERE draft_id=? AND merchant_id=?",
            (str(key.draft_id), key.merchant_id),
        ).fetchone()
        if row is None:
            raise InvalidMemory("saved submission case is missing")
        return decode_case(row)

    @staticmethod
    def _compatible(case, submission):
        return (
            case.submission is not None
            and exact(case.submission, submission.result.submission)
            and exact(case.order, submission.journal.request.order)
            and case.confirmation == submission.journal.request.confirmation
            and case.company_order_number is None
        )

    def _audit(self, con, record, action, outcome, at):
        insert_audit(
            con,
            AuditEntry(
                merchant_id=record.key.merchant_id,
                actor_reference=self.actor_reference,
                action=action,
                outcome=outcome,
                subject_reference=str(record.submission.journal.request.submission_reference),
                recorded_at=at,
            ),
        )

    def claim(self, key, account, at):
        with self.database.transaction(write=True) as con:
            existing = self._load(con, key)
            if existing is not None:
                return existing, False
            source = self._submission(con, key)
            stored = self._case(con, key)
            if not self._compatible(stored.case, source):
                raise ReconciliationRefused("case_changed")
            if at < stored.case.updated_at:
                raise ReconciliationRefused("operation_precedes_case")
            record = ReconciliationExecution(
                submission=source,
                account_request=account,
                claimed_at=at,
                case_revision=stored.revision,
            )
            con.execute(
                "INSERT INTO reconciliations VALUES (?,?,?,?)",
                (
                    str(key.draft_id),
                    key.merchant_id,
                    str(source.journal.request.submission_reference),
                    record.model_dump_json(),
                ),
            )
            self._audit(con, record, "reconciliation.claimed", "unfinished", at)
        return record, True

    def _compare(self, con, record):
        current = self._load(con, record.key)
        if current is None or not exact(current, record) or current.interrupted_at is not None:
            raise MemoryConflict("reconciliation changed; no replay or overwrite")

    def _write(self, con, record):
        con.execute(
            "UPDATE reconciliations SET payload=? WHERE draft_id=? AND merchant_id=?",
            (record.model_dump_json(), str(record.key.draft_id), record.key.merchant_id),
        )

    def record_account(self, execution, result, at):
        fields = {"account_result": result, "account_recorded_at": at}
        if result.status == "ready":
            fields |= {
                "lookup_request": CompanyOrderLookupRequest(
                    creation_request=execution.submission.journal.request,
                    account_context=result.context,
                ),
                "lookup_prepared_at": at,
            }
        replacement = ReconciliationExecution.model_validate(execution.model_dump() | fields)
        with self.database.transaction(write=True) as con:
            self._compare(con, execution)
            if execution.account_result is not None:
                raise MemoryConflict("account evidence already recorded")
            self._write(con, replacement)
            self._audit(con, replacement, "reconciliation.account", result.status, at)
        return replacement

    def finish(self, execution, result):
        with self.database.transaction(write=True) as con:
            self._compare(con, execution)
            if execution.result is not None or execution.lookup_request is None:
                raise MemoryConflict("lookup is absent or already finished")
            changes = {"result": result}
            case = None
            if result.status == "found":
                stored = self._case(con, execution.key)
                if stored.revision != execution.case_revision or not self._compatible(
                    stored.case, execution.submission
                ):
                    changes["case_application"] = "revision_conflict"
                else:
                    original = execution.submission.journal.request
                    case = OrderCaseFile.model_validate(
                        stored.case.model_dump()
                        | {
                            "submission": OrderSubmission(
                                status="accepted",
                                submission_reference=original.submission_reference,
                                submitted_order=original.order,
                                submitted_geo_resolution=original.geo_resolution,
                                country_context=original.country_context,
                                recorded_at=result.evaluated_at,
                            ),
                            "company_order_number": result.company_order_number,
                            "updated_at": result.evaluated_at,
                        }
                    )
                    changes |= {
                        "case_application": "applied",
                        "applied_revision": stored.revision + 1,
                    }
            replacement = ReconciliationExecution.model_validate(execution.model_dump() | changes)
            if case is not None:
                con.execute(
                    "UPDATE cases SET revision=?,payload=? WHERE draft_id=? AND merchant_id=?",
                    (
                        replacement.applied_revision,
                        case.model_dump_json(),
                        str(execution.key.draft_id),
                        execution.key.merchant_id,
                    ),
                )
            self._write(con, replacement)
            self._audit(
                con, replacement, "reconciliation.result", result.status, result.evaluated_at
            )
            if result.status == "found":
                self._audit(
                    con,
                    replacement,
                    "reconciliation.case",
                    replacement.case_application,
                    result.evaluated_at,
                )
        return replacement

    def interrupt(self, execution, at):
        replacement = ReconciliationExecution.model_validate(
            execution.model_dump()
            | {
                "interrupted_at": at,
            }
        )
        with self.database.transaction(write=True) as con:
            self._compare(con, execution)
            if execution.result is not None:
                raise MemoryConflict("lookup already finished")
            self._write(con, replacement)
            self._audit(con, replacement, "reconciliation.interrupted", "unfinished", at)
