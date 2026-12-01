"""SV5 operations view (P7): stopped states are listed with their reason, and each safe
action applies once and is recorded. Scripted model answers, the local simulator, recorded
messaging and real SQLite; no model or provider calls."""

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_service import DETAILS, MERCHANT, world  # noqa: F401  (fixture)

from wasel_core.conversation.topics import TopicKind, person_key
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.messaging import MessageRecipient, TextMessage
from wasel_core.memory.database import SCHEMA_VERSION, SQLiteDatabase
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.submission import OrderSubmitter
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.http import create_app
from wasel_runtime.operations import Operations
from wasel_runtime.simulator.submission import PreparedSimulatorCreation


class Crash(BaseException):
    """The process dies in the middle of a send (not an ordinary error)."""


def confirm(world, scenario="normal"):  # noqa: F811
    service = world.service
    if scenario != "normal":
        company = PreparedSimulatorCreation(world.company.for_scenario(scenario))
        service.jobs.submitter = OrderSubmitter(SQLiteSubmissions(service.database), company)
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    world.say("That is all.")
    world.say("Yes")
    return service.jobs.jobs()[0]["id"]


@pytest.fixture
def ops(world):  # noqa: F811
    operations = Operations(world.service)

    def act(action, target, actor="Fixture Staff", action_id=None):
        return operations.act(
            action_id=action_id or str(uuid4()), actor=actor, action=action, target=target
        )

    operations.do = act
    operations.job = lambda: world.service.jobs.jobs()[0]
    operations.state = lambda job_id: world.service.runtime.result_state(job_id)
    return operations


def fail_sends(world, error):  # noqa: F811
    messaging = world.service.door.messaging
    original = messaging.send_text
    messaging.send_text = AsyncMock(side_effect=error)
    return lambda: setattr(messaging, "send_text", original)


def test_nothing_stuck_shows_empty_lists(world, ops):  # noqa: F811
    view = ops.view()
    assert view["stopped_jobs"] == view["failed_bursts"] == view["held_coordination"] == []
    assert view["held_by_staff"] == [] and view["actions"] == []
    assert view["spending"][0] == {
        "model": "order chat",
        "calls": 0,
        "reported_usd": "0",
        "unknown_cost_calls": 0,
        "reserved_usd": None,
    }


def test_unconfirmed_result_is_resent_once_and_the_job_finishes(world, ops):  # noqa: F811
    job_id = confirm(world)
    restore = fail_sends(world, OSError("send interrupted"))
    world.service.work_once()
    restore()
    [stopped] = ops.view()["stopped_jobs"]
    assert stopped["reason"] == "delivery_unconfirmed" and ops.state(job_id) == "pending"
    assert stopped["actions"] == ["resend", "mark_told"]
    assert "Order number" in stopped["message"]
    sent = len(world.sent())
    action_id = str(uuid4())
    assert ops.do("resend", job_id, action_id=action_id)["result"] == "done"
    assert len(world.sent()) == sent + 1 and "Order number" in world.sent()[-1]
    assert ops.job()["phase"] == "done" and ops.state(job_id) == "created"
    # The same form submitted again changes nothing; another resend is refused.
    assert ops.do("resend", job_id, action_id=action_id) == {"result": "done", "repeated": True}
    assert ops.do("resend", job_id)["result"].startswith("refused")
    assert len(world.sent()) == sent + 1 and ops.view()["stopped_jobs"] == []
    actions = ops.view()["actions"]
    assert [a["action"] for a in actions] == ["resend", "resend"]
    assert actions[1]["actor"] == "Fixture Staff" and actions[1]["result"] == "done"


def test_after_the_one_resend_fails_only_mark_as_told_remains(world, ops):  # noqa: F811
    job_id = confirm(world)
    restore = fail_sends(world, OSError("send interrupted"))
    world.service.work_once()
    assert ops.do("resend", job_id)["result"] == "failed: OSError"
    restore()
    [stopped] = ops.view()["stopped_jobs"]
    assert stopped["reason"] == "delivery_unconfirmed" and stopped["actions"] == ["mark_told"]
    sent = len(world.sent())
    assert ops.do("mark_told", job_id)["result"] == "done"
    assert len(world.sent()) == sent  # nothing is sent
    assert ops.job()["phase"] == "done" and ops.state(job_id) == "created"
    world.service.work_once()
    assert len(world.sent()) == sent


