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
from test_coordination_staff import DELIVERY_MANAGER, seed
from test_investigation_agent import Models, ask, step
from test_investigation_points import STAFF, WAIT, act, on
from test_service import Model
from test_service_coordination import HOLDER, SHOP

from wasel_core.domain.coordination import CoordinationRole, InboundMessage, OutboundMessage
from wasel_core.domain.messaging import MessageChoice
from wasel_core.domain.policy import BranchRecipient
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
MANAGER_PHONE = "96170000003"
STRANGER_PHONE = "96170000009"
ATTEMPTED_POINT = {"latitude": 33.89123456789123, "longitude": 35.50123456789123}
ATTEMPTED_LINK = (
    "https://www.google.com/maps/search/?api=1&query=33.89123456789123%2C35.50123456789123"
)
PASTED_LINK = ATTEMPTED_LINK + "&utm_source=Fixture#original"
CONFIRMED_LINK = "https://www.google.com/maps/search/?api=1&query=33.897654321%2C35.507654321"
RECORDED_ADDRESS = "12 Cedar Street, Beirut"
CHANGED_ADDRESS = "27 Pine Avenue, Beirut"
ENTRANCE = "blue door"
PASTED_CONFIRMATION = CONFIRMED_LINK + "&utm_source=Invented%20Source#Fixture"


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
def bridge(simulator_settings, company, coordination_models, request):
    sent: list[dict] = []

    def meta(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer invented-token"
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.out-{len(sent)}"}]})

    points = getattr(request, "param", "notes") == "points"
    if points:
        coordination_models.m["write_memory"].default = {"updates": []}

        def next_action(_):
            view = coordination_models.m["decide"].seen[-1]
            return (
                WAIT
                if any(tool["tool"] == "wait_for_reply" for tool in view["your_tools"])
                else STAFF
            )

        coordination_models.m["decide"].default = next_action
    settings = WhatsAppSettings(
        access_token="invented-token",
        phone_number_id="123",
        app_secret=APP_SECRET,
        verify_token=VERIFY,
        phones={
            SHOP.recipient_reference: MERCHANT_PHONE,
            HOLDER.recipient_reference: DRIVER_PHONE,
            DELIVERY_MANAGER.recipient_reference: MANAGER_PHONE,
        },
    )
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    database = SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    channel = WhatsAppTestChannel(database, settings, transport=httpx.MockTransport(meta))
    settings_override = simulator_settings.model_copy(
        update={
            "service": ServiceSettings(coordination_merchants=(MERCHANT,)),
            "coordination_memory": "points" if points else "notes",
            "branch_managers": (BranchRecipient(branch_id="delivery", recipient=DELIVERY_MANAGER),)
            if points
            else simulator_settings.branch_managers,
        }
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
        question = "Which pin did you follow?"
        if service.settings.coordination_memory == "points":
            company.coordination.set_order_details(
                number,
                {
                    "address": RECORDED_ADDRESS,
                    "customer_name": "Invented Customer",
                    "customer_phone": "03 111222",
                    "order_price": "10 USD",
                },
            )
            opening = on("new: attempted location", "parcel_holder", question)
        else:
            opening = step("ask", ask=[ask("parcel_holder", question)])
        coordination_models.queue("decide", opening)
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


def pin_reply(bridge, phone, ref, message_id, quote, *, location=None):
    if location is not None:
        response = post(
            bridge[0],
            webhook(
                phone,
                f"{message_id}-native",
                type="location",
                context={"id": ref},
                location=location,
            ),
        )
        assert response.status_code == 200
    post_reply(
        bridge,
        webhook(phone, message_id, type="text", context={"id": ref}, text={"body": quote}),
    )


def queue_from_case(models, quote, action):
    """Find the source number in the actual decision view, after attribution and numbering."""
    original = models.m["decide"].default

    def choose(turn):
        models.m["decide"].default = original
        view = models.m["decide"].seen[-1]
        message = next(m for m in view["messages"] if quote in m.get("text", ""))
        return action(message["number"])

    models.m["decide"].default = choose


def pin_args(number, quote, address=RECORDED_ADDRESS, entrance=ENTRANCE):
    return {"source": {"message": number, "quote": quote}, "address": address, "entrance": entrance}


def attempt_pin(bridge, open_order, models):
    case, reply_to = open_order()
    models.queue(
        "decide",
        on("new: customer confirmation", "parcel_holder", "Can you call the customer for the pin?"),
    )
    pin_reply(
        bridge,
        DRIVER_PHONE,
        reply_to,
        "wamid.old",
        "I followed the old pin to 8 Mill Lane and haven't tried the customer.",
        location=ATTEMPTED_POINT,
    )
    sent = bridge[3]
    assert "Can you call the customer for the pin?" in sent[-1]["text"]["body"]
    assert sent[-1]["to"] == DRIVER_PHONE
    assert not any(m["to"] == MERCHANT_PHONE for m in sent)
    return case, f"wamid.out-{len(sent)}"


@pytest.mark.parametrize("bridge", ["points"], indirect=True)
@pytest.mark.parametrize("native", [True, False], ids=["native-driver", "pasted-merchant"])
def test_confirmed_same_address_pin_reaches_driver_payload(
    bridge, open_order, coordination_models, native, record_property
):
    models = coordination_models
    case, ref = attempt_pin(bridge, open_order, models)
    quote = f"The customer confirmed {RECORDED_ADDRESS} at the {ENTRANCE}."
    request = "Please try delivery there this trip if you can. Tell me what happens."
    if native:
        queue_from_case(
            models,
            quote,
            lambda number: act(
                "request_call",
                point="new: retry with confirmed entrance",
                request=request,
                confirmed_pin=pin_args(number, quote),
            ),
        )
        pin_reply(
            bridge,
            DRIVER_PHONE,
            ref,
            "wamid.confirmed",
            quote,
            location={"latitude": 33.897654321, "longitude": 35.507654321},
        )
        link = CONFIRMED_LINK
    else:
        models.queue(
            "decide",
            on("new: customer destination", "merchant", "Can you get the pin from the customer?"),
        )
        pin_reply(
            bridge,
            DRIVER_PHONE,
            ref,
            "wamid.unreachable",
            "I called. No answer. I can't get the pin.",
        )
        sent = bridge[3]
        assert sent[-1]["to"] == MERCHANT_PHONE
        assert "Can you get the pin from the customer?" in sent[-1]["text"]["body"]
        ref = f"wamid.out-{len(sent)}"
        models.queue("write_message", {"text": f"{request} {ATTEMPTED_LINK}"})
        queue_from_case(
            models,
            quote,
            lambda number: act(
                "answer_person",
                to="parcel_holder",
                note=request,
                confirmed_pin=pin_args(number, quote),
            ),
        )
        pin_reply(bridge, MERCHANT_PHONE, ref, "wamid.confirmed", f"{quote} {PASTED_CONFIRMATION}")
        link = PASTED_CONFIRMATION
    payload = bridge[3][-1]
    assert payload["to"] == DRIVER_PHONE
    assert payload["text"]["body"] == (
        f"SIMULATED - no real delivery\n{request}\n\n{RECORDED_ADDRESS}\n{ENTRANCE}\n{link}"
    )
    replies = case_replies(bridge[1].coordinator.store, case)
    assert ATTEMPTED_LINK in replies[0].text and link in replies[-1].text
    assert ATTEMPTED_LINK not in payload["text"]["body"]
    record_property("m191_meta_payload", json.dumps(payload, ensure_ascii=False))


@pytest.mark.parametrize("bridge", ["points"], indirect=True)
def test_confirmed_changed_address_requires_manager_approval(
    bridge, open_order, coordination_models, record_property
):
    models = coordination_models
    case, ref = attempt_pin(bridge, open_order, models)
    quote = f"I called. The customer moved and confirmed {CHANGED_ADDRESS} for delivery."
    report = {
        "problem_clear": True,
        "record_and_delay": f"The order record shows {RECORDED_ADDRESS}.",
        "agreement": "None.",
        "driver_account": "The old pin took the driver to 8 Mill Lane.",
        "customer_account": "The customer moved, according to the driver.",
        "cause": f"The driver followed an old pin. The customer has moved. {ATTEMPTED_LINK}",
        "this_trip": "The driver still has the parcel.",
        "requests_and_results": "The driver called the customer and learned the new address.",
        "limits": "The order change requires approval.",
        "decision_needed": "Approve or decline the change.",
        "suggestion": "Decide where to deliver.",
        "if_no_response": "Keep the parcel at the branch.",
    }
    models.queue("write_report", report)

    def try_driver_then_manager(number):
        confirmed_pin = pin_args(number, quote, CHANGED_ADDRESS, entrance=None)
        models.queue("decide", act("report_to_manager", confirmed_pin=confirmed_pin))
        return act(
            "request_call",
            point="new: next delivery",
            request="Please try the new address.",
            confirmed_pin=confirmed_pin,
        )

    queue_from_case(models, quote, try_driver_then_manager)
    first_send = len(bridge[3])
    pin_reply(bridge, DRIVER_PHONE, ref, "wamid.changed", f"{quote} {PASTED_CONFIRMATION}")
    payload = next(m for m in bridge[3][first_send:] if m["to"] == MANAGER_PHONE)
    body = payload["text"]["body"]
    assert (
        f"Approve or decline delivery at {CHANGED_ADDRESS}. "
        "The customer confirmed this address and pin through the driver."
        f"\n{PASTED_CONFIRMATION}\nIf they stay silent: Keep the parcel at the branch."
    ) in body
    assert ATTEMPTED_LINK not in body
    assert not any(
        PASTED_CONFIRMATION in m["text"]["body"]
        for m in bridge[3][first_send:]
        if m["to"] != MANAGER_PHONE
    )
    store = bridge[1].coordinator.store
    (proposal,) = store.case_proposals(MERCHANT, case.case_id)
    assert proposal.state == "pending"
    record_property("m191_meta_payload", json.dumps(payload, ensure_ascii=False))


@pytest.mark.parametrize("bridge", ["points"], indirect=True)
def test_a_quote_that_joins_lines_or_adds_a_full_stop_still_reaches_the_manager(
    bridge, open_order, coordination_models
):
    """Story 6 live play, 2026-11-26 (owner: "Fixes 1 and 4 first"): the driver's reply had the
    link on its own line; the model quoted it on one line with a full stop after the link and
    after the address, and the report was refused four times. Now line breaks and a closing
    full stop do not matter, and a reply without a link is refused by name."""
    models = coordination_models
    case, ref = attempt_pin(bridge, open_order, models)
    lead = f"I called. The customer asked for delivery at {CHANGED_ADDRESS}, this is the pin:"
    models.queue(
        "write_report",
        {
            "problem_clear": True,
            "record_and_delay": f"The order record shows {RECORDED_ADDRESS}.",
            "agreement": "None.",
            "driver_account": "The old pin took the driver to 8 Mill Lane.",
            "customer_account": "The customer asked for a new address, according to the driver.",
            "cause": "The driver followed an old pin.",
            "this_trip": "The driver still has the parcel.",
            "requests_and_results": "The driver called the customer and learned the new address.",
            "limits": "The order change requires approval.",
            "decision_needed": "Approve or decline the change.",
            "suggestion": "Decide where to deliver.",
            "if_no_response": "Keep the parcel at the branch.",
        },
    )
    queue_from_case(
        models,
        lead,
        lambda number: act(
            "report_to_manager",
            confirmed_pin=pin_args(
                number, f"{lead} {PASTED_CONFIRMATION}.", f"{CHANGED_ADDRESS}.", entrance=None
            ),
        ),
    )
    first_send = len(bridge[3])
    pin_reply(bridge, DRIVER_PHONE, ref, "wamid.changed", f"{lead}\n{PASTED_CONFIRMATION}")
    payload = next(m for m in bridge[3][first_send:] if m["to"] == MANAGER_PHONE)
    body = payload["text"]["body"]
    assert f"Approve or decline delivery at {CHANGED_ADDRESS}. " in body
    assert f"\n{PASTED_CONFIRMATION}\n" in body
    (proposal,) = bridge[1].coordinator.store.case_proposals(MERCHANT, case.case_id)
    assert proposal.state == "pending"


@pytest.mark.parametrize("bridge", ["points"], indirect=True)
def test_a_pin_cited_from_a_reply_without_a_link_says_so(bridge, open_order, coordination_models):
    models = coordination_models
    case, ref = attempt_pin(bridge, open_order, models)
    quote = f"Yes, that's the customer's exact pin for {CHANGED_ADDRESS}."
    clarification = "Could you send the customer's pin again?"
    queue_from_case(
        models,
        quote,
        lambda number: act(
            "report_to_manager",
            confirmed_pin=pin_args(number, quote, CHANGED_ADDRESS, entrance=None),
        ),
    )
    models.queue("decide", on("new: pin link", "parcel_holder", clarification))
    pin_reply(bridge, DRIVER_PHONE, ref, "wamid.yes", quote)
    store = bridge[1].coordinator.store
    (refused,) = [
        e.data
        for e in store.case_trace(MERCHANT, case.case_id)
        if e.kind == "action_result" and e.data["tool"] == "report_to_manager"
    ]
    assert refused["outcome"] == "refused"
    assert "has no map link" in refused["detail"]


@pytest.mark.parametrize("bridge", ["points"], indirect=True)
@pytest.mark.parametrize("problem", ["ambiguous", "wrong-case", "attempted"])
def test_unusable_pin_uses_case_clarification(
    bridge, open_order, coordination_models, problem, record_property
):
    models = coordination_models
    case, ref = attempt_pin(bridge, open_order, models)
    store = bridge[1].coordinator.store
    quote = f"The customer confirmed {RECORDED_ADDRESS} at the {ENTRANCE}."
    if problem == "wrong-case":
        other, other_ref = open_order()
        pin_reply(bridge, DRIVER_PHONE, other_ref, "wamid.other", f"{quote} {PASTED_CONFIRMATION}")
        (foreign,) = case_replies(store, other)
        number = next(
            e.data["number"]
            for e in store.case_trace(MERCHANT, other.case_id)
            if e.kind == "open_message_identity" and e.data["message_id"] == str(foreign.message_id)
        )
        inbound = "I heard back, but I still need to check which pin is right."
    elif problem == "attempted":
        (attempt,) = case_replies(store, case)
        number = next(
            e.data["number"]
            for e in store.case_trace(MERCHANT, case.case_id)
            if e.kind == "open_message_identity" and e.data["message_id"] == str(attempt.message_id)
        )
        inbound = f"{quote} {PASTED_CONFIRMATION}"
    else:
        number = None
        inbound = f"{quote} {PASTED_CONFIRMATION} {ATTEMPTED_LINK}"

    clarification = "Which exact pin did the customer confirm for this order?"

    def relay(source_number):
        return act(
            "request_call",
            point="new: retry",
            request="Please try this pin.",
            confirmed_pin=pin_args(source_number, quote),
        )

    ask_to_clarify = on("new: pin clarification", "parcel_holder", clarification)
    if number is None:

        def refused_then_ask(source_number):
            models.queue("decide", ask_to_clarify)
            return relay(source_number)

        queue_from_case(models, quote, refused_then_ask)
    else:
        models.queue("decide", relay(number), ask_to_clarify)
    first_send = len(bridge[3])
    pin_reply(bridge, DRIVER_PHONE, ref, "wamid.unclear", inbound)
    (payload,) = bridge[3][first_send:]
    assert payload["to"] == DRIVER_PHONE
    body = payload["text"]["body"]
    assert clarification in body
    assert ATTEMPTED_LINK not in body and PASTED_CONFIRMATION not in body
    refused = [
        e.data
        for e in store.case_trace(MERCHANT, case.case_id)
        if e.kind == "action_result" and e.data["tool"] == "request_call"
    ]
    assert len(refused) == 1 and refused[0]["outcome"] == "refused"
    record_property("m191_meta_payload", json.dumps(payload, ensure_ascii=False))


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
