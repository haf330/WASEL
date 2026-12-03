"""SV6 test chat (P8): the page drives the running service through the channel-event path and
reads back what it sent; simulator test controls. Scripted model answers, the local simulator
and real SQLite; no model or provider calls and no network beyond the in-process client."""

import sqlite3
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from test_service import DETAILS, Model

from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.channel import LocalChannel
from wasel_runtime.http import create_app
from wasel_runtime.service import Service

SECRET = "invented-test-secret-0001"
SENDER = "fixture-merchant-sender"
LOCAL = {"base_url": "http://127.0.0.1:8780", "client": ("127.0.0.1", 50000)}


@pytest.fixture
def chat(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    channel = LocalChannel(
        SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    )
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    app = create_app(service, secret=SECRET, channel=channel, manage=False, test_chat=True)
    client = TestClient(app, **LOCAL)
    page = client.get("/test-chat")
    token = page.text.split("const TOKEN = ", 1)[1].split(";", 1)[0].strip('"')
    state = {"n": 0}

    def event(kind="text", sender=SENDER, **fields):
        state["n"] += 1
        body = {"sender": sender, "message_id": f"page-{state['n']}", "kind": kind} | fields
        return client.post("/test-chat/event", json=body, headers={"X-Wasel-Token": token})

    def control(action, **values):
        return client.post(
            "/test-chat/control", json={"action": action} | values, headers={"X-Wasel-Token": token}
        )

    def view(sender=SENDER):
        return client.get("/test-chat/state", params={"sender": sender}).json()

    return client, service, event, control, view, token


def test_an_order_runs_from_the_test_chat_through_the_service(chat):
    client, service, event, control, view, _ = chat
    assert event("menu", menu="order").json() == {"route": "started"}
    for _, _, text, _ in DETAILS:
        assert event(text=text).json() == {"route": "held"}
    assert view()["panel"]["waiting_messages"] == len(DETAILS)
    handled = control("run_now").json()["result"]
    assert "The agent took 1 waiting message" in handled
    # No coordination settings here: the note says no case work ran (QA, 2026-12-01).
    assert service.coordinator is None and "coordination agent is off" in handled
    event(text="That is all.")
    control("run_now")
    event(text="Yes")
    control("run_now")
    state = view()
    texts = [m["text"] for m in state["messages"]]
    assert texts[0] == "[menu: order]" and texts[1].startswith("New order")
    assert texts[2] == DETAILS[0][2]  # what the person typed, in time order
    assert any("Customer: Rana Khoury" in t for t in texts)
    assert "Order number" in texts[-1] and state["messages"][-1]["who"] == "wasel"
    assert state["panel"]["jobs"] == {"done": 1} and state["panel"]["current_topic"] is None
    assert state["company_orders"][-1]["merchant"] == "fixture-merchant"
    # What the page sent went through the channel path: the channel record has it too.
    sent = client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()["messages"]
    assert "Order number" in sent[-1]["text"]


def test_a_repeated_event_id_is_ignored_like_on_the_channel(chat):
    client, _, _, _, view, token = chat
    body = {"sender": SENDER, "message_id": "same", "kind": "menu", "menu": "order"}
    headers = {"X-Wasel-Token": token}
    assert client.post("/test-chat/event", json=body, headers=headers).json()["route"] == "started"
    again = client.post("/test-chat/event", json=body, headers=headers).json()["route"]
    assert again == "duplicate"
    # The chat shows it once too, as the service handled it once (a retried request or a second
    # click on the playground's scripted reply).
    typed = [m for m in view()["messages"] if m["who"] == "person"]
    assert [m["text"] for m in typed] == ["[menu: order]"]


def test_the_clock_and_company_events_change_the_simulator(chat, company):
    _, _, _, control, view, _ = chat
    before = datetime.fromisoformat(view()["panel"]["simulator_time"])
    assert "Shop time moved 25 h" in control("advance", hours=25).json()["result"]
    after = datetime.fromisoformat(view()["panel"]["simulator_time"])
    assert (after - before).total_seconds() >= 25 * 3600
    assert control("advance", hours=0).status_code == 422
    assert control("advance", hours=500).status_code == 422

    added = control("website_order", merchant="fixture-merchant").json()["result"]
    number = view()["company_orders"][-1]["number"]
    assert number in added
    assert (
        "marked Delayed" in control("delay", number=number, reason="Road closed").json()["result"]
    )
    rejected = control("cancel_rejected", number=number, reply="Customer wants it").json()
    assert "rejected by the company" in rejected["result"]
    with sqlite3.connect(company.state.path) as con:
        steps = [
            row[0]
            for row in con.execute("SELECT payload FROM order_steps WHERE number=?", (number,))
        ]
        rejections = con.execute("SELECT COUNT(*) FROM cancellation_rejections").fetchone()[0]
    assert '"Delayed"' in steps[0] and '"Request Cancel"' in steps[1] and rejections == 1
    assert not view()["coordination_running"]
    assert control("delay", number="SIM-missing").status_code == 422
    assert control("website_order", merchant="nobody").status_code == 422
    assert control("explode").status_code == 422


def test_a_delay_can_name_its_own_invented_driver(chat, company):
    """SV64: a load test gives each case its own driver; a bad name is refused."""
    _, _, _, control, view, _ = chat
    control("website_order", merchant="fixture-merchant")
    number = view()["company_orders"][-1]["number"]
    assert control("delay", number=number, driver="load-driver-3").status_code == 200
    with sqlite3.connect(company.state.path) as con:
        payload = con.execute(
            "SELECT payload FROM order_steps WHERE number=?", (number,)
        ).fetchone()
    assert '"load-driver-3"' in payload[0]
    assert control("delay", number=number, driver="bad name!").status_code == 422
    later = control("delay", number=number, driver="load-driver-4", run_now=False)
    assert "own schedule" in later.json()["result"]


def test_other_people_can_be_played_and_unknown_ones_get_the_fixed_reply(chat):
    _, _, event, _, view, _ = chat
    senders = {s["sender"] for s in view()["senders"]}
    assert {"fixture-merchant-sender", "fixture-merchant-beta-sender"} <= senders
    assert event("menu", sender="synthetic:stranger", menu="order").json() == {
        "route": "not_admitted"
    }
    assert view("synthetic:stranger")["messages"][-1]["text"].startswith(
        "Sorry, this number is not registered"
    )


def test_test_chat_is_local_only_and_needs_its_token(chat):
    client, service, _, _, _, token = chat
    app = client.app
    remote = TestClient(app, base_url="http://127.0.0.1:8780", client=("192.0.2.7", 50000))
    assert remote.get("/test-chat").status_code == 403
    assert remote.get("/test-chat/state", params={"sender": SENDER}).status_code == 403
    body = {"sender": SENDER, "message_id": "x", "kind": "menu", "menu": "order"}
    assert client.post("/test-chat/event", json=body).status_code == 403
    foreign = client.post(
        "/test-chat/event",
        json=body,
        headers={"X-Wasel-Token": token, "Origin": "http://evil.example"},
    )
    assert foreign.status_code == 403 and service.memory.active(foreign_person()) is None


def foreign_person():
    from wasel_core.domain.messaging import MessageRecipient

    return MessageRecipient(channel="whatsapp", recipient_reference=SENDER)


def test_test_chat_is_off_unless_asked_and_needs_the_local_channel(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    service = Service(simulator_settings, endpoint=Model(), company=company)
    plain = TestClient(create_app(service, secret=SECRET, manage=False), **LOCAL)
    assert plain.get("/test-chat").status_code == 404
    with pytest.raises(ValueError, match="local channel"):
        create_app(service, secret=SECRET, manage=False, test_chat=True)


def test_the_start_sender_cannot_break_out_of_the_page_script(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    channel = LocalChannel(
        SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    )
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    app = create_app(
        service,
        secret=SECRET,
        channel=channel,
        manage=False,
        test_chat=True,
        test_sender='</script><script>alert(1)</script>"',
    )
    page = TestClient(app, **LOCAL).get("/test-chat").text
    assert "<script>alert(1)" not in page and page.count("</script>") == 1