def test_a_send_cut_off_by_a_crash_is_listed_and_can_be_resent(world, ops):  # noqa: F811
    job_id = confirm(world)
    restore = fail_sends(world, Crash())
    with pytest.raises(Crash):
        world.service.work_once()
    restore()
    assert ops.job()["phase"] == "notification_claimed"
    [stopped] = ops.view()["stopped_jobs"]
    assert stopped["reason"] == "stopped_while_sending"
    assert stopped["actions"] == ["resend", "mark_told"]
    assert ops.do("resend", job_id)["result"] == "done"
    assert ops.job()["phase"] == "done" and "Order number" in world.sent()[-1]


def test_unverified_outcome_is_recorded_after_a_manual_check(world, ops):  # noqa: F811
    job_id = confirm(world, "unavailable")
    world.service.work_once()
    world.now += timedelta(seconds=61)
    world.service.work_once()
    assert "needs a manual check" in world.sent()[-1]
    [stopped] = ops.view()["stopped_jobs"]
    assert stopped["reason"] == "outcome_unverified" and stopped["message"] is None
    assert stopped["actions"] == ["record_created", "record_not_created"]
    assert ops.state(job_id) == "unknown"
    assert ops.do("resend", job_id)["result"].startswith("refused")
    assert ops.do("record_not_created", job_id)["result"] == "done"
    assert world.sent()[-1] == (
        "New order\n\nWe checked your order: it was not created. "
        "You can start a new order from the menu."
    )
    assert ops.job()["phase"] == "done" and ops.state(job_id) == "not_created"
    sent = len(world.sent())
    assert ops.do("record_created", job_id)["result"].startswith("refused")
    world.service.work_once()
    assert len(world.sent()) == sent and ops.view()["stopped_jobs"] == []


def test_a_failed_manual_result_can_be_resent_once(world, ops):  # noqa: F811
    job_id = confirm(world, "unavailable")
    world.service.work_once()
    world.now += timedelta(seconds=61)
    world.service.work_once()
    restore = fail_sends(world, OSError("send interrupted"))
    assert ops.do("record_created", job_id)["result"] == "failed: OSError"
    restore()
    [stopped] = ops.view()["stopped_jobs"]
    assert stopped["reason"] == "delivery_unconfirmed"
    assert stopped["message"].startswith("We checked your order: it was created.")
    assert ops.do("resend", job_id)["result"] == "done"
    assert ops.state(job_id) == "created" and ops.job()["phase"] == "done"


def test_stops_without_a_safe_action_are_shown_with_their_reason(world, ops):  # noqa: F811
    job_id = confirm(world)
    world.service.jobs.set_phase(ops.job(), "blocked", reason="validation_blocked")
    [stopped] = ops.view()["stopped_jobs"]
    assert stopped["actions"] == [] and "has not been told" in stopped["explanation"]
    assert ops.do("mark_told", job_id)["result"].startswith("refused")
    assert ops.job()["phase"] == "blocked"


def test_pause_and_hand_back_are_recorded(world, ops):  # noqa: F811
    sender = MERCHANT.recipient_reference
    assert ops.do("pause", sender)["result"] == "done"
    [held] = ops.view()["held_by_staff"]
    assert held["person"] == f"whatsapp:{sender}" and held["kept_messages"] == 0
    assert ops.do("hand_back", sender)["result"] == "done"
    assert ops.view()["held_by_staff"] == []
    assert (
        ops.do("hand_back", sender)["result"] == "refused: this conversation is not held by staff"
    )
    assert [a["action"] for a in ops.view()["actions"]] == ["hand_back", "hand_back", "pause"]


def test_an_action_needs_a_name_and_a_known_kind(world, ops):  # noqa: F811
    with pytest.raises(ValueError, match="name"):
        ops.do("pause", "someone", actor="   ")
    with pytest.raises(ValueError, match="Unknown action"):
        ops.do("delete", "someone")
    assert ops.view()["actions"] == []


