"""SN2 shared number: when staff write to a person from the agent's number, the agent steps
back for that person only, and returns on hand-back, a menu choice or after the quiet period.
Stand-in tasks; real front door, outbox and SQLite. No model or provider calls."""

import asyncio
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_front_door import MERCHANT, Coordination, Task

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import FrontDoor, Incoming
from wasel_core.conversation.outbox import MerchantOutbox
from wasel_core.conversation.topics import BurstTimings, TakeoverTimings, TopicKind, person_key
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.messaging import MessageRecipient, TextMessage
from wasel_core.memory.database import SCHEMA_VERSION, SQLiteDatabase
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_runtime.front_door import FrontDoorRuntime

OTHER = MessageRecipient(channel=SourceChannel.WHATSAPP, recipient_reference="synthetic:m2")


@pytest.fixture
def world(tmp_path):
    path = tmp_path / "app.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    memory = SQLiteTopicMemory(SQLiteDatabase(path, dataset="synthetic"))
    w = SimpleNamespace(memory=memory, n=0, path=path)
    w.now = datetime(2026, 11, 17, 9, tzinfo=UTC)
    w.channel = RecordingMessagingAdapter()
    w.order, w.coordination = Task("Order"), Coordination()
    w.outbox = MerchantOutbox(w.channel, memory, lambda: w.now)

    def door():
        return FrontDoor(
            memory,
            w.channel,
            {TopicKind.ORDER: w.order, TopicKind.PICKUP: Task("Pickup")},
            w.coordination,
            lambda: w.now,
            outbox=w.outbox,
            bursts=BurstTimings(),
            takeover=TakeoverTimings(),
        )

    w.door, w.new_door = door(), door

    def send(text="", person=MERCHANT, **fields):
        w.n += 1
        fields.setdefault("dedupe_key", f"in-{w.n}")
        return asyncio.run(w.door.receive(Incoming(person=person, text=text, **fields))).route

    def staff(text, person=MERCHANT, message_id=None):
        w.n += 1
        return asyncio.run(w.door.staff_wrote(person, text, message_id or f"staff-{w.n}")).route

    def later(**delta):
        w.now += timedelta(**delta)
        asyncio.run(w.door.run_bursts())
        return asyncio.run(w.door.run_due())

    w.send, w.staff, w.later = send, staff, later
    w.texts = lambda: [(m.recipient.recipient_reference, m.text) for m in w.channel.messages]
    return w


def test_after_a_staff_message_the_agent_stays_quiet_for_that_person_only(world):
    world.send(menu=TopicKind.ORDER)
    world.send(menu=TopicKind.ORDER, person=OTHER)
    said = len(world.texts())
    assert world.staff("Hello, this is Rami from the office") == "staff_took_over"
    assert world.send("ok thanks, when will the driver come?") == "staff_holding"  # N3
    assert world.send(choice="topic:continue") == "staff_holding"  # N4: a tap is held too
    world.later(seconds=30)
    assert len(world.texts()) == said and world.order.seen == []  # nothing said or interpreted
    assert world.memory.kept_for_staff(MERCHANT) == ("ok thanks, when will the driver come?", "")
    assert world.memory.staff_messages(MERCHANT) == ("Hello, this is Rami from the office",)  # N9
    # N2: someone else still talks to the agent.
    assert world.send("Name is Rana", person=OTHER) == "held"
    world.later(seconds=7)
    assert world.order.seen == ["Name is Rana"]
    assert world.memory.active(MERCHANT) is not None  # N5: the unfinished order is kept


def test_text_waiting_for_its_burst_is_kept_for_staff_not_interpreted(world):
    world.send(menu=TopicKind.ORDER)
    assert world.send("can someone call me") == "held"
    world.staff("Calling you now")
    world.later(seconds=30)
    assert world.order.seen == [] and not world.memory.pending(MERCHANT)
    assert world.memory.kept_for_staff(MERCHANT) == ("can someone call me",)


def test_a_menu_choice_brings_the_agent_back(world):
    world.staff("Hello from the office")
    assert world.send(menu=TopicKind.ORDER) == "started"  # N4
    assert world.memory.staff_until(MERCHANT) is None
    assert world.send("Name is Rana") == "held"
    world.later(seconds=7)
    assert world.order.seen == ["Name is Rana"]


