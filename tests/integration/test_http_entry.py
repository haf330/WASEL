"""SV2 web entry: channel events over HTTP, the shared secret, and the saved record of what
WASEL sent. Scripted model answers, the local simulator and real SQLite; no model or
provider calls and no network beyond the in-process test client."""

import threading
from concurrent.futures import Future

import pytest
from fastapi.testclient import TestClient
from test_investigation_agent import Models
from test_service import DETAILS, Model
from test_service_coordination import company_in, script, staffed

from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.channel import LocalChannel
from wasel_runtime.http import create_app
from wasel_runtime.service import UNKNOWN_SENDER, Service

SECRET = "invented-test-secret-0001"
AUTH = {"X-Wasel-Secret": SECRET}
SENDER = "fixture-merchant-sender"


@pytest.fixture
def web(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    database = SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    channel = LocalChannel(database)
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    client = TestClient(create_app(service, secret=SECRET, channel=channel, manage=False))
    state = {"n": 0}

    def event(kind="text", sender=SENDER, **fields):
        state["n"] += 1
        body = {"sender": sender, "message_id": f"wamid-{state['n']}", "kind": kind} | fields
        return client.post("/channel/events", json=body, headers=AUTH)

    def texts(**query):
        got = client.get("/channel/sent", params=query, headers=AUTH).json()["messages"]
        return [message["text"] for message in got]

    return client, service, event, texts, channel


def test_the_local_channel_keeps_numbers_in_reading_order_on_arabic_lines(web):
    # Owner, 2026-11-25: the test chat shows what a phone would show.
    import asyncio
    from uuid import uuid4

    from wasel_core.domain.messaging import MessageRecipient, TextMessage

    _, _, _, texts, channel = web
    request = TextMessage(
        message_reference=uuid4(),
        recipient=MessageRecipient(channel="whatsapp", recipient_reference=SENDER),
        text="• الهاتف: 03 000111",
    )
    result = asyncio.run(channel.send_text(request))
    assert result.input_fingerprint == request.fingerprint()
    assert texts() == ["• الهاتف: \u200e03 000111\u200e"]


def test_an_order_runs_over_http_and_its_messages_can_be_read_back(web):
    client, service, event, texts, _ = web
    assert event("menu", menu="order").json() == {"route": "started"}
    for _, _, text, _ in DETAILS:
        assert event(text=text).json() == {"route": "held"}
    service.runtime.run_bursts(force=True)
    event(text="That is all.")
    service.runtime.run_bursts(force=True)
    event(text="Yes")
    service.runtime.run_bursts(force=True)
    service.work_once()
    said = texts(sender=SENDER)
    assert "Please send the order details" in said[0]
    assert any("Customer: Rana Khoury" in text for text in said)
    assert said[-1].startswith("New order\n\nYour order is confirmed.")
    assert texts(after=len(said) - 1) == said[-1:]
    assert texts(sender="someone-else") == []
    assert client.get("/health").json()["jobs"] == {"done": 1}


def test_requests_without_the_secret_are_refused(web):
    client, service, _, _, _ = web
    body = {"sender": SENDER, "message_id": "x1", "kind": "menu", "menu": "order"}
    assert client.post("/channel/events", json=body).status_code == 401
    wrong = {"X-Wasel-Secret": "invented-wrong-secret-0001"}
    assert client.post("/channel/events", json=body, headers=wrong).status_code == 401
    assert client.get("/channel/sent").status_code == 401
    with service.database.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM topics").fetchone()[0] == 0
    assert client.get("/health").status_code == 200  # no business data; open on localhost


def test_a_repeated_event_is_ignored(web):
    client, _, _, texts, _ = web
    body = {"sender": SENDER, "message_id": "same-id", "kind": "menu", "menu": "order"}
    assert client.post("/channel/events", json=body, headers=AUTH).json() == {"route": "started"}
    again = client.post("/channel/events", json=body, headers=AUTH)
    assert again.json() == {"route": "duplicate"} and len(texts()) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "text", "text": "   "},
        {"kind": "tap"},
        {"kind": "menu"},
        {"kind": "menu", "menu": "refunds"},
        {"kind": "text", "text": "hi", "choice": "topic:continue"},
        {"kind": "text", "text": "hi", "extra": 1},
        {"kind": "text", "text": "x" * 6001},
        {"kind": "call", "text": "hi"},
    ],
)
def test_malformed_events_are_rejected_before_anything_is_stored(web, body):
    client, service, _, texts, _ = web
    full = {"sender": SENDER, "message_id": "bad-1"} | body
    assert client.post("/channel/events", json=full, headers=AUTH).status_code == 422
    assert texts() == [] and not service.memory.pending_people()


def test_an_unknown_sender_gets_the_fixed_reply_over_http(web):
    _, _, event, texts, _ = web
    assert event("menu", sender="synthetic:stranger", menu="order").json() == {
        "route": "not_admitted"
    }
    assert texts() == [UNKNOWN_SENDER]


def test_sent_messages_survive_a_restart(web, simulator_settings):
    _, _, event, texts, _ = web
    event("menu", menu="order")
    reopened = LocalChannel(
        SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    )
    (message,) = reopened.sent()
    assert message["text"] == texts()[0] and message["reference"].startswith("local:")
    assert message["recipient"] == f"whatsapp:{SENDER}" and message["sequence"] == 1


def test_a_reply_to_a_saved_message_reaches_its_topic(web):
    client, service, event, _, channel = web
    event("menu", menu="order")
    prompt = channel.sent()[0]["reference"]
    event(text="New order for Rana Khoury", reply_to=prompt)
    service.runtime.run_bursts(force=True)
    assert channel.sent()[-1]["text"].endswith("Noted. Anything else?")