def test_held_coordination_failed_bursts_and_spending_are_listed(world, ops):  # noqa: F811
    service = world.service
    message = TextMessage(message_reference=uuid4(), recipient=MERCHANT, text="Case update")
    held_at = world.now
    service.memory.hold("held-1", message, held_at)
    world.send("hello")  # waits in a burst
    service.door.burst_errors[MERCHANT] = RuntimeError("burst failed")
    usage = service.settings.application_database.parent / "usage"
    UsageLedger.initialize(usage / "reservations.sqlite3", None)
    from wasel_runtime.intake_turn import IntakeUsage

    IntakeUsage(usage / "calls.sqlite3")
    with sqlite3.connect(usage / "calls.sqlite3") as db:
        db.executemany(
            "INSERT INTO attempts (status,reported) VALUES ('ok',?)", [("0.002",), (None,)]
        )
    view = ops.view()
    assert view["held_coordination"] == [
        {"person": f"whatsapp:{MERCHANT.recipient_reference}", "since": held_at.isoformat()}
        | {"text": "Case update"}
    ]
    assert view["failed_bursts"] == [
        {
            "person": f"whatsapp:{MERCHANT.recipient_reference}",
            "error": "RuntimeError",
            "waiting_messages": 1,
        }
    ]
    order = view["spending"][0]
    assert order["calls"] == 2 and order["unknown_cost_calls"] == 1
    assert Decimal(order["reported_usd"]) == Decimal("0.002") and order["reserved_usd"] == "0"


def test_page_is_for_this_machine_only_and_actions_need_its_token(world, ops):  # noqa: F811
    app = create_app(world.service, secret="invented-test-secret-0001", manage=False)
    local = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 50000))
    home = local.get("/operations")
    assert home.status_code == 200 and "Stopped jobs" not in home.text
    page = local.get("/operations/system")
    assert page.status_code == 200 and "Workers and timers" in page.text
    assert "Stopped jobs" not in page.text
    token = page.text.split('name="token" value="', 1)[1].split('"', 1)[0]
    assert local.get("/operations/state").json()["stopped_jobs"] == []

    remote = TestClient(app, base_url="http://127.0.0.1:8780", client=("192.0.2.7", 50000))
    assert remote.get("/operations").status_code == 403
    assert remote.get("/operations/system").status_code == 403
    rebound = TestClient(app, base_url="http://wasel.example", client=("127.0.0.1", 50000))
    assert rebound.get("/operations").status_code == 403

    form = {
        "action": "pause",
        "target": MERCHANT.recipient_reference,
        "actor": "Fixture Staff",
        "action_id": "a-1",
    }
    assert local.post("/operations/actions", data=form).status_code == 403  # no token
    foreign = local.post(
        "/operations/actions",
        data=form | {"token": token},
        headers={"Origin": "http://evil.example"},
    )
    assert foreign.status_code == 403 and world.service.memory.staff_holds() == ()
    done = local.post("/operations/actions", data=form | {"token": token}, follow_redirects=False)
    assert done.status_code == 303
    assert done.headers["location"].startswith("/operations/system?")
    assert "Pause+the+agent%3A+done" in done.headers["location"]
    assert len(world.service.memory.staff_holds()) == 1
    again = local.post("/operations/actions", data=form | {"token": token})
    assert "Pause the agent: done (already recorded)" in again.text
    assert len(ops.view()["actions"]) == 1
    nameless = local.post("/operations/actions", data=form | {"token": token, "actor": ""})
    assert nameless.status_code == 422


def test_operations_allows_configured_bridge_cidr_with_loopback_host_only(world):  # noqa: F811
    app = create_app(
        world.service,
        secret="invented-test-secret-0001",
        manage=False,
        operations_client_cidrs=("172.16.0.0/12",),
    )
    bridge = TestClient(app, base_url="http://127.0.0.1:8780", client=("172.17.0.1", 50000))
    assert bridge.get("/operations").status_code == 200
    assert bridge.get("/operations/state").status_code == 200

    rebound = TestClient(app, base_url="http://wasel.example", client=("172.17.0.1", 50000))
    assert rebound.get("/operations").status_code == 403

    external = TestClient(app, base_url="http://127.0.0.1:8780", client=("192.0.2.7", 50000))
    assert external.get("/operations").status_code == 403


