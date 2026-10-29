"""Offline local application against actual synthetic services and durable SQLite."""

import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from test_order_reconciliation import (
    Probe,
    case,
    history,
    identity,
    install_commit_loss,
    ready,  # noqa: F401 -- shared synthetic checker/reviewer fixture
    reconcile,
    run,
)
from test_order_reconciliation import (
    uncertain as unknown_creation,
)

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.case_storage import OrderCaseReplacement
from wasel_core.domain.cases import OrderCaseFile, OrderConfirmation, OrderSubmission
from wasel_core.domain.reconciliation import ReconciliationRefused, SavedFoundApplication
from wasel_core.domain.records import utc_now
from wasel_core.memory.cases import SQLiteCaseStorage
from wasel_core.memory.database import InvalidMemory, MemoryUnavailable, SQLiteDatabase
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.reconciliation import apply_saved_found
from wasel_runtime.saved_found_application import demonstrate, main
from wasel_runtime.settings import load_settings
from wasel_runtime.simulator.company import SimulatedCompany

uncertain = unknown_creation


def replace(database, key, **changes):
    current = SQLiteReconciliations(database).load_case(key)
    replacement = OrderCaseFile.model_validate(
        current.case.model_dump() | {"updated_at": utc_now()} | changes
    )
    result = SQLiteCaseStorage(database)._write(
        replacement, OrderCaseReplacement(case=replacement, expected_revision=current.revision)
    )
    assert result.status == "saved"
    return result.stored


@pytest.fixture
def saved_conflict(uncertain, database, company):
    key = uncertain.execution.key

    class Conflict(Probe):
        async def lookup_order(self, request):
            # A real case write occurs after claim and before the real synthetic lookup result.
            replace(database, key)
            return await super().lookup_order(request)

    result = reconcile(database, Conflict(company), key)
    assert result.persistence == "confirmed" and result.case_application == "revision_conflict"
    assert result.company_order_number.startswith("SIM-")
    return result.execution


@pytest.fixture
def authority(company):
    # Established by the actual synthetic account service before local application.
    return run(company.resolve_account_context(identity())).context


@pytest.fixture
def no_company_calls(monkeypatch):
    counts = {"create": 0, "lookup": 0, "account": 0}

    def guard():
        for method, kind in (
            ("create_order", "create"),
            ("lookup_order", "lookup"),
            ("resolve_account_context", "account"),
        ):

            async def forbidden(*args, _kind=kind, **kwargs):
                counts[_kind] += 1
                raise AssertionError("Saved found application cannot call company dependencies")

            monkeypatch.setattr(SimulatedCompany, method, forbidden)

    yield guard
    assert counts == {"create": 0, "lookup": 0, "account": 0}


def apply(database, execution, authority, *, store=None, clock=utc_now):
    return run(
        apply_saved_found(
            store or SQLiteReconciliations(database), execution.key, authority, clock=clock
        )
    )


def audit(database):
    with database.transaction() as con:
        return [json.loads(row[0]) for row in con.execute("SELECT payload FROM audit")]


