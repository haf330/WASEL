"""Actual synthetic company/SQLite; no real company or exactly-once guarantee."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer
from wasel_core.domain import GeoResolution, MessageRecipient, OrderCheckRequest
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.case_storage import OrderCaseKey, OrderCaseReplacement
from wasel_core.domain.cases import OrderConfirmation
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.reconciliation import ReconciliationRefused
from wasel_core.domain.records import utc_now
from wasel_core.memory.cases import SQLiteCaseStorage
from wasel_core.memory.database import (
    InvalidMemory,
    MemoryUnavailable,
    SQLiteDatabase,
    UnknownCommit,
)
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.reconciliation import OrderReconciler
from wasel_core.submission import OrderSubmitter
from wasel_runtime.order_checking import SuppliedSyntheticGeography
from wasel_runtime.order_reconciliation import demonstrate, main
from wasel_runtime.order_review import synthetic_reply
from wasel_runtime.settings import load_settings
from wasel_runtime.simulator.client import InvalidSimulatorResponse, SimulatorHTTPClient
from wasel_runtime.simulator.submission import PreparedSimulatorCreation


def run(awaitable):
    return asyncio.run(awaitable)


def identity(actor="fixture-merchant-sender"):
    return AccountContextRequest(
        actor_reference=actor, source_channel="whatsapp", merchant_id="fixture-merchant"
    )


@pytest.fixture
def ready(database, company):
    request = OrderCheckRequest.model_validate_json(
        Path("examples/order-checking/request.json").read_text(encoding="utf-8")
    )
    geography = GeoResolution.model_validate_json(
        Path("examples/order-checking/unresolved.json").read_text(encoding="utf-8")
    )
    reviewer = OrderReviewer(SQLiteOrderReviews(database), RecordingMessagingAdapter())
    review = reviewer.start(
        request,
        run(OrderChecker(SuppliedSyntheticGeography(geography), company).check_order(request)),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:merchant"),
        uuid4(),
    )
    review = run(reviewer.send_summary(review.key))
    return reviewer.apply_reply(review.key, synthetic_reply(review))


def submit(database, company, key, scenario="lost_reply"):
    return run(
        OrderSubmitter(
            SQLiteSubmissions(database), PreparedSimulatorCreation(company.for_scenario(scenario))
        ).submit(key)
    )


@pytest.fixture
def uncertain(ready, database, company):
    return submit(database, company, ready.key)


class Probe:
    def __init__(self, company):
        self.company, self.accounts, self.lookups = company, 0, 0
        self.requests = []

    async def resolve_account_context(self, request):
        self.accounts += 1
        return await self.company.resolve_account_context(request)

    async def lookup_order(self, request):
        self.lookups += 1
        self.requests.append(request)
        return await self.company.lookup_order(request)


def reconcile(database, probe, key, account=None):
    return run(
        OrderReconciler(SQLiteReconciliations(database), probe, probe).reconcile(
            key, account or identity()
        )
    )


def case(database, key):
    return run(SQLiteCaseStorage(database).load_case(OrderCaseKey(**key.model_dump()))).stored


def history(database):
    with database.transaction() as con:
        return {
            table: [tuple(row) for row in con.execute(f"SELECT * FROM {table}")]
            for table in ("journals", "attempts", "submission_executions", "order_reviews")
        }


def test_found_preserves_history_exact_inputs_and_lookup_provenance(uncertain, database, company):
    key = uncertain.execution.key
    before, previous = history(database), case(database, key)
    probe = Probe(company)
    result = reconcile(database, probe, key)
    assert result.status == "found" and result.persistence == "confirmed"
    assert not result.uncertainty_remaining and result.case_application == "applied"
    assert probe.accounts == probe.lookups == 1
    saved = case(database, key)
    assert saved.revision == previous.revision + 1 == result.execution.applied_revision
    assert saved.case.company_order_number == result.company_order_number
    assert saved.case.submission_status == "accepted"
    assert saved.case.order.model_dump_json() == previous.case.order.model_dump_json()
    assert saved.case.geo_resolution == previous.case.geo_resolution
    assert saved.case.submission.submitted_order == uncertain.execution.journal.request.order
    assert history(database) == before
    lookup = result.execution.lookup_request
    assert (
        lookup.creation_request.model_dump_json()
        == uncertain.execution.journal.request.model_dump_json()
    )
    assert lookup.account_context.checked_at >= result.execution.claimed_at
    assert lookup.creation_request.account_context != lookup.account_context
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    assert SQLiteReconciliations(reopened).load(key) == result.execution
    assert reconcile(reopened, probe, key) == result and probe.lookups == 1
    assert SQLiteSubmissions(reopened).load(key).result.submission.status == "unknown"
    with database.transaction() as con:
        entries = [json.loads(row[0]) for row in con.execute("SELECT payload FROM audit")]
    assert entries[-1]["action"] == "reconciliation.case"
    assert entries[-1]["subject_reference"] == str(lookup.creation_request.submission_reference)


@pytest.mark.parametrize(
    "scenario,status",
    [
        ("delayed_visibility", "inconclusive"),
        ("unavailable", "inconclusive"),
    ],
)
def test_empty_or_hidden_is_inconclusive_and_never_retried(
    ready, database, company, scenario, status
):
    submit(database, company, ready.key, scenario)
    probe = Probe(company)
    first = reconcile(database, probe, ready.key)
    assert first.status == status and first.uncertainty_remaining
    assert (
        first.company_order_number is None
        and case(database, ready.key).case.submission_status == "unknown"
    )
    company.state.advance(1000)
    assert reconcile(database, probe, ready.key) == first and probe.lookups == 1


@pytest.mark.parametrize("scenario", ["rejected", "definite_failure"])
def test_authoritative_noncreation_keeps_original_unknown(ready, database, company, scenario):
    class LostResponse(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            await super().execute_prepared(journal)
            return None  # Lost/unusable response despite a final synthetic noncreation.

    run(
        OrderSubmitter(
            SQLiteSubmissions(database), LostResponse(company.for_scenario(scenario))
        ).submit(ready.key)
    )
    before = history(database)
    probe = Probe(company)
    outcome = reconcile(database, probe, ready.key)
    assert outcome.status == "not_created" and not outcome.uncertainty_remaining
    assert "no pending create remains" in outcome.result.reason
    assert outcome.company_order_number is None and history(database) == before
    assert case(database, ready.key).case.submission_status == "unknown"
    assert submit(database, company, ready.key, "unprotected").status == "unknown"
    assert reconcile(database, probe, ready.key) == outcome and probe.lookups == 1


def test_active_submission_refused_without_dependency_calls(ready, database, company):
    probe = Probe(company)

    class During(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            with pytest.raises(ReconciliationRefused, match="saved_unknown_required"):
                await OrderReconciler(SQLiteReconciliations(database), probe, probe).reconcile(
                    ready.key, identity()
                )
            return await super().execute_prepared(journal)

    result = run(OrderSubmitter(SQLiteSubmissions(database), During(company)).submit(ready.key))
    assert result.status == "accepted" and probe.accounts == probe.lookups == 0


@pytest.mark.parametrize("scenario", ["normal", "rejected", "definite_failure"])
def test_settled_creation_refused(ready, database, company, scenario):
    submit(database, company, ready.key, scenario)
    probe = Probe(company)
    with pytest.raises(ReconciliationRefused, match="saved_unknown_required"):
        reconcile(database, probe, ready.key)
    assert probe.accounts == probe.lookups == 0


def test_interrupted_creation_remains_ineligible_on_restart(ready, database, company):
    class Interrupted(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            await super().execute_prepared(journal)
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        run(OrderSubmitter(SQLiteSubmissions(database), Interrupted(company)).submit(ready.key))
    assert SQLiteSubmissions(database).load(ready.key).interrupted_at is not None
    probe = Probe(company)
    with pytest.raises(ReconciliationRefused, match="saved_unknown_required"):
        reconcile(SQLiteDatabase(database.path, dataset="synthetic"), probe, ready.key)
    assert probe.accounts == probe.lookups == 0


def test_six_simultaneous_callers_only_one_investigation(uncertain, database, company):
    barrier = Barrier(6)
    probe = Probe(company)

    def call(_):
        reopened = SQLiteDatabase(database.path, dataset="synthetic", timeout_seconds=5)
        barrier.wait(timeout=10)
        return reconcile(reopened, probe, uncertain.execution.key)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(call, range(6)))
    assert sum(result.status == "found" for result in results) >= 1
    assert probe.accounts == probe.lookups == 1
    assert len({result.execution.claimed_at for result in results}) == 1
    assert reconcile(database, probe, uncertain.execution.key).status == "found"


@pytest.mark.parametrize("stage", ["account", "lookup"])
@pytest.mark.parametrize("error_type", [asyncio.CancelledError, RuntimeError])
def test_interrupted_investigation_remains_blocked(uncertain, database, company, stage, error_type):
    class Interrupted(Probe):
        async def resolve_account_context(self, request):
            result = await super().resolve_account_context(request)
            if stage == "account":
                raise error_type()
            return result

        async def lookup_order(self, request):
            await super().lookup_order(request)
            raise error_type()

    probe = Interrupted(company)
    with pytest.raises(error_type):
        reconcile(database, probe, uncertain.execution.key)
    saved = SQLiteReconciliations(database).load(uncertain.execution.key)
    assert saved.interrupted_at is not None and saved.result is None
    counts = probe.accounts, probe.lookups
    again = reconcile(
        SQLiteDatabase(database.path, dataset="synthetic"), probe, uncertain.execution.key
    )
    assert again.status == "unfinished" and again.uncertainty_remaining
    assert (probe.accounts, probe.lookups) == counts


@pytest.mark.parametrize(
    "failure,status",
    [
        ("denied", "access_denied"),
        ("unavailable", "temporarily_unavailable"),
        ("invalid_data", "invalid_company_data"),
    ],
)
@pytest.mark.parametrize("stage", ["account", "lookup"])
def test_account_and_lookup_failures_preserve_uncertainty(
    uncertain, database, company, stage, failure, status
):
    if failure == "denied":
        if stage == "account":
            company.accounts.set_permissions("fixture-merchant-actor", (), False)
        service = company
    else:
        service = company.for_scenario(failure)

    class Failure(Probe):
        async def resolve_account_context(self, request):
            self.accounts += 1
            result = await (service if stage == "account" else company).resolve_account_context(
                request
            )
            if stage == "lookup" and failure == "denied":
                company.accounts.set_permissions("fixture-merchant-actor", (), False)
            return result

        async def lookup_order(self, request):
            self.lookups += 1
            return await service.lookup_order(request)

    probe = Failure(company)
    result = reconcile(database, probe, uncertain.execution.key)
    assert result.status == status and result.uncertainty_remaining
    assert result.company_order_number is None and probe.lookups == int(stage == "lookup")
    company.accounts.set_permissions("fixture-merchant-actor", ("fixture-merchant",), True)
    assert reconcile(database, probe, uncertain.execution.key) == result
    assert (
        probe.accounts == 1
        and case(database, uncertain.execution.key).case.submission_status == "unknown"
    )


@pytest.mark.parametrize(
    "change", ["reference", "fingerprint", "number", "time", "old_context", "decimal"]
)
def test_lookup_binding_and_chronology_reject_unusable_success(
    uncertain, database, company, change
):
    class Invalid(Probe):
        async def lookup_order(self, request):
            result = await super().lookup_order(request)
            data = result.model_dump()
            if change == "reference":
                data["submission_reference"] = uuid4()
            elif change == "fingerprint":
                data["input_fingerprint"] = "0" * 64
            elif change == "number":
                data["company_order_number"] = " "
            elif change == "time":
                data["evaluated_at"] = request.account_context.checked_at - timedelta(seconds=1)
            else:
                altered = request.model_dump(mode="json")
                if change == "old_context":
                    altered["account_context"] = (
                        request.creation_request.account_context.model_dump(mode="json")
                    )
                else:
                    altered["creation_request"]["order"]["order_price"] += "0"
                    changed = CanonicalOrderDraft.model_validate(
                        altered["creation_request"]["order"]
                    )
                    altered["creation_request"]["confirmation"]["order_fingerprint"] = (
                        OrderConfirmation.fingerprint_for(changed)
                    )
                from wasel_core.domain.lookup import CompanyOrderLookupRequest

                data["input_fingerprint"] = CompanyOrderLookupRequest.model_validate(
                    altered
                ).fingerprint()
            return data

    outcome = reconcile(database, Invalid(company), uncertain.execution.key)
    assert outcome.status == "invalid_company_data" and outcome.company_order_number is None
    assert outcome.result.matches_request(outcome.execution.lookup_request)
    assert case(database, uncertain.execution.key).case.submission_status == "unknown"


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
def test_uncertain_claim_never_calls_dependencies(
    uncertain, database, company, monkeypatch, committed
):
    probe = Probe(company)
    with monkeypatch.context() as patch:
        install_commit_loss(patch, statement="INSERT INTO reconciliations", committed=committed)
        with pytest.raises(UnknownCommit):
            reconcile(database, probe, uncertain.execution.key)
    assert probe.accounts == probe.lookups == 0
    saved = SQLiteReconciliations(database).load(uncertain.execution.key)
    assert (saved is not None) == committed
    if committed:
        assert reconcile(database, probe, uncertain.execution.key).status == "unfinished"
        assert probe.accounts == probe.lookups == 0


@pytest.mark.parametrize("committed", [False, True])
def test_uncertain_lookup_preparation_never_dispatches(
    uncertain, database, company, monkeypatch, committed
):
    probe = Probe(company)
    with monkeypatch.context() as patch:
        install_commit_loss(patch, statement="UPDATE reconciliations", committed=committed)
        outcome = reconcile(database, probe, uncertain.execution.key)
    assert outcome.persistence == "unconfirmed" and probe.accounts == 1 and probe.lookups == 0
    assert "no lookup dispatched" in outcome.warning
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    assert reconcile(reopened, probe, uncertain.execution.key).status == "unfinished"
    assert probe.accounts == 1 and probe.lookups == 0


@pytest.mark.parametrize("committed", [False, True])
def test_found_number_survives_result_commit_loss(
    uncertain, database, company, monkeypatch, committed
):
    class LostOnResult(Probe):
        async def lookup_order(self, request):
            result = await super().lookup_order(request)
            install_commit_loss(
                monkeypatch, statement="UPDATE reconciliations", committed=committed
            )
            return result

    probe = LostOnResult(company)
    result = reconcile(database, probe, uncertain.execution.key)
    assert result.status == "found" and result.company_order_number.startswith("SIM-")
    assert result.persistence == "unconfirmed" and result.case_application == "unconfirmed"
    assert result.uncertainty_remaining and "no creation or lookup replay" in result.warning
    monkeypatch.undo()
    again = reconcile(
        SQLiteDatabase(database.path, dataset="synthetic"), probe, uncertain.execution.key
    )
    assert again.status == ("found" if committed else "unfinished") and probe.lookups == 1
    assert case(database, uncertain.execution.key).case.submission_status == (
        "accepted" if committed else "unknown"
    )


def test_case_revision_conflict_saves_number_without_overwriting(uncertain, database, company):
    key = uncertain.execution.key

    class Conflict(Probe):
        async def lookup_order(self, request):
            stored = (
                await SQLiteCaseStorage(database).load_case(OrderCaseKey(**key.model_dump()))
            ).stored
            replacement = stored.case.model_validate(
                stored.case.model_dump() | {"updated_at": utc_now()}
            )
            report = await SQLiteCaseStorage(database).replace_case(
                OrderCaseReplacement(
                    case=replacement,
                    expected_revision=stored.revision,
                )
            )
            assert report.status == "saved"
            self.competing = report.stored
            return await super().lookup_order(request)

    probe = Conflict(company)
    result = reconcile(database, probe, key)
    assert result.status == "found" and result.case_application == "revision_conflict"
    assert result.company_order_number and result.persistence == "confirmed" and result.warning
    assert result.uncertainty_remaining and case(database, key) == probe.competing
    assert (
        SQLiteReconciliations(database).load(key).result.company_order_number
        == result.company_order_number
    )
    assert reconcile(database, probe, key) == result and probe.lookups == 1


def test_lock_before_claim_has_no_external_calls(uncertain, database, company):
    bounded = SQLiteDatabase(database.path, dataset="synthetic", timeout_seconds=0.01)
    probe = Probe(company)
    with database.transaction(write=True):
        with pytest.raises(MemoryUnavailable):
            reconcile(bounded, probe, uncertain.execution.key)
    assert probe.accounts == probe.lookups == 0


def test_missing_attempt_evidence_and_corruption_are_not_absence(uncertain, database, company):
    with database.transaction(write=True) as con:
        con.execute("DELETE FROM attempts WHERE kind='result'")
    probe = Probe(company)
    with pytest.raises(InvalidMemory, match="attempt evidence"):
        reconcile(database, probe, uncertain.execution.key)
    assert probe.accounts == probe.lookups == 0


def test_v4_upgrade_preserves_full_creation_evidence(uncertain, database, tmp_path, company):
    # Downgrade only this test copy to the exact pre-increment table inventory.
    path = tmp_path / "old-v4.sqlite3"
    with sqlite3.connect(database.path) as source, sqlite3.connect(path) as old:
        source.backup(old)
        for table in (
            "company_connection_state",
            "frinzo_events",
            "frinzo_sends",
            "frinzo_apologies",
            "company_feed_gaps",
            "company_feed_events",
            "company_feed_positions",
            "turn_failures",
            "operations_actions",
            "staff_inbound",
            "staff_messages",
            "channel_sent",
            "jobs",
            "topic_pending",
            "topic_results",
            "order_history",
            "topic_order_state",
            "topic_drafts",
            "topic_held",
            "topic_inbound",
            "topic_messages",
            "topic_people",
            "topics",
            "coordination_triggers",
            "coordination_reply_holds",
            "coordination_causes",
            "coordination_evidence",
            "coordination_commitments",
            "coordination_trace",
            "coordination_proposals",
            "coordination_deadlines",
            "coordination_claims",
            "coordination_message_cases",
            "coordination_messages",
            "coordination_participants",
            "coordination_threads",
            "coordination_cases",
            "pickup_requests",
            "reconciliations",
        ):
            old.execute(f"DROP TABLE {table}")
        old.execute("PRAGMA user_version=4")
    with pytest.raises(InvalidMemory, match="upgrade"):
        SQLiteDatabase(path, dataset="synthetic")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    reopened = SQLiteDatabase(path, dataset="synthetic")
    assert history(reopened) == history(database)
    assert reconcile(reopened, Probe(company), uncertain.execution.key).status == "found"


@pytest.mark.parametrize("stage", ["account", "lookup"])
def test_hard_process_exit_never_replays(uncertain, database, company, stage):
    code = """