def test_server_starts_and_stops_the_service_with_itself(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    service = Service(simulator_settings, endpoint=Model(), company=company)
    with TestClient(create_app(service, secret=SECRET)) as client:
        assert client.get("/health").json()["worker_running"]
        assert client.get("/channel/sent", headers=AUTH).status_code == 404  # no local channel
    assert not service.health()["worker_running"]


def test_health_returns_503_when_worker_or_timer_errors(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    service = Service(simulator_settings, endpoint=Model(), company=company)
    with TestClient(create_app(service, secret=SECRET)) as client:
        assert client.get("/health").status_code == 200
        service.worker_error = RuntimeError("storage stopped")
        failing = client.get("/health")
        assert failing.status_code == 503
        assert failing.json()["worker_error"] == "RuntimeError"


def test_a_short_secret_is_refused(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    service = Service(simulator_settings, endpoint=Model(), company=company)
    with pytest.raises(ValueError, match="at least 16"):
        create_app(service, secret="short")


def test_staff_events_pause_and_return_the_agent_over_http(web):
    client, service, event, texts, _ = web
    event("menu", menu="order")
    said = len(texts())
    assert event("staff_message", text="Hello from the office").json() == {
        "route": "staff_took_over"
    }
    assert event(text="thanks, please call me").json() == {"route": "staff_holding"}
    service.runtime.run_bursts(force=True)
    assert len(texts()) == said and client.get("/health").json()["held_by_staff"] == 1
    assert event("hand_back").json() == {"route": "handed_back"}
    assert event("hand_back").json() == {"route": "not_held"}
    assert event("pause").json() == {"route": "staff_took_over"}
    assert event("menu", menu="order").json()["route"] == "asked_continue_or_new"
    assert client.get("/health").json()["held_by_staff"] == 0
    body = {"sender": SENDER, "message_id": "bad", "kind": "staff_message", "text": " "}
    assert client.post("/channel/events", json=body, headers=AUTH).status_code == 422


def test_health_returns_503_when_timers_stop_and_start_timer_restarts_burst(
    simulator_settings, company
):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    service = Service(simulator_settings, endpoint=Model(), company=company)
    with TestClient(create_app(service, secret=SECRET)) as client:
        healthy = client.get("/health")
        assert healthy.status_code == 200
        assert healthy.json()["draft_timer_running"] is True
        assert healthy.json()["burst_timer_running"] is True

        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        original_draft = service.runtime._thread
        original_burst = service.runtime._burst_thread

        # Burst timer dead with timer_error still None -> HTTP 503.
        service.runtime._burst_thread = dead
        burst_down = client.get("/health")
        assert burst_down.status_code == 503
        assert burst_down.json()["draft_timer_running"] is True
        assert burst_down.json()["burst_timer_running"] is False

        # start_timer() restarts only the dead burst timer while keeping the live draft timer.
        service.runtime.start_timer()
        assert service.runtime._thread is original_draft
        assert service.runtime._burst_thread is not dead
        assert service.runtime._burst_thread is not original_burst
        assert client.get("/health").status_code == 200

        # Draft timer dead with timer_error still None -> HTTP 503.
        service.runtime._thread = dead
        draft_down = client.get("/health")
        assert draft_down.status_code == 503
        assert draft_down.json()["draft_timer_running"] is False
        assert draft_down.json()["burst_timer_running"] is True

        # Restore original live draft thread so service.stop() joins both cleanly.
        service.runtime._thread = original_draft
        assert client.get("/health").status_code == 200


def test_health_surfaces_reply_wake_error_recovers_and_clears_coordination_on_stop(tmp_path):
    settings, company = company_in(tmp_path / "svc")
    models = Models()
    script(models)
    service = Service(
        settings,
        endpoint=Model(),
        company=company,
        coordinator=lambda store, messaging, firm, policy, clock: models.factory(
            store, messaging, firm, staffed(policy), clock
        ),
    )
    with TestClient(create_app(service, secret=SECRET)) as client:
        assert client.get("/health").status_code == 200

        failed = Future()
        failed.set_exception(RuntimeError("transient wake failure"))
        service._reply_wake_done(failed)

        degraded = client.get("/health")
        assert degraded.status_code == 503
        assert degraded.json()["coordination_running"] is True
        assert degraded.json()["coordination_error"] == "RuntimeError"

        # Continuing coordination clears the transient reply wake error and restores HTTP 200.
        service.coordinate_once()
        recovered = client.get("/health")
        assert recovered.status_code == 200
        assert recovered.json()["coordination_error"] is None

        # A second failure followed by a successful reply wake also recovers cleanly.
        service._reply_wake_done(failed)
        assert client.get("/health").status_code == 503
        succeeded = Future()
        succeeded.set_result(None)
        service._reply_wake_done(succeeded)
        assert client.get("/health").status_code == 200

        # A fatal driver error is NOT cleared by a reply-wake success callback.
        service.coordination_error = RuntimeError("driver stopped")
        service._reply_wake_done(succeeded)
        assert client.get("/health").status_code == 503

    # After Service.stop(), worker/coordination references are cleared and _submit_replies refuses.
    assert service._worker is None
    assert service._coordination is None
    assert service._submit_replies(()) is False
    assert service.health()["draft_timer_running"] is False
    assert service.health()["burst_timer_running"] is False
    assert service.health()["coordination_running"] is False
