"""Actual synthetic services and SQLite; local safety, not company idempotency."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer
from wasel_core.domain import GeoResolution, MessageRecipient, OrderCheckRequest, ReviewKey
from wasel_core.domain.case_storage import OrderCaseKey
from wasel_core.domain.cases import OrderCaseFile
from wasel_core.domain.memory import SubmissionJournal
from wasel_core.domain.records import utc_now
from wasel_core.domain.submission import SubmissionRefused
from wasel_core.memory.cases import SQLiteCaseStorage
from wasel_core.memory.database import (
    InvalidMemory,
    MemoryConflict,
    MemoryNotFound,
    MemoryUnavailable,
    SQLiteDatabase,
    UnknownCommit,
)
from wasel_core.memory.operations import SQLiteOperationMemory
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.submission import OrderSubmitter
from wasel_runtime.order_checking import SuppliedSyntheticGeography
from wasel_runtime.order_review import synthetic_reply
from wasel_runtime.order_submission import demonstrate, main
from wasel_runtime.settings import load_settings
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.submission import PreparedSimulatorCreation


def run(awaitable):
    return asyncio.run(awaitable)


def inputs():
    request = OrderCheckRequest.model_validate_json(
        Path("examples/order-checking/request.json").read_text(encoding="utf-8")
    )
    geography = GeoResolution.model_validate_json(
        Path("examples/order-checking/unresolved.json").read_text(encoding="utf-8")
    )
    return request, geography


@pytest.fixture
def ready(database, company):
    request, geography = inputs()
    checker = OrderChecker(SuppliedSyntheticGeography(geography), company)
    reviewer = OrderReviewer(SQLiteOrderReviews(database), RecordingMessagingAdapter())
    review = reviewer.start(
        request,
        run(checker.check_order(request)),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:merchant"),
        uuid4(),
    )
    review = run(reviewer.send_summary(review.key))
    review = reviewer.apply_reply(review.key, synthetic_reply(review))
    return reviewer, review, checker


def submitter(database, company):
    return OrderSubmitter(SQLiteSubmissions(database), PreparedSimulatorCreation(company))


def orders(company):
    with company.state.transaction() as con:
        return con.execute("SELECT * FROM orders").fetchall()


def case(database, review):
    return run(
        SQLiteCaseStorage(database).load_case(OrderCaseKey(**review.key.model_dump()))
    ).stored


@pytest.mark.parametrize(
    "scenario,status,count",
    [
        ("normal", "accepted", 1),
        ("rejected", "rejected", 0),
        ("definite_failure", "failed", 0),
        ("lost_reply", "unknown", 1),
        ("delayed_visibility", "unknown", 1),
        ("unavailable", "unknown", 0),
    ],
)
def test_outcomes_are_durable_and_never_resent(ready, database, company, scenario, status, count):
    _, review, _ = ready
    service = company.for_scenario(scenario)
    outcome = run(submitter(database, service).submit(review.key))
    assert outcome.status == status and outcome.persistence == "confirmed"
    assert outcome.reconciliation_required == (status == "unknown")
    result, execution = outcome.result, outcome.execution
    assert result.matches_request(execution.journal.request)
    assert execution.review == review
    assert (
        execution.journal.translated_parameters_json == execution.journal.request.model_dump_json()
    )
    assert case(database, review).case.submission == result.submission
    assert case(database, review).case.company_order_number == result.company_order_number
    assert case(
        database, review
    ).case.needs_operations_review  # Unresolved geography is nonblocking.
    assert len(orders(company)) == count
    if status == "accepted":
        assert result.company_order_number == orders(company)[0]["number"]
    memory = SQLiteOperationMemory(database)
    events = memory.attempts(review.key.merchant_id, execution.journal.request.submission_reference)
    assert [event.kind for event in events] == ["prepared", "dispatch_started", "result"]
    assert len({event.attempt_id for event in events}) == 1
    assert (
        memory.journal(review.key.merchant_id, execution.journal.request.submission_reference)
        == execution.journal
    )
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    # An unprotected company would duplicate a second call; the workflow must prevent it.
    again = run(submitter(reopened, company.for_scenario("unprotected")).submit(review.key))
    assert again == outcome and len(orders(company)) == count


def test_current_company_permission_is_enforced_at_creation(ready, database, company):
    _, review, _ = ready
    company.accounts.set_permissions("fixture-merchant-actor", (), False)
    outcome = run(submitter(database, company).submit(review.key))
    assert outcome.status == "rejected" and outcome.result.rejection_kind == "access_denied"
    assert outcome.result.issues == () and not orders(company)


@pytest.mark.parametrize("gate", ["invalidated", "unconfirmed", "blocking"])
def test_saved_evidence_gates_before_any_claim(ready, database, company, gate):
    reviewer, review, checker = ready
    if gate == "invalidated":
        reviewer.invalidate_checks(review.key, "Synthetic external change")
    elif gate == "blocking":
        company.accounts.set_permissions("fixture-merchant-actor", (), False)
        run(reviewer.recheck(review.key, checker))
    else:
        reviewer.apply_reply(
            review.key,
            synthetic_reply(review).model_copy(update={"decision": "correction_requested"}),
        )
        run(reviewer.recheck(review.key, checker))
    with pytest.raises(SubmissionRefused):
        run(submitter(database, company).submit(review.key))
    with database.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM submission_executions").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM journals").fetchone()[0] == 0
    assert not orders(company)


def test_invalidation_during_preparation_closes_review_race(ready, database, company):
    reviewer, review, _ = ready

    class Changed(PreparedSimulatorCreation):
        def prepare_creation(self, request, at):
            journal = super().prepare_creation(request, at)
            reviewer.invalidate_checks(review.key, "Change before claim")
            return journal

    with pytest.raises(SubmissionRefused, match="review_changed"):
        run(OrderSubmitter(SQLiteSubmissions(database), Changed(company)).submit(review.key))
    assert SQLiteSubmissions(database).load(review.key) is None and not orders(company)


def test_simultaneous_callers_claim_once_even_without_company_protection(ready, database, company):
    _, review, _ = ready
    barrier = Barrier(6)

    class Together(PreparedSimulatorCreation):
        def prepare_creation(self, request, at):
            journal = super().prepare_creation(request, at)
            barrier.wait(timeout=10)
            return journal

    def call(_):
        reopened = SQLiteDatabase(database.path, dataset="synthetic", timeout_seconds=5)
        return run(
            OrderSubmitter(
                SQLiteSubmissions(reopened), Together(company.for_scenario("unprotected"))
            ).submit(review.key)
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(call, range(6)))
    assert len({result.execution.attempt_id for result in results}) == 1
    assert len({result.execution.journal.request.submission_reference for result in results}) == 1
    assert len(orders(company)) == 1


def test_pending_duplicate_does_not_trigger_create_or_lookup(ready, database, company):
    _, review, _ = ready

    class During(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            duplicate = await submitter(database, company).submit(review.key)
            assert duplicate.status == "unfinished" and duplicate.reconciliation_required
            assert not orders(company)
            return await super().execute_prepared(journal)

    result = run(OrderSubmitter(SQLiteSubmissions(database), During(company)).submit(review.key))
    assert result.status == "accepted" and len(orders(company)) == 1


@pytest.mark.parametrize("error_type", [asyncio.CancelledError, RuntimeError])
@pytest.mark.parametrize("created", [False, True])
def test_interruption_before_or_after_company_creation_never_resends(
    ready, database, company, error_type, created
):
    _, review, _ = ready

    class Interrupted(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            if created:
                await super().execute_prepared(journal)
            raise error_type("Synthetic interruption")

    with pytest.raises(error_type):
        run(OrderSubmitter(SQLiteSubmissions(database), Interrupted(company)).submit(review.key))
    execution = SQLiteSubmissions(database).load(review.key)
    assert execution.interrupted_at is not None and execution.result is None
    memory = SQLiteOperationMemory(database)
    assert (
        memory.attempts(review.key.merchant_id, execution.journal.request.submission_reference)[
            -1
        ].kind
        == "interrupted"
    )
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    outcome = run(submitter(reopened, company.for_scenario("unprotected")).submit(review.key))
    assert outcome.status == "unfinished" and outcome.reconciliation_required
    assert len(orders(company)) == int(created)


def install_commit_loss(monkeypatch, *, statement, committed):
    original = sqlite3.connect

    class Lost(sqlite3.Connection):
        affected = False

        def execute(self, sql, *args, **kwargs):
            if statement in sql:
                self.affected = True
            return super().execute(sql, *args, **kwargs)

        def commit(self):
            if self.affected:
                if committed:
                    super().commit()
                raise sqlite3.OperationalError("Synthetic lost commit acknowledgment")
            return super().commit()

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: original(*a, **kw, factory=Lost))


@pytest.mark.parametrize("committed", [False, True])
def test_uncertain_claim_commit_never_dispatches(ready, database, company, monkeypatch, committed):
    _, review, _ = ready
    with monkeypatch.context() as patch:
        install_commit_loss(
            patch, statement="INSERT INTO submission_executions", committed=committed
        )
        with pytest.raises(UnknownCommit):
            run(submitter(database, company).submit(review.key))
    assert not orders(company)
    execution = SQLiteSubmissions(database).load(review.key)
    assert (execution is not None) == committed
    if committed:
        outcome = run(submitter(database, company).submit(review.key))
        assert outcome.status == "unfinished" and outcome.reconciliation_required
        assert not orders(company)


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize(
    "scenario,status",
    [
        ("normal", "accepted"),
        ("rejected", "rejected"),
        ("definite_failure", "failed"),
        ("lost_reply", "unknown"),
    ],
)
def test_outcome_commit_loss_preserves_observation_and_prevents_resend(
    ready, database, company, monkeypatch, committed, scenario, status
):
    _, review, _ = ready
    with monkeypatch.context() as patch:
        install_commit_loss(patch, statement="UPDATE submission_executions", committed=committed)
        outcome = run(submitter(database, company.for_scenario(scenario)).submit(review.key))
    assert outcome.status == status and outcome.persistence == "unconfirmed"
    assert outcome.reconciliation_required and "do not resend" in outcome.warning
    assert outcome.execution.result is None and outcome.observed_result is not None
    if status == "accepted":
        assert outcome.observed_result.company_order_number == orders(company)[0]["number"]
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    again = run(submitter(reopened, company.for_scenario("unprotected")).submit(review.key))
    assert again.status == (status if committed else "unfinished")
    assert len(orders(company)) == int(status in ("accepted", "unknown"))
    assert case(database, review).case.submission_status == (status if committed else "pending")


@pytest.mark.parametrize("stage", ["claim", "result", "interrupted"])
def test_atomic_rollback_when_audit_cannot_be_saved(ready, database, company, stage):
    _, review, _ = ready

    def break_audit():
        with database.transaction(write=True) as con:
            con.execute(
                "CREATE TRIGGER fail_audit BEFORE INSERT ON audit "
                "BEGIN SELECT RAISE(ABORT, 'injected'); END"
            )

    class WithFailure(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            result = await super().execute_prepared(journal)
            break_audit()
            if stage == "interrupted":
                raise asyncio.CancelledError()
            return result

    if stage == "claim":
        break_audit()
        with pytest.raises(MemoryConflict):
            run(submitter(database, company).submit(review.key))
        assert SQLiteSubmissions(database).load(review.key) is None and not orders(company)
        with database.transaction() as con:
            for table in ("cases", "journals", "attempts", "submission_executions"):
                assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    else:
        service = OrderSubmitter(SQLiteSubmissions(database), WithFailure(company))
        if stage == "interrupted":
            with pytest.raises(asyncio.CancelledError):
                run(service.submit(review.key))
        else:
            outcome = run(service.submit(review.key))
            assert outcome.status == "accepted" and outcome.persistence == "unconfirmed"
        execution = SQLiteSubmissions(database).load(review.key)
        assert execution.result is None and execution.interrupted_at is None
        assert case(database, review).case.submission_status == "pending"
        assert (
            len(
                SQLiteOperationMemory(database).attempts(
                    review.key.merchant_id, execution.journal.request.submission_reference
                )
            )
            == 2
        )
        assert len(orders(company)) == 1


@pytest.mark.parametrize("change", ["number", "reference", "fingerprint", "price", "time", "shape"])
def test_unusable_success_never_becomes_acceptance(ready, database, company, change):
    _, review, _ = ready

    class Unusable(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            result = await super().execute_prepared(journal)
            data = result.model_dump(mode="json")
            if change == "number":
                data["company_order_number"] = None
            elif change == "reference":
                data["submission"]["submission_reference"] = str(uuid4())
            elif change == "fingerprint":
                data["input_fingerprint"] = "0" * 64
            elif change == "price":
                data["submission"]["submitted_order"]["order_price"] = "999.00"
            elif change == "time":
                data["submission"]["recorded_at"] = "2000-01-01T00:00:00Z"
            else:
                return {"unexpected": "raw synthetic response"}
            return data

    outcome = run(OrderSubmitter(SQLiteSubmissions(database), Unusable(company)).submit(review.key))
    assert outcome.status == "unknown" and outcome.reconciliation_required
    assert outcome.result.company_order_number is None and len(orders(company)) == 1
    assert case(database, review).case.company_order_number is None
    assert "raw synthetic response" not in outcome.model_dump_json()


def test_exact_request_stays_frozen_during_later_review_changes(ready, database, company):
    reviewer, review, checker = ready

    class LaterCorrection(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            changed = OrderCheckRequest.model_validate(
                review.request.model_dump()
                | {"order": review.request.order.model_dump() | {"order_price": "99.0000"}}
            )
            await reviewer.recheck(review.key, checker, request=changed)
            return await super().execute_prepared(journal)

    outcome = run(
        OrderSubmitter(SQLiteSubmissions(database), LaterCorrection(company)).submit(review.key)
    )
    original_price = str(review.request.order.order_price)
    assert str(outcome.execution.journal.request.order.order_price) == original_price
    assert json.loads(orders(company)[0]["request"])["order"]["order_price"] == original_price
    assert str(reviewer.store.load(review.key).request.order.order_price) == "99.0000"
    assert (
        run(submitter(database, company.for_scenario("unprotected")).submit(review.key)) == outcome
    )
    assert len(orders(company)) == 1


def test_merchant_scope_and_corruption_are_not_absence(ready, database, company):
    _, review, _ = ready
    run(submitter(database, company).submit(review.key))
    foreign = ReviewKey(merchant_id="other", draft_id=review.key.draft_id)
    assert SQLiteSubmissions(database).load(foreign) is None
    with pytest.raises(MemoryNotFound):
        run(submitter(database, company).submit(foreign))
    with database.transaction(write=True) as con:
        con.execute("UPDATE submission_executions SET payload='{}'")
    with pytest.raises(InvalidMemory):
        run(submitter(database, company).submit(review.key))
    assert len(orders(company)) == 1


def test_existing_complete_case_is_updated_atomically(ready, database, company):
    _, review, _ = ready
    saved = run(
        SQLiteCaseStorage(database).create_case(
            OrderCaseFile(order=review.request.order, country_context="LB")
        )
    )
    assert saved.status == "saved"
    outcome = run(submitter(database, company).submit(review.key))
    assert outcome.execution.case_revision == 2 and case(database, review).revision == 3
    assert case(database, review).case.created_at == saved.stored.case.created_at


def test_locked_store_does_not_dispatch(ready, database, company):
    _, review, _ = ready
    bounded = SQLiteDatabase(database.path, dataset="synthetic", timeout_seconds=0.01)
    with database.transaction(write=True):
        with pytest.raises(MemoryUnavailable):
            run(submitter(bounded, company).submit(review.key))
    assert not orders(company) and SQLiteSubmissions(database).load(review.key) is None


def test_schema_v3_upgrade_preserves_review_and_requires_explicit_action(ready, database, tmp_path):
    _, review, _ = ready
    path = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=3)
    with sqlite3.connect(path) as con:
        con.execute(
            "INSERT INTO order_reviews VALUES (?,?,?,?)",
            (
                str(review.key.draft_id),
                review.key.merchant_id,
                review.revision,
                review.model_dump_json(),
            ),
        )
    with pytest.raises(InvalidMemory, match="upgrade"):
        SQLiteDatabase(path, dataset="synthetic")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    reopened = SQLiteDatabase(path, dataset="synthetic")
    assert SQLiteOrderReviews(reopened).load(review.key) == review
    assert SQLiteSubmissions(reopened).load(review.key) is None


@pytest.mark.parametrize(
    "scenario,status",
    [
        (None, "accepted"),
        ("rejected", "rejected"),
        ("definite_failure", "failed"),
        ("lost_reply", "unknown"),
    ],
)
def test_runnable_http_demo(scenario, status):
    request, geography = inputs()
    output = demonstrate(
        request, geography, load_settings(Path("examples/simulator.toml")), scenario=scenario
    )
    assert output["simulated"] and output["status"] == output["restart_status"] == status
    assert output["same_saved_execution"] and not output["lookup_executed"]
    assert output["reconciliation_required"] == (status == "unknown")


def test_demo_command_and_invalid_input(capsys, tmp_path):
    arguments = [
        "--settings",
        "examples/simulator.toml",
        "--request",
        "examples/order-checking/request.json",
        "--geography-report",
        "examples/order-checking/unresolved.json",
    ]
    assert main(arguments) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "accepted"
    arguments[3] = str(tmp_path / "missing.json")
    assert main(arguments) == 2 and "error" in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("after_creation", [False, True])
def test_hard_process_stop_leaves_durable_no_resend_claim(
    ready, database, company, tmp_path, after_creation
):
    _, review, _ = ready
    settings = tmp_path / "synthetic-settings.json"
    settings.write_text(company.settings.model_dump_json(), encoding="utf-8")
    # Abrupt exit bypasses coordinator exception handling and Python cleanup.
    program = """
