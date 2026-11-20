"""Coordination messages that may not have arrived are shown on the operations view and
counted on /health; staff may resend each once or mark it as sent. Nothing is resent
automatically. Scripted model answers, the local simulator, recorded messaging and real
SQLite; no model or provider calls."""

import threading
from uuid import uuid4

import pytest
from test_coordination_records import DRIVER
from test_coordination_staff import seed
from test_service_coordination import FIRST, HOLDER, world  # noqa: F401  (fixture)

from wasel_core.conversation.topics import person_key
from wasel_core.domain.coordination import OutboundMessage
from wasel_core.domain.messaging import MessageSendResult
from wasel_core.domain.records import utc_now
from wasel_runtime.operations import Operations
from wasel_runtime.operations_page import render


class Crash(BaseException):
    """The process dies in the middle of a send (not an ordinary error)."""


def break_sends_to(world, who, behaviour):  # noqa: F811
    """Sends to `who` crash, raise or fail; other people's messages go out as usual."""
    messaging = world.service.messaging
    original = messaging.send_text

    async def send_text(request):
        if request.recipient != who:
            return await original(request)
        if behaviour == "failed":
            return MessageSendResult(
                message_reference=request.message_reference,
                input_fingerprint=request.fingerprint(),
                status="failed",
                recorded_at=utc_now(),
                reason="Invented failure",
            )
        raise behaviour

    messaging.send_text = send_text
    return lambda: setattr(messaging, "send_text", original)


def ask_the_driver(world, behaviour):  # noqa: F811
    """A delay case asks the driver its first question while that send is broken."""
    number = seed(world.company, DRIVER, "delay")
    restore = break_sends_to(world, HOLDER, behaviour)
    try:
        world.service.coordinate_once()
    except Crash:
        pass
    restore()
    return number


def to_driver(world):  # noqa: F811
    store = world.service.coordinator.store
    thread = store.find_thread(HOLDER)
    return [m for m in store.thread_messages(thread.thread_id) if isinstance(m, OutboundMessage)]


def operations_for(world):  # noqa: F811
    operations = Operations(world.service)
    operations.do = lambda action, target, action_id=None: operations.act(
        action_id=action_id or str(uuid4()),
        actor="Fixture Staff",
        action=action,
        target=target,
    )
    return operations


@pytest.fixture
def ops(world):  # noqa: F811
    return operations_for(world)


def test_a_case_message_cut_off_by_a_crash_is_listed_counted_and_resent_once(world):  # noqa: F811
    number = ask_the_driver(world, Crash())
    [claimed] = to_driver(world)
    assert claimed.state == "claimed" and FIRST in claimed.request.text
    assert not any(FIRST in text for text in world.sent(HOLDER))
    # The service restarts. Nothing is sent again on its own.
    world.build()
    world.service.coordinate_once()
    assert not any(FIRST in text for text in world.sent(HOLDER))
    ops = operations_for(world)
    [stuck] = ops.view()["unsent_coordination"]
    assert stuck["id"] == str(claimed.message_id)
    assert stuck["person"] == HOLDER.recipient_reference and stuck["role"] == "parcel_holder"
    assert stuck["orders"] == [number] and FIRST in stuck["message"]
    assert stuck["reason"] == "stopped_while_sending" and stuck["resend_of"] is None
    assert stuck["actions"] == ["resend_message", "mark_sent"]
    assert world.service.health()["unsent_coordination_messages"] == 1
    assert ops.do("resend_message", stuck["id"])["result"] == "done"
    assert sum(FIRST in text for text in world.sent(HOLDER)) == 1
    assert ops.view()["unsent_coordination"] == []
    assert world.service.health()["unsent_coordination_messages"] == 0
    assert ops.do("resend_message", stuck["id"])["result"].startswith("refused")
    assert ops.do("mark_sent", stuck["id"])["result"].startswith("refused")
    assert sum(FIRST in text for text in world.sent(HOLDER)) == 1
    original, resent = [m for m in to_driver(world) if FIRST in m.request.text]
    assert original.state == "claimed" and resent.state == "sent"
    assert resent.dedupe_key == f"resend:{claimed.message_id}"
    assert resent.request.text == claimed.request.text
    assert [a["action"] for a in ops.view()["actions"]] == [
        "mark_sent",
        "resend_message",
        "resend_message",
    ]


def test_an_unknown_send_can_be_marked_as_sent_and_nothing_goes_out(world, ops):  # noqa: F811
    ask_the_driver(world, OSError("invented outage"))
    messages = to_driver(world)
    assert {m.state for m in messages} == {"unknown"}
    listed = ops.view()["unsent_coordination"]
    assert len(listed) == len(messages) == world.service.health()["unsent_coordination_messages"]
    stuck = next(s for s in listed if FIRST in s["message"])
    assert stuck["reason"] == "delivery_unknown" and "OSError" in stuck["detail"]
    assert stuck["actions"] == ["resend_message", "mark_sent"]
    sent = len(world.service.messaging.messages)
    assert ops.do("mark_sent", stuck["id"])["result"] == "done"
    assert len(world.service.messaging.messages) == sent
    left = [s["id"] for s in ops.view()["unsent_coordination"]]
    assert left == [s["id"] for s in listed if s is not stuck]
    assert ops.do("mark_sent", stuck["id"])["result"].startswith("refused")
    assert ops.do("resend_message", stuck["id"])["result"].startswith("refused")
    assert world.service.health()["unsent_coordination_messages"] == len(messages) - 1


def test_a_failed_send_offers_one_resend_and_a_lost_resend_only_mark_as_sent(world, ops):  # noqa: F811
    ask_the_driver(world, "failed")
    stuck = next(s for s in ops.view()["unsent_coordination"] if FIRST in s["message"])
    assert stuck["reason"] == "send_failed" and stuck["actions"] == ["resend_message"]
    assert ops.do("mark_sent", stuck["id"])["result"].startswith("refused")
    restore = break_sends_to(world, HOLDER, OSError("invented outage"))
    result = ops.do("resend_message", stuck["id"])["result"]
    restore()
    assert result.startswith("failed")
    listed = ops.view()["unsent_coordination"]
    assert stuck["id"] not in [s["id"] for s in listed]
    [resent] = [s for s in listed if s["resend_of"] == stuck["id"]]
    assert resent["reason"] == "delivery_unknown" and resent["actions"] == ["mark_sent"]
    assert FIRST in resent["message"]
    assert ops.do("resend_message", resent["id"])["result"].startswith("refused")
    assert ops.do("mark_sent", resent["id"])["result"] == "done"
    assert resent["id"] not in [s["id"] for s in ops.view()["unsent_coordination"]]


def test_a_message_being_sent_right_now_is_not_listed(world, ops):  # noqa: F811
    ask_the_driver(world, Crash())
    held, release = threading.Event(), threading.Event()

    def busy():
        with world.service.person_locks.hold(person_key(HOLDER)):
            held.set()
            release.wait(10)

    worker = threading.Thread(target=busy)
    worker.start()
    try:
        assert held.wait(10)
        assert ops.view()["unsent_coordination"] == []
        assert world.service.health()["unsent_coordination_messages"] == 0
    finally:
        release.set()
        worker.join(10)
    assert len(ops.view()["unsent_coordination"]) == 1


def test_the_page_shows_the_message_and_its_two_buttons(world, ops):  # noqa: F811
    ask_the_driver(world, Crash())
    page = render(ops.view(), token="t")
    assert "Coordination messages that may not have arrived" in page
    assert FIRST in page and "Resend once" in page and "Mark as sent" in page
    assert 'value="resend_message"' in page and 'value="mark_sent"' in page