def test_hand_back_returns_the_agent_without_speaking_or_replaying(world):
    world.send(menu=TopicKind.ORDER)
    world.staff("Hello from the office")
    world.send("written to staff")
    said = len(world.texts())
    assert asyncio.run(world.door.hand_back(MERCHANT)).route == "handed_back"
    world.later(seconds=30)
    assert len(world.texts()) == said and world.order.seen == []  # N7, N8
    assert world.send("Name is Rana") == "held"
    world.later(seconds=7)
    assert world.order.seen == ["Name is Rana"]
    assert asyncio.run(world.door.hand_back(MERCHANT)).route == "not_held"


def test_the_agent_returns_after_two_quiet_hours_and_each_staff_message_restarts_them(world):
    world.staff("first")
    world.later(hours=1, minutes=59)
    world.staff("second")  # restarts the two hours
    world.later(hours=1, minutes=59)
    assert world.send("still with staff") == "staff_holding"
    world.later(minutes=2)
    assert world.memory.staff_until(MERCHANT) is None  # N7: handed back by the timer
    assert world.send("hello") == "held"
    world.later(seconds=7)
    assert world.texts()[-1][1].startswith("Please choose what you need from the menu.")


def test_time_running_out_is_noticed_on_the_next_message_even_without_the_timer(world):
    world.staff("hello")
    world.now += timedelta(hours=2, seconds=1)
    assert world.send("hello again") == "held"
    assert world.memory.staff_until(MERCHANT) is None


def test_coordination_messages_wait_during_a_takeover_and_go_out_at_hand_back(world):
    world.staff("Hello from the office")
    question = TextMessage(message_reference=uuid4(), recipient=MERCHANT, text="Order 7: why late?")
    result = asyncio.run(world.outbox.send_text(question))
    assert result.provider_reference.startswith("held:") and world.texts() == []  # N6, no notice
    asyncio.run(world.door.hand_back(MERCHANT))
    assert world.texts() == [(MERCHANT.recipient_reference, "Order 7: why late?")]
    assert world.coordination.restarted == 1


def test_order_results_still_reach_the_person_during_a_takeover(world):
    topic = world.memory.topic(_closed_order(world))
    world.staff("Hello from the office")
    asyncio.run(
        world.door.report_result(
            "order-1",
            "Your order is confirmed.",
            state="created",
            message_reference=uuid4(),
        )
    )
    assert world.texts()[-1][1] == "New order · طلب جديد\n\nYour order is confirmed."
    assert world.memory.staff_until(MERCHANT) is not None and topic is not None


def _closed_order(world):
    routed = asyncio.run(
        world.door.receive(
            Incoming(person=MERCHANT, text="", dedupe_key="menu-1", menu=TopicKind.ORDER)
        )
    )
    world.memory.await_result("order-1", routed.topic_id)
    asyncio.run(world.door.receive(Incoming(person=MERCHANT, text="done", dedupe_key="d-1")))
    asyncio.run(world.door.run_bursts(force=True))
    return routed.topic_id


def test_manual_pause_works_when_the_channel_reports_nothing(world):
    assert asyncio.run(world.door.pause(MERCHANT)).route == "staff_took_over"
    assert world.send("hello") == "staff_holding"
    assert world.memory.staff_messages(MERCHANT) == ()


def test_repeated_staff_message_and_repeated_delivery_are_recorded_once(world):
    assert world.staff("hello", message_id="s-1") == "staff_took_over"
    assert world.staff("hello", message_id="s-1") == "duplicate"
    assert world.send("hi", dedupe_key="same") == "staff_holding"
    assert world.send("hi", dedupe_key="same") == "duplicate"
    assert world.memory.kept_for_staff(MERCHANT) == ("hi",)


def test_a_takeover_survives_a_restart(world):
    world.staff("hello")
    world.door = world.new_door()
    assert world.send("are you there") == "staff_holding"


def test_without_takeover_settings_staff_events_are_refused(world):
    door = FrontDoor(
        world.memory,
        world.channel,
        {TopicKind.ORDER: world.order},
        world.coordination,
        lambda: world.now,
    )
    with pytest.raises(ValueError, match="not configured"):
        asyncio.run(door.staff_wrote(MERCHANT, "hello", "s-1"))


