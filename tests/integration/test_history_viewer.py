"""Offline synthetic viewer: exact evidence, honest outcomes and read-only boundaries."""

import hashlib
import sqlite3
from http.client import HTTPConnection
from threading import Thread
from uuid import uuid4

import pytest
from test_intake_submission import connected as connected_fixture
from test_intake_submission import flow as flow_fixture
from test_order_history import corrected
from test_order_reconciliation import identity
from test_single_order_intake import apply, approve, ready, run

from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory, MemoryNotFound, MemoryUnavailable
from wasel_core.memory.history_view import HistoryView
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.reconciliation import OrderReconciler
from wasel_runtime.history_page import evidence_events, page
from wasel_runtime.order_history_viewer import HistoryServer, main

connected = connected_fixture
flow = flow_fixture


def reader(database, merchant="fixture-merchant"):
    return HistoryView(database.path, merchant, dataset="synthetic")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_exact_evidence_and_scoped_selection_without_database_writes(connected, database):
    original, latest = corrected(connected)
    approve(connected)
    before = digest(database.path)
    orders, item = reader(database).read(connected.key.draft_id)
    assert len(orders) == 1
    rendered = page("fixture-merchant", orders, item)
    assert "Synthetic Customer" in rendered and "Revised Customer" in rendered
    assert "Previous value" in rendered and "Accepted value" in rendered
    assert original.summary.text in rendered and latest.summary.text in rendered
    assert "proceed" in rendered and "Supporting merchant message" in rendered
    assert "UTC" in rendered and "Matching archived approval" in rendered
    assert item["company_order_number"] in rendered
    assert item["submission_history_reference"] == item["histories"][0].reference
    assert "Exact creation request and translated parameters" in rendered
    assert [a.kind for a in item["attempts"]] == ["prepared", "dispatch_started", "result"]
    assert reader(database).read(query="Revised")[0]
    assert reader(database).read(query=item["company_order_number"])[0]
    assert reader(database).read(query="no such customer")[0] == []
    assert reader(database, "other").read()[0] == []
    with pytest.raises(MemoryNotFound):
        reader(database, "other").read(connected.key.draft_id)
    assert digest(database.path) == before
    connected.submitter.creation.execute_prepared.assert_awaited_once()


def test_drafts_excluded_but_confirmation_before_handoff_included(connected, database):
    ready(connected)
    assert reader(database).read()[0] == []
    connected.confirmed_handler = lambda *_args: None
    approve(connected)
    orders, item = reader(database).read(connected.key.draft_id)
    assert len(orders) == 1
    rendered = page("fixture-merchant", orders, item)
    assert "No submission evidence" in rendered
    assert "does not prove submission, success or failure" in rendered
    connected.submitter.creation.execute_prepared.assert_not_awaited()


@pytest.mark.parametrize(
    "scenario,status",
    [
        ("rejected", "rejected"),
        ("definite_failure", "failed"),
        ("lost_reply", "unknown"),
    ],
)
def test_saved_initial_outcome_is_presented_honestly(
    connected, database, company, scenario, status
):
    connected.submitter.creation.company = company.for_scenario(scenario)
    ready(connected)
    approve(connected)
    orders, item = reader(database).read(connected.key.draft_id)
    assert "Initial submission: " + status in page("fixture-merchant", orders, item)
    assert item["submission"].result.submission.status == status


def test_later_found_does_not_overwrite_initial_unknown(connected, database, company):
    connected.submitter.creation.company = company.for_scenario("lost_reply")
    ready(connected)
    approve(connected)
    outcome = run(
        OrderReconciler(SQLiteReconciliations(database), company, company).reconcile(
            connected.key,
            identity(),
        )
    )
    assert outcome.status == "found"
    before = digest(database.path)
    orders, item = reader(database).read(connected.key.draft_id)
    rendered = page("fixture-merchant", orders, item)
    assert "Initial submission: unknown" in rendered and "Later reconciliation · found" in rendered
    assert "Later reconciliation: found" in rendered
    assert "Application to local case: applied" in rendered
    assert item["company_order_number"] == outcome.company_order_number
    assert "CompanyOrderLookupRequest(" not in rendered  # structured JSON, not repr
    assert digest(database.path) == before