import asyncio, os, sys
from pathlib import Path
from uuid import UUID
from wasel_core.domain.order_review import ReviewKey
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.submission import OrderSubmitter
from wasel_runtime.settings import RuntimeSettings
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.submission import PreparedSimulatorCreation
class Stop(PreparedSimulatorCreation):
    async def execute_prepared(self, journal):
        if sys.argv[5] == "True":
            await super().execute_prepared(journal)
        os._exit(73)
settings = RuntimeSettings.model_validate_json(Path(sys.argv[1]).read_text(encoding="utf-8"))
store = SQLiteSubmissions(SQLiteDatabase(Path(sys.argv[2]), dataset="synthetic"))
key = ReviewKey(merchant_id=sys.argv[3], draft_id=UUID(sys.argv[4]))
asyncio.run(OrderSubmitter(store, Stop(SimulatedCompany(settings))).submit(key))
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path("src").resolve())
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            program,
            str(settings),
            str(database.path),
            review.key.merchant_id,
            str(review.key.draft_id),
            str(after_creation),
        ],
        env=env,
        capture_output=True,
        timeout=20,
    )
    assert child.returncode == 73, child.stderr.decode(errors="replace")
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    execution = SQLiteSubmissions(reopened).load(review.key)
    assert execution.result is None and execution.interrupted_at is None
    outcome = run(submitter(reopened, company.for_scenario("unprotected")).submit(review.key))
    assert outcome.status == "unfinished" and outcome.reconciliation_required
    assert len(orders(company)) == int(after_creation)


