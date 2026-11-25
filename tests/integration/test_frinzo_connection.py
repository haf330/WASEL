"""FZ1–FZ8: WASEL's messages through Frinzo, in WASEL's proposed format, against a pretend
Frinzo that fails on purpose. Scripted model answers, the local simulator and real SQLite;
no Frinzo, model or network calls."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_service import Model

from wasel_core.domain.messaging import MessageRecipient, TextMessage
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.frinzo.channel import APOLOGY, FrinzoChannel
from wasel_runtime.frinzo.fake import PretendFrinzo, PretendFrinzoTransport
from wasel_runtime.http import create_app
from wasel_runtime.operations import Operations
from wasel_runtime.operations_page import render
from wasel_runtime.service import UNKNOWN_SENDER, Service
from wasel_runtime.settings import FrinzoSettings

MERCHANT = "fixture-merchant-sender"


@pytest.fixture
def world(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    database = SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    now = {"t": datetime(2026, 11, 18, 12, tzinfo=UTC)}
    frinzo = PretendFrinzo(clock=lambda: now["t"])
    settings = FrinzoSettings(base_url="http://frinzo.test", business_number_id="TEST_NUMBER")
    channel = FrinzoChannel(
        database,
        settings,
        token=frinzo.token,
        secret=frinzo.secret,
        clock=lambda: now["t"],
        transport=PretendFrinzoTransport(frinzo),
    )
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    service.frinzo = channel
    app = create_app(
        service, secret="invented-test-secret-0001", channel=channel, manage=False, frinzo=channel
    )
    client = TestClient(app)

    def post(event, **options):
        body, headers = frinzo.signed(event, **options)
        return client.post("/integrations/frinzo/events", content=body, headers=headers)

    def texts(person=MERCHANT):
        return [
            r["request"]["text"]
            for r in frinzo.sent.values()
            if r["request"]["recipient_reference"] == person
        ]

    return type(
        "World",
        (),
        dict(
            frinzo=frinzo,
            channel=channel,
            service=service,
            now=now,
            post=staticmethod(post),
            texts=staticmethod(texts),
            client=client,
        ),
    )


def send(world, text="Hello"):
    import asyncio

    request = TextMessage(
        message_reference=uuid4(),
        recipient=MessageRecipient(channel="whatsapp", recipient_reference=MERCHANT),
        text=text,
    )
    return asyncio.run(world.channel.send_text(request))


def test_an_accepted_send_is_saved_with_frinzos_id(world):
    result = send(world)
    assert result.status == "accepted" and result.provider_reference.startswith("frinzo-out-")
    assert world.channel.sent()[0]["reference"] == result.provider_reference
    assert world.channel.problems()["sends"] == []


def test_numbers_on_arabic_lines_reach_frinzo_in_reading_order(world):
    # Owner, 2026-11-25: "03 000111" must not show as "000111 03" in Arabic.
    send(world, "• Phone: 03 000111\n• الهاتف: 03 000111")
    assert world.texts() == ["• Phone: 03 000111\n• الهاتف: \u200e03 000111\u200e"]


def test_a_refusal_is_failed_and_listed(world):
    world.frinzo.faults.send = [422]
    result = send(world)
    assert result.status == "failed" and "422" in result.reason
    assert world.channel.sent() == [] and world.frinzo.sent == {}
    assert world.channel.problems()["sends"][0]["status"] == "failed"


def test_try_later_then_not_found_is_sent_once_more_with_the_same_reference(world):
    world.frinzo.faults.send = [503]
    result = send(world)
    assert result.status == "accepted" and len(world.frinzo.sent) == 1
    assert (
        world.frinzo.requests.count(
            "GET /v1/messages/by-client-reference/" + next(iter(world.frinzo.sent))
        )
        == 1
    )


def test_a_lost_answer_is_checked_and_never_sent_twice(world):
    world.frinzo.faults.lose_answer = 1
    result = send(world)
    assert result.status == "accepted" and len(world.frinzo.sent) == 1
    assert [r for r in world.frinzo.requests if r.startswith("POST")] == ["POST /v1/messages"]


def test_a_lost_answer_that_cannot_be_checked_is_unknown_and_listed(world):
    world.frinzo.faults.lose_answer = 1
    world.frinzo.faults.lookup = [503]
    result = send(world)
    assert result.status == "unknown" and "could not confirm" in result.reason
    assert len(world.frinzo.sent) == 1  # it did go out; WASEL did not resend it
    assert [r for r in world.frinzo.requests if r.startswith("POST")] == ["POST /v1/messages"]
    page = render(Operations(world.service).view(), token="t")
    assert "Frinzo messages" in page and "unknown" in page


def test_two_dropped_sends_end_unknown_after_one_retry(world):
    world.frinzo.faults.send = [0, 0]
    result = send(world)
    assert result.status == "unknown" and "after one retry" in result.reason
    assert world.frinzo.sent == {}


def test_events_need_the_signature_and_repeats_are_ignored(world):
    event = world.frinzo.incoming(MERCHANT, "hello")
    assert world.post(event, secret="someone-else").status_code == 401
    assert world.post(event).json() == {"event_id": event["event_id"], "status": "received"}
    assert world.post(event).json()["status"] == "duplicate"
    world.service.runtime.run_bursts(force=True)  # plain text waits for its burst
    assert len(world.texts()) == 1  # one menu reply for one message


def test_the_menu_choice_starts_an_order_and_the_reply_goes_through_frinzo(world):
    world.post(world.frinzo.incoming(MERCHANT, choice="wasel-menu:order"))
    assert "Please send the order details" in world.texts()[-1]


def test_unknown_people_get_the_usual_reply(world):
    world.post(world.frinzo.incoming("someone-unknown", choice="wasel-menu:order"))
    assert world.texts("someone-unknown") == [UNKNOWN_SENDER]


def test_old_messages_are_left_for_staff_and_late_ones_get_an_apology(world):
    old = world.now["t"] - timedelta(hours=25)
    world.post(world.frinzo.incoming(MERCHANT, choice="wasel-menu:order", occurred_at=old))
    assert world.texts() == []
    assert world.channel.problems()["left_for_staff"][0]["outcome"].startswith("too_old")
    late = world.now["t"] - timedelta(hours=2)
    world.post(world.frinzo.incoming(MERCHANT, choice="wasel-menu:order", occurred_at=late))
    said = world.texts()
    assert said[0] == APOLOGY and "Please send the order details" in said[1]
    world.post(world.frinzo.incoming(MERCHANT, "Rana Khoury"))
    world.service.runtime.run_bursts(force=True)
    assert APOLOGY not in world.texts()[2:]  # once only


def test_a_photo_is_left_for_staff(world):
    world.post(world.frinzo.incoming(MERCHANT, kind="image"))
    assert world.texts() == []
    assert world.channel.problems()["left_for_staff"][0]["outcome"].startswith("unsupported")


def test_a_staff_message_pauses_wasel_but_an_echo_of_its_own_does_not(world):
    result = send(world, "From WASEL")
    world.post(
        world.frinzo.staff_sent(MERCHANT, "From WASEL", message_id=result.provider_reference)
    )
    assert (
        world.service.memory.staff_until(
            MessageRecipient(channel="whatsapp", recipient_reference=MERCHANT)
        )
        is None
    )
    world.post(world.frinzo.staff_sent(MERCHANT, "I am checking this with the branch."))
    assert (
        world.service.memory.staff_until(
            MessageRecipient(channel="whatsapp", recipient_reference=MERCHANT)
        )
        is not None
    )


def test_assignments_are_only_recorded(world):
    response = world.post(world.frinzo.assignment(MERCHANT, "staff"))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "received"
    assert (
        world.service.memory.staff_until(
            MessageRecipient(channel="whatsapp", recipient_reference=MERCHANT)
        )
        is None
    )


def test_a_failed_delivery_is_saved_and_listed(world):
    send(world)
    reference = next(iter(world.frinzo.sent))
    world.post(world.frinzo.status(reference, "failed", "131047: outside the 24-hour window"))
    [listed] = world.channel.problems()["sends"]
    assert listed["status"] == "failed" and "131047" in listed["reason"]


def test_a_received_event_is_handled_after_a_restart(world):
    event = world.frinzo.incoming(MERCHANT, choice="wasel-menu:order")
    body, headers = world.frinzo.signed(event)
    assert world.channel.receive(body, headers["X-Frinzo-Signature"])["status"] == "received"
    assert world.texts() == []  # saved, not yet handled (as if the process stopped here)
    assert world.channel.handle_saved(world.service) == 1
    assert "Please send the order details" in world.texts()[-1]
    assert world.channel.handle_saved(world.service) == 0


def test_frinzo_sends_are_traced_with_their_check_and_result(world, tmp_path):
    """Tracing 2c: a lost answer is checked once; an unconfirmed send is named for staff."""
    from wasel_runtime.tracing import configure

    handle = configure(tmp_path / "spans.sqlite3", batch=False)
    try:
        world.frinzo.faults.lose_answer = 1
        world.frinzo.faults.lookup = [503]
        assert send(world).status == "unknown"
        assert send(world).status == "accepted"
        lost, fine = sorted(handle.store.recent(), key=lambda s: (s["start_ns"], s["seq"]))
    finally:
        handle.stop()
    assert lost["name"] == "frinzo_send" and lost["failure_code"] == "channel.delivery_unknown"
    assert lost["attributes"]["wasel.failure.who"] == "staff"
    assert [e["name"] for e in lost["events"]] == ["unclear_answer_checked"]
    assert fine["result"] == "ok" and fine["attributes"]["wasel.send_status"] == "accepted"