def test_schema22_upgrade_keeps_jobs_and_adds_action_records(tmp_path):
    path = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=22)
    with sqlite3.connect(path) as con:
        con.execute(
            "INSERT INTO jobs (id,merchant,language,confirmation,phase,error) "
            "VALUES ('j','m','en','c','blocked','ValueError')"
        )
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute("SELECT phase,reason,resends FROM jobs").fetchone() == (
            "blocked",
            None,
            0,
        )
        con.execute(
            "INSERT INTO operations_actions (action_id,actor,action,target,result,at) "
            "VALUES ('a','x','pause','p','done','t')"
        )
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            con.execute("UPDATE operations_actions SET result='changed'")


def test_geography_switch_shows_and_refuses_without_a_resolver(world, ops):  # noqa: F811
    """TM3: the page shows the geography state; without a configured resolver the switch
    cannot be turned on and orders stay unrouted."""
    from wasel_runtime.operations_page import render

    view = ops.view()
    assert view["geography"] == {"configured": False, "on": False}
    assert "Not configured" in render(view, token="t")
    assert ops.do("geography_on", "geography")["result"].startswith("refused")
    assert world.service.geography_on() is False


def test_retry_now_holds_person_lock_and_preserves_stored_channel(world, ops):  # noqa: F811
    service = world.service
    portal_person = MessageRecipient(
        channel=SourceChannel.PORTAL, recipient_reference="portal-sender-1"
    )
    assert service.memory.hold_inbound(portal_person, "p-1", "hello", None, world.now)
    service.memory.mark_pending_tried(portal_person, world.now)
    service.memory.set_team(portal_person, world.now)

    assert ops.do("retry_now", "portal-sender-1")["result"] == "done"
    assert service.memory.team_people() == ()
    world.now += timedelta(seconds=5)
    assert service.door.ready_burst_people() == (portal_person,)

    assert ops.do("pause", "portal:portal-sender-1")["result"] == "done"
    holds = service.memory.staff_holds()
    assert len(holds) == 1 and holds[0][0] == portal_person
    assert ops.do("hand_back", "portal-sender-1")["result"] == "done"
    assert service.memory.staff_holds() == ()

    # retry_now must wait while another thread holds the person's lock.
    assert service.memory.hold_inbound(MERCHANT, "m-1", "waiting", None, world.now)
    service.memory.mark_pending_tried(MERCHANT, world.now)
    service.memory.set_team(MERCHANT, world.now)
    done = threading.Event()
    results: list[dict] = []
    with service.person_locks.hold(person_key(MERCHANT)):
        thread = threading.Thread(
            target=lambda: (
                results.append(ops.do("retry_now", MERCHANT.recipient_reference)),
                done.set(),
            )
        )
        thread.start()
        assert not done.wait(0.05)
    assert done.wait(2.0)
    thread.join(timeout=2.0)
    assert results == [{"result": "done", "repeated": False}]
    assert service.memory.team_people() == ()


def test_operations_unknown_job_leaves_no_lock_file(world, ops):  # noqa: F811
    assert ops.do("resend", "does-not-exist")["result"] == "refused: no such job"
    assert list(world.settings.application_database.parent.glob("*.lock")) == []


def test_failed_turns_use_beirut_time_and_readable_mobile_reason(world):  # noqa: F811
    world.service.memory.record_turn_failure(
        MERCHANT,
        1,
        "Model endpoint timed out after 30 seconds",
        ["hello"],
        datetime(2026, 12, 2, 10, 4, tzinfo=UTC),
    )
    app = create_app(world.service, secret="invented-test-secret-0001", manage=False)
    local = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 50000))
    page = local.get("/operations/system").text
    section = page.split("<h2>Recent failed turns</h2>", 1)[1].split("</table>", 1)[0]
    assert "<table class='failed-turns'>" in section
    assert "02 Dec 12:04" in section
    assert "Wednesday 02 December 2026, 12:04:00 Beirut" in section
    assert "2026-12-02 10:04" not in section and "UTC" not in section
    assert (
        ".operations-system .failed-turns td:nth-child(4)"
        "{min-width:14rem;overflow-wrap:break-word}" in page
    )