def test_saved_translation_is_exact_http_body(ready, database, simulator_url, monkeypatch):
    import wasel_runtime.simulator.client as client_module

    _, review, _ = ready
    original = client_module.Request
    bodies = []

    def capture(url, *args, **kwargs):
        request = original(url, *args, **kwargs)
        if url.endswith("/v1/orders/create"):
            bodies.append(request.data)
        return request

    monkeypatch.setattr(client_module, "Request", capture)
    outcome = run(submitter(database, SimulatorHTTPClient(simulator_url)).submit(review.key))
    assert outcome.status == "accepted"
    assert bodies == [outcome.execution.journal.translated_parameters_json.encode("utf-8")]


@pytest.mark.parametrize("change", ["case", "journal"])
def test_existing_attempt_evidence_cannot_be_bypassed_with_new_reference(
    ready, database, company, change
):
    _, review, _ = ready
    if change == "case":
        foreign = OrderCaseFile(
            order=type(review.request.order).model_validate(
                review.request.order.model_dump() | {"order_price": "99.0000"}
            ),
            country_context="LB",
        )
        assert run(SQLiteCaseStorage(database).create_case(foreign)).status == "saved"
    else:
        from wasel_core.domain.creation import CompanyOrderCreationRequest

        request = CompanyOrderCreationRequest(
            order=review.request.order,
            account_context=review.request.account_context,
            confirmation=review.confirmation,
            submission_reference=uuid4(),
            country_context=review.request.country_context,
            geo_resolution=review.checks.geo_resolution,
        )
        SQLiteOperationMemory(database).save_journal(
            SubmissionJournal(
                request=request,
                adapter_reference="synthetic-legacy:v1",
                translated_parameters_json=request.model_dump_json(),
                recorded_at=utc_now(),
            )
        )
    with pytest.raises(SubmissionRefused):
        run(submitter(database, company).submit(review.key))
    assert not orders(company) and SQLiteSubmissions(database).load(review.key) is None


