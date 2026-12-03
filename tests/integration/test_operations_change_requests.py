"""AM8: offline storage and operations-page checks for merchant change requests."""

import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_service import world  # noqa: F401 (fixture)

from wasel_core.memory.change_requests import record_change_request
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import MemoryConflict
from wasel_runtime.http import create_app
from wasel_runtime.operations import Operations

AT = datetime(2026, 11, 23, 9, tzinfo=UTC)
WORDS = "  Please send this to Sassine & call first.\nالعنوان الجديد <Sassine>  "


def record(database, **overrides):
    fields = {
        "order_number": "SIM-4012",
        "status": "Picked Up",
        "merchant_words": WORDS,
        "merchant_id": "fixture-merchant",
        "requested_at": AT,
    }
    return record_change_request(database, **(fields | overrides))


def test_request_is_saved_on_an_upgraded_database_and_replay_does_not_duplicate_it(tmp_path):
    path = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=33)
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    database = SQLiteDatabase(path, dataset="synthetic")
    request_id = uuid4()

    saved = record(database, request_id=request_id, status=None)
    assert record(database, request_id=request_id, status=None) == saved
    with pytest.raises(MemoryConflict):
        record(database, request_id=request_id, status="Different status")
    assert record(database, status=None) != saved

    with SQLiteDatabase(path, dataset="synthetic").transaction() as con:
        rows = con.execute("SELECT * FROM change_requests ORDER BY id").fetchall()
    assert len(rows) == 2
    assert all(row["status"] is None and row["merchant_words"] == WORDS for row in rows)


def test_staff_closes_request_from_the_page_and_needs_you_count_falls(world):  # noqa: F811
    service = world.service
    request_id = record(service.database)
    app = create_app(service, secret="invented-test-secret-0001", manage=False)
    local = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 50000))

    home = local.get("/operations?needs_you=true").text
    assert "/operations/system#change-requests'>Change requests</a>" in home
    assert "1 waiting" in home
    needs_you = home.split("data-count='Needs you'>", 1)[1].split("</li>", 1)[0]
    assert "<span class='n' data-value='1'>1</span>" in needs_you
    assert local.get("/operations/pulse").json()["counts"]["needs_you"] == 1
    state = local.get("/operations/state").json()
    assert state["waiting_for_team"] == []
    assert state["change_requests"] == [
        {
            "id": request_id,
            "order_number": "SIM-4012",
            "status": "Picked Up",
            "merchant_id": "fixture-merchant",
            "merchant_words": WORDS,
            "requested_at": AT.isoformat(timespec="microseconds"),
        }
    ]

    page = local.get("/operations/system#change-requests").text
    assert "Turns to retry" not in page
    assert "SIM-4012" in page and "Picked Up" in page and "fixture-merchant" in page
    assert "23 Nov 11:00" in page
    assert "Monday 23 November 2026, 11:00:00 Beirut" in page
    assert "datetime='2026-11-23T09:00:00+00:00'" in page
    assert (
        "  Please send this to Sassine &amp; call first.\nالعنوان الجديد &lt;Sassine&gt;  " in page
    )
    form = next(form for form in re.findall(r"<form.*?</form>", page) if "<button>Done" in form)
    data = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form))

    world.now = AT + timedelta(minutes=5)
    done = local.post("/operations/actions", data=data | {"actor": "  Layla   Haddad  "})
    assert done.status_code == 200
    assert "Change request closed." in done.text
    assert "No open change requests." in done.text and "SIM-4012" not in done.text
    repeat = local.post("/operations/actions", data=data | {"actor": "Another Staff"})
    assert "already recorded" in repeat.text
    stale = local.post(
        "/operations/actions", data=data | {"actor": "Another Staff", "action_id": "stale-form"}
    )
    assert "already closed" in stale.text
    assert local.get("/operations/pulse").json()["counts"]["needs_you"] == 0
    assert "Change requests (1)" not in local.get("/operations").text
    assert local.get("/operations/state").json()["change_requests"] == []

    with SQLiteDatabase(service.database.path, dataset="synthetic").transaction() as con:
        row = con.execute("SELECT * FROM change_requests WHERE id=?", (request_id,)).fetchone()
    assert row["closed_by"] == "Layla Haddad"
    assert AT + timedelta(minutes=5) <= datetime.fromisoformat(row["closed_at"]) <= world.now
    assert row["merchant_words"] == WORDS
    assert world.sent() == []
    assert (world.model.proposals, world.model.audits, world.model.replies) == (0, 0, 0)
    assert Operations(service).view()["open_cases"] == []