def test_schema21_upgrade_adds_staff_tables(tmp_path):
    path = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    with sqlite3.connect(path) as con:
        con.execute("INSERT INTO topic_people (person,language) VALUES ('whatsapp:p','ar')")
        con.execute("DROP TABLE frinzo_events")
        con.execute("DROP TABLE frinzo_sends")
        con.execute("DROP TABLE frinzo_apologies")
        con.execute("DROP TABLE company_connection_state")
        con.execute("DROP TABLE company_feed_gaps")
        con.execute("DROP TABLE company_feed_events")
        con.execute("DROP TABLE company_feed_positions")
        con.execute("DROP TABLE turn_failures")
        con.execute("ALTER TABLE topic_people DROP COLUMN team_since")
        con.execute("ALTER TABLE topic_pending DROP COLUMN tried_at")
        con.execute("DROP TABLE operations_actions")
        con.execute("ALTER TABLE jobs DROP COLUMN reason")
        con.execute("ALTER TABLE jobs DROP COLUMN claim")
        con.execute("ALTER TABLE jobs DROP COLUMN resends")
        con.execute("DROP TABLE staff_messages")
        con.execute("DROP TABLE staff_inbound")
        con.execute("ALTER TABLE topic_people DROP COLUMN staff_until")
        con.execute("PRAGMA user_version=21")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute("SELECT language, staff_until FROM topic_people").fetchone() == (
            "ar",
            None,
        )
        assert con.execute("SELECT COUNT(*) FROM staff_inbound").fetchone()[0] == 0


def test_flush_moves_pending_text_to_staff_when_staff_holding(world):
    world.send(menu=TopicKind.ORDER)
    said = len(world.texts())
    world.memory.hold_inbound(MERCHANT, "race-1", "late burst message", None, world.now)
    world.memory.set_staff_until(MERCHANT, world.now + timedelta(hours=2))
    assert world.later(seconds=30) == 0
    assert asyncio.run(world.door.flush_person(MERCHANT)) is False
    assert world.order.seen == []
    assert len(world.texts()) == said
    assert world.memory.pending(MERCHANT) == ()
    assert world.memory.kept_for_staff(MERCHANT) == ("late burst message",)


def test_concurrent_burst_arrivals_and_takeover_never_reply_through_agent(world):
    runtime = FrontDoorRuntime(world.door, max_turn_workers=6)
    try:
        for i in range(10):
            person = MessageRecipient(
                channel=SourceChannel.WHATSAPP, recipient_reference=f"synthetic:race-{i}"
            )
            assert (
                runtime.receive(
                    Incoming(person=person, text="", dedupe_key=f"m-{i}", menu=TopicKind.ORDER)
                ).route
                == "started"
            )
            said_before = len(world.texts())
            barrier = threading.Barrier(4, timeout=5)
            errors: list[BaseException] = []

            def send_text(idx: int, target=person, round_id=i, gate=barrier, err=errors):
                try:
                    gate.wait()
                    runtime.receive(
                        Incoming(
                            person=target,
                            text=f"burst-{round_id}-{idx}",
                            dedupe_key=f"txt-{round_id}-{idx}",
                        )
                    )
                except BaseException as exc:  # pragma: no cover
                    err.append(exc)

            def take_over(target=person, round_id=i, gate=barrier, err=errors):
                try:
                    gate.wait()
                    if round_id % 2 == 0:
                        runtime.staff_wrote(target, "Office taking over", f"st-{round_id}")
                    else:
                        runtime.pause(target)
                except BaseException as exc:  # pragma: no cover
                    err.append(exc)

            threads = [
                threading.Thread(target=take_over),
                *(threading.Thread(target=send_text, args=(j,)) for j in range(3)),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            assert not errors
            assert all(not t.is_alive() for t in threads)
            assert runtime.run_bursts(force=True) == 0
            assert world.order.seen == []
            assert len(world.texts()) == said_before
            assert world.memory.pending(person) == ()
            assert sorted(world.memory.kept_for_staff(person)) == [
                f"burst-{i}-0",
                f"burst-{i}-1",
                f"burst-{i}-2",
            ]
            assert person_key(person) in {person_key(p) for p, _ in world.memory.staff_holds()}
    finally:
        runtime.close()
