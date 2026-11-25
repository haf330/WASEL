"""SV60 WhatsApp test bridge: Meta's webhook in, Cloud API messages out. Scripted model
answers, the local simulator, real SQLite and a mock HTTP transport; no Meta, model or
network calls. Invented phone numbers only."""

import asyncio
import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_coordination_records import DRIVER, MERCHANT
from test_coordination_staff import seed
from test_investigation_agent import Models, ask, step
from test_service import Model
from test_service_coordination import HOLDER, SHOP

from wasel_core.domain.coordination import CoordinationRole, InboundMessage, OutboundMessage
from wasel_core.domain.messaging import MessageChoice
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.http import create_app
from wasel_runtime.service import UNKNOWN_SENDER, Service
from wasel_runtime.settings import ServiceSettings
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
DRIVER_PHONE = "96170000002"
STRANGER_PHONE = "96170000009"
ATTEMPTED_POINT = {"latitude": 33.89123456789123, "longitude": 35.50123456789123}
ATTEMPTED_LINK = (
    "https://www.google.com/maps/search/?api=1&query=33.89123456789123%2C35.50123456789123"
)
PASTED_LINK = ATTEMPTED_LINK + "&utm_source=Fixture#original"
CONFIRMED_LINK = "https://www.google.com/maps/search/?api=1&query=33.897654321%2C35.507654321"


def signed(body: dict | bytes) -> tuple[bytes, dict]:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    digest = hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {"X-Hub-Signature-256": f"sha256={digest}", "Content-Type": "application/json"}


def webhook(phone: str, message_id: str, **message) -> dict:
    message = {"from": phone, "id": message_id, **message}
    value = {"messaging_product": "whatsapp", "messages": [message]}
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": value}]}]}


@pytest.fixture
def coordination_models():
    models = Models()
    models.m["decide"].default = step("wait")
    return models


@pytest.fixture
def bridge(simulator_settings, company, coordination_models):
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
        phones={SHOP.recipient_reference: MERCHANT_PHONE, HOLDER.recipient_reference: DRIVER_PHONE},
    )
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    database = SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    channel = WhatsAppTestChannel(database, settings, transport=httpx.MockTransport(meta))
    settings_override = simulator_settings.model_copy(
        update={"service": ServiceSettings(coordination_merchants=(MERCHANT,))}
    )
    service = Service(
        settings_override,
        endpoint=Model(),
        company=company,
        messaging=channel,
        coordinator=coordination_models.factory,
    )
    app = create_app(service, secret=SECRET, channel=channel, manage=False, whatsapp=channel)
    return TestClient(app), service, channel, sent


def post(client, body):
    raw, headers = signed(body)
    return client.post("/whatsapp/webhook", content=raw, headers=headers)


@pytest.fixture
def open_order(bridge, company, coordination_models):
    _, service, _, _ = bridge
    store = service.coordinator.store

    def open_one():
        number = seed(company, DRIVER, "delay")
        coordination_models.queue(
            "decide", step("ask", ask=[ask("parcel_holder", "Which pin did you follow?")])
        )
        service.coordinate_once()
        (case,) = store.cases_for_order(MERCHANT, number)
        assert case.is_open
        (question,) = store.case_messages(MERCHANT, case.case_id)
        assert isinstance(question, OutboundMessage)
        assert question.request.recipient == HOLDER
        assert "Which pin did you follow?" in question.request.text
        return case, question.send_result.provider_reference

    return open_one


def case_replies(store, case):
    return [
        message
        for message in store.case_messages(MERCHANT, case.case_id)
        if isinstance(message, InboundMessage)
    ]


def post_reply(bridge, body):
    client, service, _, _ = bridge
    response = post(client, body)
    assert response.status_code == 200
    assert response.json() == {"received": 1}
    service.runtime.run_bursts(force=True)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"type": "location", "location": ATTEMPTED_POINT}, ATTEMPTED_LINK),
        ({"type": "text", "text": {"body": PASTED_LINK}}, PASTED_LINK),
        (
            {"location": {"latitude": "0", "longitude": "-180", "name": "Optional label"}},
            "https://www.google.com/maps/search/?api=1&query=0%2C-180",
        ),
    ],
    ids=["native", "pasted", "numeric-strings-without-type"],
)
def test_quoted_location_reaches_only_the_question_order_even_when_redelivered(
    bridge, open_order, coordination_models, payload, expected
):
    first, reply_to = open_order()
    other, _ = open_order()
    store = bridge[1].coordinator.store
    event = webhook(DRIVER_PHONE, "wamid.attempt", context={"id": reply_to}, **payload)

    decisions = coordination_models.m["decide"].seen
    before = len(decisions)
    post_reply(bridge, event)
    wakes = len(decisions)
    post_reply(bridge, event)

    (reply,) = case_replies(store, first)
    assert (reply.text, reply.dedupe_key, reply.reply_to) == (expected, "wamid.attempt", reply_to)
    assert store.load_thread(reply.thread_id).recipient == HOLDER
    assert store.message_case_ids(reply.message_id) == {first.case_id}
    assert case_replies(store, other) == []
    assert any(
        item.get("text") == expected
        for turn in decisions[before:]
        if turn["wake"]["reason"] == "reply_from_parcel_holder"
        for item in turn["messages"]
    )
    assert len(decisions) == wakes