def test_legacy_archive_and_missing_archive_are_distinct(connected, database):
    corrected(connected)
    saved = connected.save()
    saved.pop("summary_history")
    saved.pop("history_complete")
    for entry in saved["intake"]["state"]["trace"]:
        entry.pop("applied_at", None)
    connected.load(saved)
    approve(connected)
    orders, item = reader(database).read(connected.key.draft_id)
    rendered = page("fixture-merchant", orders, item)
    assert "Incomplete legacy history" in rendered and "Unknown time" in rendered
    # Emulate an order confirmed before CH1: preserve existing review/submission evidence.
    with database.transaction(write=True) as con:
        con.execute("DELETE FROM order_history")
    orders, item = reader(database).read(connected.key.draft_id)
    assert len(orders) == 1
    rendered = page("fixture-merchant", orders, item)
    assert "Confirmation archive unavailable" in rendered
    assert "Matching confirmation archive unavailable" in rendered
    assert "Initial submission: accepted" in rendered
    assert "Exact recorded summary" not in rendered


def test_confirmation_snapshots_do_not_duplicate_events(flow, database):
    from wasel_core.memory.order_history import SQLiteOrderHistory

    flow.history_store = SQLiteOrderHistory(database)
    ready(flow)
    approve(flow)
    apply(
        flow,
        text="Correct the customer name to Revised Customer.",
        changes=[("customer_name", "Revised Customer", "correction")],
    )
    approve(flow)
    _, item = reader(database).read(flow.key.draft_id)
    events = evidence_events(item)
    assert len(item["histories"]) == 2
    names = [e for e in events if e[1] == "Field changed · customer name"]
    assert len(names) == 2  # initial value and correction, each once
    assert len([e for e in events if e[1] == "Merchant approval"]) == 2
    assert len([e for e in events if e[1] == "Order summary recorded"]) == 2
    times = [e[0] for e in events if e[0] is not None]
    assert times == sorted(times)


def test_unknown_order_and_database_requirements(database, tmp_path):
    with pytest.raises(MemoryNotFound):
        reader(database).read(uuid4())
    with pytest.raises(ValueError):
        HistoryView(database.path, "merchant", dataset="real")
    with pytest.raises(ValueError):
        reader(database, " ")
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(MemoryUnavailable, match="unavailable"):
        HistoryView(missing, "merchant", dataset="synthetic")
    assert not missing.exists()
    old = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(old, dataset="synthetic", version=16)
    before = digest(old)
    with pytest.raises(InvalidMemory, match="explicit upgrade"):
        HistoryView(old, "merchant", dataset="synthetic")
    assert digest(old) == before
    with reader(database).snapshot() as snapshot:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            snapshot.connection.execute("DELETE FROM cases")
        with pytest.raises(ValueError, match="read-only"):
            with snapshot.transaction(write=True):
                pass


@pytest.fixture
def viewer(database):
    server = HistoryServer(reader(database))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


def request(server, path="/", method="GET", headers=None):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode()
    finally:
        connection.close()


