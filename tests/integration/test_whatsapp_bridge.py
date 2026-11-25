"""SV60 WhatsApp test bridge: Meta's webhook in, Cloud API messages out. Scripted model
answers, the local simulator, real SQLite and a mock HTTP transport; no Meta, model or
network calls. Invented phone numbers only."""

import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_service import Model

from wasel_core.domain.messaging import MessageChoice
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.http import create_app
from wasel_runtime.service import UNKNOWN_SENDER, Service
from wasel_runtime.whatsapp import (
    WhatsAppSettings,
    WhatsAppTestChannel,
    parse_phones,
    payloads,
)

SECRET = "invented-test-secret-0001"
APP_SECRET = "invented-app-secret"
VERIFY = "invented-verify-token-01"
MERCHANT_PHONE = "96170000001"
STRANGER_PHONE = "96170000009"


def signed(body: dict) -> tuple[bytes, dict]:
    raw = json.dumps(body).encode()
    digest = hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {"X-Hub-Signature-256": f"sha256={digest}", "Content-Type": "application/json"}


def webhook(phone: str, message_id: str, **message) -> dict:
    message = {"from": phone, "id": message_id, **message}
    value = {"messaging_product": "whatsapp", "messages": [message]}
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": value}]}]}


@pytest.fixture
def bridge(simulator_settings, company):
    sent: list[dict] = []

    def meta(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer invented-token"
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.out-{len(sent)}"}]})

    settings = WhatsAppSettings(
        access_token="invented-token",
        phone_number_id="123",
        app_secret=APP_SECRET,
        verify_token=VERIFY,
        phones={"fixture-merchant-sender": MERCHANT_PHONE},
    )
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    database = SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    channel = WhatsAppTestChannel(database, settings, transport=httpx.MockTransport(meta))
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    app = create_app(service, secret=SECRET, channel=channel, manage=False, whatsapp=channel)
    return TestClient(app), service, channel, sent


def post(client, body):
    raw, headers = signed(body)
    return client.post("/whatsapp/webhook", content=raw, headers=headers)


def test_meta_verification_needs_the_verify_token(bridge):
    client = bridge[0]
    ok = {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "42"}
    assert client.get("/whatsapp/webhook", params=ok).text == "42"
    wrong = ok | {"hub.verify_token": "something-else-entirely"}
    assert client.get("/whatsapp/webhook", params=wrong).status_code == 403


def test_unsigned_or_wrongly_signed_bodies_are_refused(bridge):
    client, service, _, sent = bridge
    body = webhook(MERCHANT_PHONE, "wamid.in-1", type="text", text={"body": "/order"})
    assert client.post("/whatsapp/webhook", json=body).status_code == 401
    raw, headers = signed(body)
    headers["X-Hub-Signature-256"] = "sha256=" + "0" * 64
    assert client.post("/whatsapp/webhook", content=raw, headers=headers).status_code == 401
    with service.database.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM topics").fetchone()[0] == 0
    assert sent == []


def test_a_mapped_phone_starts_an_order_and_gets_the_reply_on_whatsapp(bridge):
    client, _, channel, sent = bridge
    body = webhook(MERCHANT_PHONE, "wamid.in-1", type="text", text={"body": "/order"})
    assert post(client, body).json() == {"received": 1}
    assert sent[0]["to"] == MERCHANT_PHONE
    assert "Please send the order details" in sent[0]["text"]["body"]
    saved = channel.sent(recipient="whatsapp:fixture-merchant-sender")
    assert saved[0]["reference"] == "wamid.out-1"  # replies to it come back as reply_to
    assert post(client, body).json() == {"received": 1}  # Meta resends: ignored by id
    assert len(sent) == 1


def test_menu_sends_three_buttons_and_a_tap_chooses_from_it(bridge):
    client, _, _, sent = bridge
    post(client, webhook(MERCHANT_PHONE, "wamid.in-1", type="text", text={"body": "Menu"}))
    buttons = sent[0]["interactive"]["action"]["buttons"]
    assert [b["reply"]["id"] for b in buttons] == [
        "wasel-menu:order",
        "wasel-menu:pickup",
        "wasel-menu:change",
    ]
    tap = {"type": "button_reply", "button_reply": {"id": "wasel-menu:order", "title": "x"}}
    post(client, webhook(MERCHANT_PHONE, "wamid.in-2", type="interactive", interactive=tap))
    assert "Please send the order details" in sent[1]["text"]["body"]


def test_change_shortcut_starts_the_order_change_task(bridge):
    client, _, _, sent = bridge
    post(client, webhook(MERCHANT_PHONE, "wamid.in-1", type="text", text={"body": "/change"}))
    assert "You have no orders that can be changed here" in sent[0]["text"]["body"]


def test_an_unknown_phone_gets_the_unknown_sender_reply(bridge):
    client, _, _, sent = bridge
    post(client, webhook(STRANGER_PHONE, "wamid.in-1", type="text", text={"body": "/order"}))
    assert sent[0]["to"] == STRANGER_PHONE
    assert sent[0]["text"]["body"] == UNKNOWN_SENDER


def test_a_photo_gets_a_short_note_and_reaches_nothing(bridge):
    client, service, _, sent = bridge
    post(client, webhook(MERCHANT_PHONE, "wamid.in-1", type="image", image={"id": "m1"}))
    assert sent[0]["text"]["body"] == "This test only reads text and buttons."
    with service.database.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM topics").fetchone()[0] == 0


def test_a_failed_send_is_reported_failed(simulator_settings, company):
    def meta(request):
        error = {"code": 131047, "message": "Re-engagement message"}
        return httpx.Response(400, json={"error": error})

    settings = WhatsAppSettings("t", "1", "s", VERIFY, {"fixture-merchant-sender": MERCHANT_PHONE})
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    database = SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    channel = WhatsAppTestChannel(database, settings, transport=httpx.MockTransport(meta))
    import asyncio
    from uuid import uuid4

    from wasel_core.domain.messaging import MessageRecipient, TextMessage

    request = TextMessage(
        message_reference=uuid4(),
        recipient=MessageRecipient(
            channel="whatsapp", recipient_reference="fixture-merchant-sender"
        ),
        text="Hello",
    )
    result = asyncio.run(channel.send_text(request))
    assert result.status == "failed" and "131047" in result.reason
    assert channel.sent() == []


def test_options_become_buttons_or_a_list_by_meta_limits():
    short = (MessageChoice(choice_id="a", title="Yes"), MessageChoice(choice_id="b", title="No"))
    assert payloads("1", "Ok?", short)[0]["interactive"]["type"] == "button"
    long_title = (MessageChoice(choice_id="a", title="A title of 22 letters"),)
    assert payloads("1", "Ok?", long_title)[0]["interactive"]["type"] == "list"
    many = tuple(MessageChoice(choice_id=str(n), title=f"Option {n}") for n in range(4))
    rows = payloads("1", "Ok?", many)[0]["interactive"]["action"]["sections"][0]["rows"]
    assert len(rows) == 4
    arabic = payloads("1", "• الهاتف: 03 000111", ())[0]["text"]["body"]
    assert arabic == "• الهاتف: \u200e03 000111\u200e"  # owner, 2026-11-25: reading order
    long_text = payloads("1", "x" * 1100, short)
    assert [p["type"] for p in long_text] == ["text", "interactive"]


def test_phone_list_rules():
    assert parse_phones(" a=+961 70 000 001, b=96170000002 ") == {
        "a": "96170000001",
        "b": "96170000002",
    }
    with pytest.raises(ValueError):
        parse_phones("a=96170000001,b=96170000001")
    with pytest.raises(ValueError):
        parse_phones("a=123")