def test_unquoted_pin_with_two_waiting_orders_uses_existing_order_clarification(bridge, open_order):
    first, _ = open_order()
    other, _ = open_order()
    _, service, channel, _ = bridge
    store = service.coordinator.store
    post_reply(
        bridge, webhook(DRIVER_PHONE, "wamid.ambiguous", type="location", location=ATTEMPTED_POINT)
    )

    thread = store.find_thread(HOLDER)
    held, candidates = store.pending_hold(thread.thread_id)
    assert held.text == ATTEMPTED_LINK
    assert set(candidates) == {first.case_id, other.case_id}
    assert case_replies(store, first) == case_replies(store, other) == []
    sent = channel.sent(recipient="whatsapp:synthetic:driver-7")
    assert "which order did you mean?" in sent[-1]["text"]


@pytest.mark.parametrize(
    "location",
    [
        None,
        [],
        {"latitude": 33},
        {"latitude": True, "longitude": 35},
        {"latitude": "north", "longitude": 35},
        {"latitude": "NaN", "longitude": 35},
        {"latitude": 33, "longitude": float("inf")},
        {"latitude": "90.000000000000000001", "longitude": 35},
        {"latitude": 33, "longitude": -181},
        {"latitude": "1e-1000000", "longitude": 35},
    ],
)
def test_invalid_native_location_does_not_reach_the_case(bridge, open_order, location):
    case, reply_to = open_order()
    _, service, _, sent = bridge
    event = webhook(
        DRIVER_PHONE, "wamid.invalid", context={"id": reply_to}, type="location", location=location
    )
    post_reply(bridge, event)
    assert case_replies(service.coordinator.store, case) == []
    assert sent[-1]["text"]["body"] == "This test reads text, buttons and static location pins."


def test_old_pin_and_customer_confirmed_pin_keep_distinct_case_evidence(
    bridge, open_order, company, coordination_models
):
    case, reply_to = open_order()
    _, service, _, _ = bridge
    store = service.coordinator.store
    company.coordination.set_order_details(
        case.company_order_number,
        {
            "customer_name": "Invented Customer",
            "customer_phone": "03 111222",
            "address": "12 Cedar Street, Beirut",
            "order_price": "10 USD",
        },
    )
    context = {"id": reply_to}
    # Inject an exact JSON number beyond binary float precision.
    precise_point = ATTEMPTED_POINT | {"latitude": "33.891234567891230123"}
    raw = (
        json.dumps(
            webhook(
                DRIVER_PHONE,
                "wamid.old-pin",
                context=context,
                type="location",
                location=precise_point,
            )
        )
        .replace('"33.891234567891230123"', "33.891234567891230123")
        .encode()
    )
    post_reply(bridge, raw)
    attempted = "That is the old pin I followed. I called the customer and got no answer."
    coordination_models.queue(
        "decide",
        step("ask", ask=[ask("merchant", "Can you confirm where the customer wants delivery?")]),
    )
    post_reply(
        bridge,
        webhook(
            DRIVER_PHONE,
            "wamid.old-pin-context",
            context=context,
            type="text",
            text={"body": attempted},
        ),
    )
    (merchant_question,) = [
        message
        for message in store.case_messages(MERCHANT, case.case_id)
        if isinstance(message, OutboundMessage) and message.request.recipient == SHOP
    ]
    merchant_reply_to = merchant_question.send_result.provider_reference
    confirmed = (
        f"The customer confirmed 12 Cedar Street, Beirut, at the blue door. {CONFIRMED_LINK}"
    )
    post_reply(
        bridge,
        webhook(
            MERCHANT_PHONE,
            "wamid.confirmed-pin",
            context={"id": merchant_reply_to},
            type="text",
            text={"body": confirmed},
        ),
    )

    sources = {p.thread_id: p.role for p in store.participants(MERCHANT, case.case_id)}
    assert [
        (
            message.dedupe_key,
            message.text,
            message.reply_to,
            sources[message.thread_id],
            store.load_thread(message.thread_id).recipient,
        )
        for message in case_replies(store, case)
    ] == [
        (
            "wamid.old-pin",
            ATTEMPTED_LINK.replace("33.89123456789123", "33.891234567891230123"),
            reply_to,
            CoordinationRole.PARCEL_HOLDER,
            HOLDER,
        ),
        ("wamid.old-pin-context", attempted, reply_to, CoordinationRole.PARCEL_HOLDER, HOLDER),
        ("wamid.confirmed-pin", confirmed, merchant_reply_to, CoordinationRole.MERCHANT, SHOP),
    ]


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
    assert sent[0]["text"]["body"] == "This test reads text, buttons and static location pins."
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