def test_http_boundaries_headers_and_escaped_text(connected, database, viewer):
    ready(connected)
    approve(connected)
    before = digest(database.path)
    status, headers, rendered = request(viewer, "/?order=" + str(connected.key.draft_id))
    assert status == 200 and "Evidence timeline" in rendered
    assert headers["Cache-Control"] == "no-store"
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "Access-Control-Allow-Origin" not in headers
    assert request(viewer, headers={"Host": "attacker.example"})[0] == 403
    assert request(viewer, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert request(viewer, headers={"Origin": "https://attacker.example"})[0] == 403
    assert request(viewer, "/?merchant=other")[0] == 400
    assert request(viewer, "/?order=bad")[0] == 400
    assert request(viewer, "/?order=" + str(uuid4()))[0] == 404
    assert request(viewer, "/?q=one&q=two")[0] == 400
    assert request(viewer, "/?q=" + "a" * 201)[0] == 400
    assert request(viewer, "/api/retry")[0] == 404
    assert request(viewer, "/style.css")[0] == 200
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert request(viewer, method=method)[0] == 405
    rendered = page("<script>alert(1)</script>", query='"><img src=x onerror=alert(1)>')
    assert "<script>" not in rendered and "<img" not in rendered
    assert "&lt;script&gt;" in rendered
    assert digest(database.path) == before


def test_invalid_stored_evidence_is_error_not_empty_or_success(connected, database, viewer):
    ready(connected)
    approve(connected)
    with database.transaction(write=True) as con:
        con.execute("DROP TRIGGER order_history_no_update")
        con.execute("UPDATE order_history SET payload='{}'")
    status, _, rendered = request(viewer)
    assert status == 503
    assert "could not be read or validated" in rendered
    assert "Synthetic Customer" not in rendered


def test_cli_refuses_missing_database_without_creating_it(tmp_path, capsys):
    missing = tmp_path / "not-created.sqlite3"
    with pytest.raises(SystemExit) as error:
        main(
            ["--database", str(missing), "--merchant", "fixture-merchant", "--dataset", "synthetic"]
        )
    assert error.value.code == 2 and not missing.exists()
    assert "Cannot open viewer" in capsys.readouterr().err


def test_archived_merchant_text_is_escaped(flow, database):
    from wasel_core.memory.order_history import SQLiteOrderHistory

    flow.history_store = SQLiteOrderHistory(database)
    ready(flow)
    unsafe = '<script>alert("invented")</script>'
    apply(
        flow, text="Customer name is " + unsafe, changes=[("customer_name", unsafe, "correction")]
    )
    approve(flow)
    orders, item = reader(database).read(flow.key.draft_id)
    rendered = page("fixture-merchant", orders, item)
    assert "<script>" not in rendered and "&lt;script&gt;" in rendered
    assert item["histories"][0].summaries[-1].order.customer_name == unsafe


def test_legacy_case_only_is_selectable_without_fabricating_archived_text(connected, database):
    ready(connected)
    approve(connected)
    with database.transaction(write=True) as con:
        con.execute("DELETE FROM order_history")
        con.execute("DELETE FROM submission_executions")
        con.execute("DELETE FROM order_reviews")
    orders, item = reader(database).read(connected.key.draft_id)
    assert len(orders) == 1 and item["company_order_number"]
    rendered = page("fixture-merchant", orders, item)
    assert "Confirmation archive unavailable" in rendered
    assert "Submission evidence unavailable" in rendered
    assert "Merchant approval" not in rendered


def test_inconsistent_attempt_is_not_presented_as_valid_evidence(connected, database):
    import json

    ready(connected)
    approve(connected)
    with database.transaction(write=True) as con:
        row = con.execute("SELECT event_id,payload FROM attempts LIMIT 1").fetchone()
        payload = json.loads(row["payload"])
        payload["attempt_id"] = str(uuid4())
        con.execute("DROP TRIGGER attempt_no_update")
        con.execute(
            "UPDATE attempts SET payload=? WHERE event_id=?", (json.dumps(payload), row["event_id"])
        )
    with pytest.raises(InvalidMemory, match="attempt evidence mismatch"):
        reader(database).read(connected.key.draft_id)


def test_snapshot_keeps_a_consistent_read_during_concurrent_commit(database):
    # WAL permits a writer while a read transaction keeps its earlier snapshot.
    with sqlite3.connect(database.path) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    view = reader(database)
    with view.snapshot() as snapshot:
        assert snapshot.connection.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0
        with database.transaction(write=True) as connection:
            connection.execute(
                "INSERT INTO audit VALUES (NULL,'invented-event','fixture-merchant','{}')"
            )
        assert snapshot.connection.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0
    with view.snapshot() as snapshot:
        assert snapshot.connection.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 1