def test_concurrent_case_write_does_not_erase_observed_acceptance(ready, database, company):
    _, review, _ = ready

    class ChangedCase(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            result = await super().execute_prepared(journal)
            with database.transaction(write=True) as con:
                con.execute("UPDATE cases SET revision=revision+1")
            return result

    outcome = run(
        OrderSubmitter(SQLiteSubmissions(database), ChangedCase(company)).submit(review.key)
    )
    assert outcome.status == "accepted" and outcome.persistence == "unconfirmed"
    assert outcome.reconciliation_required and outcome.result.company_order_number
    assert SQLiteSubmissions(database).load(review.key).result is None
    assert case(database, review).case.submission_status == "pending"
    again = run(submitter(database, company.for_scenario("unprotected")).submit(review.key))
    assert again.status == "unfinished" and len(orders(company)) == 1


def test_preparation_cannot_change_confirmed_business_inputs(ready, database, company):
    _, review, _ = ready

    class Changed(PreparedSimulatorCreation):
        def prepare_creation(self, request, at):
            return super().prepare_creation(
                request.model_copy(update={"submission_reference": uuid4()}), at
            )

    with pytest.raises(SubmissionRefused, match="translation_changed_request"):
        run(OrderSubmitter(SQLiteSubmissions(database), Changed(company)).submit(review.key))
    assert not orders(company) and SQLiteSubmissions(database).load(review.key) is None