import asyncio, os, sys
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.domain.order_review import ReviewKey
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.reconciliation import OrderReconciler
from wasel_runtime.settings import RuntimeSettings
from wasel_runtime.simulator.company import SimulatedCompany
from pathlib import Path
company = SimulatedCompany(RuntimeSettings.model_validate_json(sys.argv[2]))
class Stop:
    async def resolve_account_context(self, request):
        if sys.argv[4] == "account": os._exit(71)
        return await company.resolve_account_context(request)
    async def lookup_order(self, request):
        await company.lookup_order(request)
        os._exit(72)
db = SQLiteDatabase(Path(sys.argv[1]), dataset="synthetic")
key = ReviewKey.model_validate_json(sys.argv[3])
actor = AccountContextRequest(actor_reference="fixture-merchant-sender",
    source_channel="whatsapp", merchant_id=key.merchant_id)
asyncio.run(OrderReconciler(SQLiteReconciliations(db), Stop(), Stop()).reconcile(key, actor))
"""
    env = os.environ | {"PYTHONPATH": str(Path("src").resolve())}
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(database.path),
            company.settings.model_dump_json(),
            uncertain.execution.key.model_dump_json(),
            stage,
        ],
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == (71 if stage == "account" else 72), result.stderr.decode()
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    saved = SQLiteReconciliations(reopened).load(uncertain.execution.key)
    assert saved.interrupted_at is None and saved.result is None
    assert (saved.lookup_request is not None) == (stage == "lookup")
    probe = Probe(company)
    assert reconcile(reopened, probe, uncertain.execution.key).status == "unfinished"
    assert probe.accounts == probe.lookups == 0


@pytest.mark.parametrize("stage", ["claim", "account", "result", "interrupted"])
def test_atomic_audit_rollback_preserves_found_observation(uncertain, database, company, stage):
    with database.transaction(write=True) as con:
        action = "claimed" if stage == "claim" else stage
        con.execute(
            "CREATE TRIGGER fail_reconciliation_audit BEFORE INSERT ON audit "
            f"WHEN json_extract(NEW.payload,'$.action')='reconciliation.{action}' "
            "BEGIN SELECT RAISE(ABORT,'synthetic rollback'); END"
        )

    class Interrupted(Probe):
        async def lookup_order(self, request):
            result = await super().lookup_order(request)
            if stage == "interrupted":
                raise asyncio.CancelledError()
            return result

    probe = Interrupted(company)
    if stage == "claim":
        from wasel_core.memory.database import MemoryConflict

        with pytest.raises(MemoryConflict):
            reconcile(database, probe, uncertain.execution.key)
        assert SQLiteReconciliations(database).load(uncertain.execution.key) is None
    elif stage == "interrupted":
        with pytest.raises(asyncio.CancelledError):
            reconcile(database, probe, uncertain.execution.key)
        saved = SQLiteReconciliations(database).load(uncertain.execution.key)
        assert saved.interrupted_at is None and saved.result is None
    else:
        outcome = reconcile(database, probe, uncertain.execution.key)
        assert outcome.persistence == "unconfirmed"
        if stage == "result":
            assert outcome.status == "found" and outcome.company_order_number
        else:
            assert probe.lookups == 0
        assert SQLiteReconciliations(database).load(uncertain.execution.key).result is None
    assert case(database, uncertain.execution.key).case.submission_status == "unknown"


@pytest.mark.parametrize("stage", ["account", "lookup"])
@pytest.mark.parametrize(
    "kind,status",
    [
        ("transport", "temporarily_unavailable"),
        ("invalid", "invalid_company_data"),
    ],
)
def test_http_failures_call_target_once(
    uncertain, database, simulator_url, monkeypatch, stage, kind, status
):
    from urllib.error import URLError

    original = SimulatorHTTPClient._call
    calls = []
    target = "/v1/accounts/resolve" if stage == "account" else "/v1/orders/lookup"

    def failure(self, path, request, record_type):
        calls.append(path)
        if path == target:
            raise (
                URLError("synthetic outage")
                if kind == "transport"
                else InvalidSimulatorResponse("bad")
            )
        return original(self, path, request, record_type)

    monkeypatch.setattr(SimulatorHTTPClient, "_call", failure)
    probe = Probe(SimulatorHTTPClient(simulator_url, read_retry_limit=0))
    outcome = reconcile(database, probe, uncertain.execution.key)
    assert outcome.status == status and outcome.uncertainty_remaining
    assert calls.count(target) == 1
    if stage == "account":
        assert probe.lookups == 0
    assert reconcile(database, probe, uncertain.execution.key) == outcome
    assert calls.count(target) == 1


def test_actual_http_sends_exact_frozen_lookup(uncertain, database, simulator_url, monkeypatch):
    original = SimulatorHTTPClient._call
    sent = []

    def record(self, path, request, record_type):
        if path == "/v1/orders/lookup":
            sent.append(request.model_dump_json())
        return original(self, path, request, record_type)

    monkeypatch.setattr(SimulatorHTTPClient, "_call", record)
    probe = Probe(SimulatorHTTPClient(simulator_url))
    outcome = reconcile(database, probe, uncertain.execution.key, identity("fixture-staff-sender"))
    assert outcome.status == "found" and probe.lookups == 1
    assert sent == [outcome.execution.lookup_request.model_dump_json()]
    assert outcome.execution.lookup_request.account_context.actor_id == "fixture-staff-actor"
    assert (
        outcome.execution.lookup_request.creation_request.account_context.actor_id
        == "fixture-merchant-actor"
    )


@pytest.mark.parametrize("change", ["merchant", "old", "future", "malformed", "selection"])
def test_unusable_account_context_never_dispatches_lookup(uncertain, database, company, change):
    class Invalid(Probe):
        async def resolve_account_context(self, request):
            result = await super().resolve_account_context(request)
            data = result.model_dump(mode="json")
            if change == "merchant":
                data["context"]["merchant_id"] = "another-merchant"
            elif change == "old":
                data["context"] = uncertain.execution.journal.request.account_context.model_dump(
                    mode="json"
                )
            elif change == "future":
                data["context"]["checked_at"] = utc_now() + timedelta(hours=1)
            elif change == "malformed":
                return {}
            else:
                data = {
                    "status": "merchant_selection_required",
                    "merchants": [
                        {"merchant_id": "one", "display_name": "One"},
                        {"merchant_id": "two", "display_name": "Two"},
                    ],
                }
            return data

    probe = Invalid(company)
    outcome = reconcile(database, probe, uncertain.execution.key)
    assert outcome.status == "invalid_company_data" and probe.lookups == 0
    assert outcome.execution.lookup_request is None


def test_lookup_future_evaluation_is_invalid(uncertain, database, company):
    class Future(Probe):
        async def lookup_order(self, request):
            result = await super().lookup_order(request)
            return result.model_dump() | {"evaluated_at": utc_now() + timedelta(hours=1)}

    result = reconcile(database, Future(company), uncertain.execution.key)
    assert result.status == "invalid_company_data" and result.company_order_number is None


def test_case_changed_before_claim_refuses_and_scope_does_not_leak(uncertain, database, company):
    key = uncertain.execution.key
    foreign = key.model_copy(update={"merchant_id": "other-merchant"})
    probe = Probe(company)
    with pytest.raises(ReconciliationRefused, match="submission_not_found"):
        reconcile(
            database,
            probe,
            foreign,
            identity().model_copy(update={"merchant_id": "other-merchant"}),
        )
    assert SQLiteReconciliations(database).load(foreign) is None
    with pytest.raises(ValueError, match="exact selected merchant"):
        reconcile(
            database, probe, key, identity().model_copy(update={"merchant_id": "other-merchant"})
        )
    stored = case(database, key)
    replacement = stored.case.model_validate(stored.case.model_dump() | {"submission": None})
    run(
        SQLiteCaseStorage(database).replace_case(
            OrderCaseReplacement(case=replacement, expected_revision=stored.revision)
        )
    )
    with pytest.raises(ReconciliationRefused, match="case_changed"):
        reconcile(database, probe, key)
    assert probe.accounts == probe.lookups == 0


def test_corrupt_saved_lookup_is_not_absent_or_replayed(uncertain, database, company):
    probe = Probe(company)
    reconcile(database, probe, uncertain.execution.key)
    with database.transaction(write=True) as con:
        con.execute("UPDATE reconciliations SET payload='{}'")
    with pytest.raises(InvalidMemory):
        reconcile(database, probe, uncertain.execution.key)
    assert probe.lookups == 1


@pytest.mark.parametrize(
    "scenario,status,calls",
    [
        ("found", "found", 1),
        ("not_created", "not_created", 1),
        ("inconclusive", "inconclusive", 1),
        ("denied", "access_denied", 0),
        ("unavailable", "temporarily_unavailable", 1),
        ("invalid_data", "invalid_company_data", 1),
    ],
)
def test_runnable_loopback_demonstration(scenario, status, calls):
    request = OrderCheckRequest.model_validate_json(
        Path("examples/order-checking/request.json").read_text()
    )
    report = GeoResolution.model_validate_json(
        Path("examples/order-checking/unresolved.json").read_text()
    )
    output = demonstrate(
        request, report, load_settings(Path("examples/simulator.toml")), scenario=scenario
    )
    assert output["status"] == output["restart_status"] == status
    assert output["lookup_calls"] == calls and output["same_saved_reconciliation"]
    assert output["original_creation_unchanged"] and output["creation_status"] == "unknown"
    assert output["case_status"] == ("accepted" if status == "found" else "unknown")
    assert bool(output["company_order_number"]) == (status == "found")


def test_demo_command_and_invalid_input(capsys, tmp_path):
    argv = [
        "--settings",
        "examples/simulator.toml",
        "--request",
        "examples/order-checking/request.json",
        "--geography-report",
        "examples/order-checking/unresolved.json",
    ]
    assert main(argv) == 0 and json.loads(capsys.readouterr().out)["status"] == "found"
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    argv[3] = str(bad)
    assert main(argv) == 2 and "error" in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("committed", [False, True])
def test_creation_acceptance_save_failure_does_not_bypass_eligibility(
    ready, database, company, monkeypatch, committed
):
    with monkeypatch.context() as patch:
        install_commit_loss(patch, statement="UPDATE submission_executions", committed=committed)
        original = submit(database, company, ready.key, "normal")
    assert original.status == "accepted" and original.result.company_order_number
    assert original.persistence == "unconfirmed"
    probe = Probe(company)
    with pytest.raises(ReconciliationRefused, match="saved_unknown_required"):
        reconcile(database, probe, ready.key)
    assert probe.accounts == probe.lookups == 0
    assert (
        original.result.company_order_number
    )  # Still available to the caller for future recovery.


def test_missing_submission_never_starts_investigation(ready, database, company):
    probe = Probe(company)
    with pytest.raises(ReconciliationRefused, match="submission_not_found"):
        reconcile(database, probe, ready.key)
    assert probe.accounts == probe.lookups == 0


def test_existing_claim_keeps_its_original_lookup_actor(uncertain, database, company):
    probe = Probe(company)
    original = reconcile(database, probe, uncertain.execution.key)
    repeated = reconcile(database, probe, uncertain.execution.key, identity("fixture-staff-sender"))
    assert repeated == original and probe.accounts == probe.lookups == 1
    assert repeated.execution.account_request.actor_reference == "fixture-merchant-sender"
    assert submit(database, company, uncertain.execution.key, "unprotected").status == "unknown"
    with company.state.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