def test_success_preserves_original_conflict_history_and_provenance(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()
    before, previous = history(database), case(database, saved_conflict.key)
    original_audit = audit(database)
    result = apply(database, saved_conflict, authority)
    assert result.status == "applied" and result.persistence == "confirmed"
    assert result.company_order_number == saved_conflict.result.company_order_number
    current = case(database, saved_conflict.key)
    assert current.revision == previous.revision + 1 == result.case_revision
    assert current.case.company_order_number == result.company_order_number
    assert current.case.submission_status == "accepted"
    assert current.case.order.model_dump_json() == previous.case.order.model_dump_json()
    assert current.case.geo_resolution == previous.case.geo_resolution
    assert current.case.created_at == previous.case.created_at
    assert current.case.updated_at >= previous.case.updated_at
    receipt = result.execution.saved_found_application
    assert receipt.account_context == authority
    assert receipt.result_fingerprint == SavedFoundApplication.fingerprint_for(
        saved_conflict.result
    )
    assert receipt.expected_revision == previous.revision
    assert receipt.applied_revision == current.revision
    assert result.execution.model_dump(exclude={"saved_found_application"}) == (
        saved_conflict.model_dump(exclude={"saved_found_application"})
    )
    assert result.execution.case_application == "revision_conflict"
    assert history(database) == before
    assert audit(database)[:-1] == original_audit
    entry = audit(database)[-1]
    assert entry["action"] == "reconciliation.saved_found_applied"
    assert entry["actor_reference"] == authority.actor_id
    assert entry["subject_reference"] == str(saved_conflict.result.submission_reference)


def test_repeat_and_restart_are_stable_and_do_not_regress(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()
    first = apply(database, saved_conflict, authority)
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    previous, events = case(reopened, saved_conflict.key), audit(reopened)
    second = apply(reopened, saved_conflict, authority)
    third = apply(reopened, saved_conflict, authority)
    assert first.status == "applied" and second.status == "already_applied"
    assert second == third
    assert second.execution == first.execution
    assert case(reopened, saved_conflict.key) == previous and audit(reopened) == events


def test_six_concurrent_callers_make_one_transition(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()
    barrier = Barrier(6)

    class Concurrent(SQLiteReconciliations):
        def load_case(self, key):
            current = super().load_case(key)
            barrier.wait(timeout=10)
            return current

    previous = case(database, saved_conflict.key)
    with ThreadPoolExecutor(6) as pool:
        outcomes = list(
            pool.map(
                lambda _: apply(database, saved_conflict, authority, store=Concurrent(database)),
                range(6),
            )
        )
    assert [result.status for result in outcomes].count("applied") == 1
    assert [result.status for result in outcomes].count("already_applied") == 5
    assert len({result.company_order_number for result in outcomes}) == 1
    assert case(database, saved_conflict.key).revision == previous.revision + 1
    assert sum(e["action"] == "reconciliation.saved_found_applied" for e in audit(database)) == 1


def test_second_revision_race_is_honest_conflict(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()

    class Race(SQLiteReconciliations):
        def apply_found(self, execution, expected_revision, context, at):
            self.competing = replace(database, execution.key)
            return super().apply_found(execution, expected_revision, context, utc_now())

    store = Race(database)
    result = apply(database, saved_conflict, authority, store=store)
    assert result.status == "revision_conflict" and result.warning
    assert case(database, saved_conflict.key) == store.competing
    assert SQLiteReconciliations(database).load(saved_conflict.key) == saved_conflict
    assert result.company_order_number == saved_conflict.result.company_order_number
    assert apply(database, saved_conflict, authority).status == "applied"


def test_preserves_later_current_geography(saved_conflict, authority, database, no_company_calls):
    no_company_calls()
    previous = case(database, saved_conflict.key)
    geography = previous.case.geo_resolution.model_copy(
        update={"evaluated_at": utc_now(), "evidence_references": ("synthetic:new-geography",)}
    )
    replace(database, saved_conflict.key, geo_resolution=geography)
    result = apply(database, saved_conflict, authority)
    current = case(database, saved_conflict.key)
    assert result.status == "applied" and current.case.geo_resolution == geography
    assert current.case.submission.submitted_geo_resolution == (
        saved_conflict.submission.journal.request.geo_resolution
    )


@pytest.mark.parametrize(
    "change",
    [
        "order",
        "decimal",
        "confirmation",
        "country",
        "reference",
        "submission_geo",
        "reason",
        "pending",
        "rejected",
        "failed",
        "not_attempted",
        "different_number",
        "accepted_time",
    ],
)
def test_incompatible_current_business_state_is_never_replaced(
    saved_conflict, authority, database, no_company_calls, change
):
    no_company_calls()
    key = saved_conflict.key
    old = case(database, key).case
    changes = {}
    if change in ("order", "decimal"):
        order = old.order.model_copy(
            update={"order_price": Decimal(str(old.order.order_price) + "0")}
            if change == "decimal"
            else {"source_references": ("synthetic:changed-source",)}
        )
        order = type(old.order).model_validate(order.model_dump())
        # A changed decimal representation needs new approval; IDs remain equal.
        changes = {
            "order": order,
            "confirmation": OrderConfirmation(
                **(
                    old.confirmation.model_dump()
                    | {"order_fingerprint": OrderConfirmation.fingerprint_for(order)}
                )
            ),
        }
        if change == "decimal":
            changes["submission"] = None
    elif change == "confirmation":
        changes["confirmation"] = old.confirmation.model_copy(
            update={"evidence_reference": "synthetic:different-approval"}
        )
    elif change == "country":
        changes = {"country_context": "US", "geo_resolution": None}
    elif change == "not_attempted":
        changes["submission"] = None
    elif change in ("different_number", "accepted_time"):
        accepted = SQLiteReconciliations._accepted_submission(saved_conflict)
        if change == "accepted_time":
            accepted = accepted.model_copy(update={"recorded_at": utc_now()})
        changes = {
            "submission": accepted,
            "company_order_number": (
                "SIM-CONFLICTING"
                if change == "different_number"
                else saved_conflict.result.company_order_number
            ),
        }
    else:
        fields = {
            "reference": {"submission_reference": uuid4()},
            "submission_geo": {"submitted_geo_resolution": None},
            "reason": {"reason": "Different uncertainty"},
            "pending": {"status": "pending", "reason": None},
            "rejected": {"status": "rejected", "reason": "Synthetic rejection"},
            "failed": {"status": "failed", "reason": "Synthetic definite failure"},
        }[change]
        changes["submission"] = OrderSubmission.model_validate(old.submission.model_dump() | fields)
    previous = replace(database, key, **changes)
    events = audit(database)
    result = apply(database, saved_conflict, authority)
    assert result.status == "incompatible" and result.warning
    assert result.company_order_number == saved_conflict.result.company_order_number
    assert case(database, key) == previous and audit(database) == events
    assert SQLiteReconciliations(database).load(key) == saved_conflict


@pytest.mark.parametrize("original_conflict", [False, True])
def test_matching_preexisting_acceptance_is_read_only(
    uncertain, authority, database, company, no_company_calls, original_conflict
):
    if original_conflict:
        # Save a found conflict by changing the case inside lookup.
        class Conflict(Probe):
            async def lookup_order(self, request):
                replace(database, uncertain.execution.key)
                return await super().lookup_order(request)

        execution = reconcile(database, Conflict(company), uncertain.execution.key).execution
        replace(
            database,
            execution.key,
            submission=SQLiteReconciliations._accepted_submission(execution),
            company_order_number=execution.result.company_order_number,
        )
    else:
        execution = reconcile(database, Probe(company), uncertain.execution.key).execution
    no_company_calls()
    previous, events = case(database, execution.key), audit(database)
    result = apply(database, execution, authority)
    assert result.status == "already_applied"
    assert result.execution.saved_found_application is None
    assert result.execution == execution
    assert case(database, execution.key) == previous and audit(database) == events


def test_receipt_prevents_reapplication_after_later_state_change(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()
    applied = apply(database, saved_conflict, authority)
    previous = replace(
        database,
        saved_conflict.key,
        submission=saved_conflict.submission.result.submission,
        company_order_number=None,
    )
    result = apply(database, saved_conflict, authority)
    assert result.status == "incompatible"
    assert result.execution.saved_found_application == applied.execution.saved_found_application
    assert case(database, saved_conflict.key) == previous


@pytest.mark.parametrize("field", ["merchant", "future"])
def test_authority_must_be_established_and_exactly_scoped(
    saved_conflict, authority, database, no_company_calls, field
):
    no_company_calls()
    context = AccountContext.model_validate(
        authority.model_dump()
        | (
            {"merchant_id": "foreign-merchant"}
            if field == "merchant"
            else {"checked_at": utc_now() + timedelta(days=1)}
        )
    )
    with pytest.raises(ValueError, match="exact-merchant"):
        apply(database, saved_conflict, context)
    assert SQLiteReconciliations(database).load(saved_conflict.key) == saved_conflict


def test_established_staff_can_apply(
    saved_conflict, authority, database, company, no_company_calls
):
    staff = run(company.resolve_account_context(identity("fixture-staff-sender"))).context
    assert staff.entry_mode == "data_entry"
    no_company_calls()
    result = apply(database, saved_conflict, staff)
    assert result.status == "applied"
    assert result.execution.saved_found_application.account_context.actor_id == staff.actor_id


@pytest.mark.parametrize(
    "stage",
    [
        "claimed",
        "prepared",
        "interrupted",
        "not_created",
        "inconclusive",
        "access_denied",
        "temporarily_unavailable",
        "invalid_company_data",
    ],
)
def test_nonfound_and_incomplete_records_are_ineligible(
    uncertain, authority, database, company, no_company_calls, stage
):
    store, key = SQLiteReconciliations(database), uncertain.execution.key
    execution, owned = store.claim(key, identity(), utc_now())
    assert owned
    if stage != "claimed":
        context = run(company.resolve_account_context(identity()))
        execution = store.record_account(execution, context, utc_now())
        if stage == "interrupted":
            store.interrupt(execution, utc_now())
        elif stage != "prepared":
            from wasel_core.domain.lookup import CompanyOrderLookupResult

            result = CompanyOrderLookupResult(
                submission_reference=execution.lookup_request.creation_request.submission_reference,
                input_fingerprint=execution.lookup_request.fingerprint(),
                evaluated_at=utc_now(),
                status=stage,
                reason="Synthetic nonfound outcome",
            )
            store.finish(execution, result)
    no_company_calls()
    before, previous = store.load(key), case(database, key)
    with pytest.raises(ReconciliationRefused, match="saved_found_required"):
        apply(database, execution, authority)
    assert store.load(key) == before and case(database, key) == previous


@pytest.mark.parametrize(
    "corruption",
    ["reference", "fingerprint", "request", "merchant", "case", "number", "attempt", "journal"],
)
def test_durable_binding_corruption_is_not_eligible_evidence(
    saved_conflict, authority, database, no_company_calls, corruption
):
    no_company_calls()
    key, previous = saved_conflict.key, case(database, saved_conflict.key)
    with database.transaction(write=True) as con:
        record = json.loads(saved_conflict.model_dump_json())
        if corruption == "reference":
            record["result"]["submission_reference"] = str(uuid4())
        elif corruption == "fingerprint":
            record["result"]["input_fingerprint"] = "a" * 64
        elif corruption == "request":
            record["lookup_request"]["creation_request"]["order"]["order_price"] += "0"
        elif corruption == "merchant":
            record["account_result"]["context"]["merchant_id"] = "foreign"
        elif corruption == "case":
            record["submission"]["review"]["request"]["order"]["draft_id"] = str(uuid4())
        elif corruption == "number":
            record["result"]["company_order_number"] = None
        elif corruption == "attempt":
            con.execute("DELETE FROM attempts WHERE kind='result'")
        elif corruption == "journal":
            con.execute("DROP TRIGGER journal_no_update")
            con.execute("UPDATE journals SET payload='{}'")
        if corruption not in ("attempt", "journal"):
            con.execute("UPDATE reconciliations SET payload=?", (json.dumps(record),))
    with pytest.raises(InvalidMemory):
        apply(database, saved_conflict, authority)
    assert case(database, key) == previous


def test_wrong_key_is_not_found(saved_conflict, authority, database, no_company_calls):
    no_company_calls()
    for fields in ({"draft_id": uuid4()}, {"merchant_id": "foreign"}):
        key = saved_conflict.key.model_copy(update=fields)
        context = authority.model_copy(update={"merchant_id": key.merchant_id})
        with pytest.raises(ReconciliationRefused, match="reconciliation_not_found"):
            run(apply_saved_found(SQLiteReconciliations(database), key, context))


@pytest.mark.parametrize("committed", [False, True])
def test_unknown_commit_retains_number_and_explicit_later_call_inspects_state(
    saved_conflict, authority, database, no_company_calls, monkeypatch, committed
):
    no_company_calls()
    previous, before = case(database, saved_conflict.key), history(database)
    with monkeypatch.context() as patch:
        install_commit_loss(patch, statement="UPDATE cases", committed=committed)
        result = apply(database, saved_conflict, authority)
    assert result.status == "unconfirmed" and result.persistence == "unconfirmed" and result.warning
    assert result.company_order_number == saved_conflict.result.company_order_number
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    stored = SQLiteReconciliations(reopened).load(saved_conflict.key)
    assert (stored.saved_found_application is not None) == committed
    assert case(reopened, saved_conflict.key).revision == previous.revision + int(committed)
    assert history(reopened) == before
    later = apply(reopened, saved_conflict, authority)
    assert later.status == ("already_applied" if committed else "applied")
    assert case(reopened, saved_conflict.key).revision == previous.revision + 1
    assert sum(e["action"] == "reconciliation.saved_found_applied" for e in audit(reopened)) == 1


@pytest.mark.parametrize("table", ["cases", "reconciliations", "audit"])
def test_failed_local_write_rolls_back_case_receipt_and_audit_together(
    saved_conflict, authority, database, no_company_calls, table
):
    no_company_calls()
    previous, events = case(database, saved_conflict.key), audit(database)
    with database.transaction(write=True) as con:
        operation = "INSERT" if table == "audit" else "UPDATE"
        con.execute(
            f"CREATE TRIGGER fail_application BEFORE {operation} ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'synthetic application write failure'); END"
        )
    result = apply(database, saved_conflict, authority)
    assert result.persistence == "unconfirmed" and result.status == "unconfirmed" and result.warning
    assert result.company_order_number == saved_conflict.result.company_order_number
    assert case(database, saved_conflict.key) == previous and audit(database) == events
    assert SQLiteReconciliations(database).load(saved_conflict.key) == saved_conflict


def test_failure_after_reading_evidence_retains_number(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()

    class Unavailable(SQLiteReconciliations):
        def load_case(self, key):
            raise MemoryUnavailable("Synthetic failure after evidence read")

    result = apply(database, saved_conflict, authority, store=Unavailable(database))
    assert result.status == "unconfirmed" and result.warning
    assert result.company_order_number == saved_conflict.result.company_order_number


@pytest.mark.parametrize(
    "point", ["before_transaction", "after_case", "after_receipt", "committed"]
)
def test_hard_interruption_and_restart_never_automatically_apply(
    saved_conflict, authority, database, no_company_calls, tmp_path, point
):
    no_company_calls()
    code = """
import asyncio, json, os, sqlite3, sys
from pathlib import Path
from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.order_review import ReviewKey
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.reconciliation import apply_saved_found
from wasel_runtime.simulator.company import SimulatedCompany
async def forbidden(*a, **kw):
    raise AssertionError("No company I/O on explicit local application")
SimulatedCompany.create_order = forbidden
SimulatedCompany.lookup_order = forbidden
data = json.loads(Path(sys.argv[1]).read_text())
database = SQLiteDatabase(Path(data["path"]), dataset="synthetic")
store = SQLiteReconciliations(database)
point = data["point"]
if point == "before_transaction":
    old = store.load_case
    def stop(key):
        old(key)
        os._exit(73)
    store.load_case = stop
elif point != "committed":
    original = sqlite3.connect
    class Stop(sqlite3.Connection):
        def execute(self, sql, *a, **kw):
            result = super().execute(sql, *a, **kw)
            if ((point == "after_case" and sql.startswith("UPDATE cases")) or
                (point == "after_receipt" and sql.startswith("UPDATE reconciliations"))):
                os._exit(73)
            return result
    sqlite3.connect = lambda *a, **kw: original(*a, **kw, factory=Stop)
asyncio.run(apply_saved_found(
    store, ReviewKey.model_validate(data["key"]),
    AccountContext.model_validate(data["authority"])))
os._exit(73)
"""
    input_file = tmp_path / "interruption.json"
    input_file.write_text(
        json.dumps(
            {
                "path": str(database.path),
                "point": point,
                "key": saved_conflict.key.model_dump(mode="json"),
                "authority": authority.model_dump(mode="json"),
            }
        ),
        encoding="utf-8",
    )
    previous = case(database, saved_conflict.key)
    completed = subprocess.run(
        [sys.executable, "-c", code, str(input_file)],
        env=os.environ | {"PYTHONPATH": str(Path("src").resolve())},
        timeout=30,
    )
    assert completed.returncode == 73
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    # Opening and reading do nothing automatically, even with durable found evidence.
    current = case(reopened, saved_conflict.key)
    committed = point == "committed"
    assert current.revision == previous.revision + int(committed)
    assert (
        SQLiteReconciliations(reopened).load(saved_conflict.key).saved_found_application is not None
    ) == committed
    result = apply(reopened, saved_conflict, authority)
    assert result.status == ("already_applied" if committed else "applied")
    assert result.company_order_number == saved_conflict.result.company_order_number


@pytest.mark.parametrize("committed", [False, True])
def test_observed_unsaved_lookup_is_not_application_authority(
    uncertain, authority, database, company, no_company_calls, monkeypatch, committed
):
    class Lost(Probe):
        async def lookup_order(self, request):
            replace(database, uncertain.execution.key)
            result = await super().lookup_order(request)
            install_commit_loss(
                monkeypatch, statement="UPDATE reconciliations", committed=committed
            )
            return result

    observed = reconcile(database, Lost(company), uncertain.execution.key)
    assert observed.persistence == "unconfirmed" and observed.company_order_number
    monkeypatch.undo()
    no_company_calls()
    if committed:
        result = apply(database, observed.execution, authority)
        assert (
            result.status == "applied"
            and result.company_order_number == observed.company_order_number
        )
    else:
        with pytest.raises(ReconciliationRefused, match="saved_found_required"):
            apply(database, observed.execution, authority)


@pytest.mark.parametrize("point", ["before", "during", "after"])
def test_cancellation_propagates_and_explicit_later_call_reads_state(
    saved_conflict, authority, database, no_company_calls, point
):
    no_company_calls()

    class Cancelled(SQLiteReconciliations):
        def apply_found(self, *args):
            if point == "before":
                raise asyncio.CancelledError()
            result = super().apply_found(*args)
            if point == "after":
                raise asyncio.CancelledError()
            return result

        def _write(self, con, record):
            super()._write(con, record)
            if point == "during":
                raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        apply(database, saved_conflict, authority, store=Cancelled(database))
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    result = apply(reopened, saved_conflict, authority)
    assert result.status == ("already_applied" if point == "after" else "applied")


def test_clock_cannot_regress_case_or_lookup_time(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()
    future = utc_now() + timedelta(days=1)
    previous = replace(database, saved_conflict.key, updated_at=future)
    result = apply(database, saved_conflict, authority)
    assert result.status == "incompatible" and case(database, saved_conflict.key) == previous


def test_durable_source_change_during_application_retains_saved_number(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()
    previous = case(database, saved_conflict.key)

    class Changed(SQLiteReconciliations):
        def apply_found(self, *args):
            with database.transaction(write=True) as con:
                con.execute("DELETE FROM attempts WHERE kind='result'")
            return super().apply_found(*args)

    result = apply(database, saved_conflict, authority, store=Changed(database))
    assert result.status == "unconfirmed" and "invalid_stored_data" in result.warning
    assert result.company_order_number == saved_conflict.result.company_order_number
    assert case(database, saved_conflict.key) == previous


@pytest.mark.parametrize("field", ["result", "merchant", "revision", "time"])
def test_receipt_binding_is_revalidated_after_restart(
    saved_conflict, authority, database, no_company_calls, field
):
    no_company_calls()
    applied = apply(database, saved_conflict, authority)
    payload = json.loads(applied.execution.model_dump_json())
    receipt = payload["saved_found_application"]
    if field == "result":
        receipt["result_fingerprint"] = "b" * 64
    elif field == "merchant":
        receipt["account_context"]["merchant_id"] = "foreign"
    elif field == "revision":
        receipt["applied_revision"] += 1
    else:
        receipt["applied_at"] = saved_conflict.claimed_at.isoformat()
    with database.transaction(write=True) as con:
        con.execute("UPDATE reconciliations SET payload=?", (json.dumps(payload),))
    with pytest.raises(InvalidMemory):
        apply(SQLiteDatabase(database.path, dataset="synthetic"), saved_conflict, authority)


def test_existing_reconcile_read_reports_application_without_losing_conflict(
    saved_conflict, authority, database, no_company_calls
):
    no_company_calls()
    apply(database, saved_conflict, authority)
    # Existing reconciliation returns its durable state and cannot call either port.
    from wasel_core.reconciliation import OrderReconciler

    result = run(
        OrderReconciler(SQLiteReconciliations(database), None, None).reconcile(
            saved_conflict.key, identity()
        )
    )
    assert result.case_application == "applied" and not result.uncertainty_remaining
    assert result.execution.case_application == "revision_conflict" and result.warning is None


def test_runnable_offline_demonstration_and_cli(capsys):
    from wasel_core.domain import GeoResolution, OrderCheckRequest

    request_path = Path("examples/order-checking/request.json")
    report_path = Path("examples/order-checking/unresolved.json")
    result = demonstrate(
        OrderCheckRequest.model_validate_json(request_path.read_text(encoding="utf-8")),
        GeoResolution.model_validate_json(report_path.read_text(encoding="utf-8")),
        load_settings(Path("examples/simulator.toml")),
    )
    assert result["setup"]["creation_calls"] == result["setup"]["lookup_calls"] == 1
    assert result["application"]["creation_calls"] == result["application"]["lookup_calls"] == 0
    assert result["application"]["account_calls"] == 0
    assert result["application"]["status"] == "applied"
    assert result["explicit_after_restart"] == "already_applied"
    assert result["original_creation_unchanged"] and result["original_conflict_preserved"]
    assert (
        main(
            [
                "--settings",
                "examples/simulator.toml",
                "--request",
                str(request_path),
                "--geography-report",
                str(report_path),
            ]
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["application"]["creation_calls"] == output["application"]["lookup_calls"] == 0
