"""MB1 message bursts: text held and handled together, taps at once, stale replies skipped,
and no confirmation while a newer message waits. Stand-in tasks and scripted model
transport; real front door, SQLite and order-turn code. No model or provider calls."""

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_front_door import MERCHANT, Coordination, Task
from test_intake_reply_boundary import host_for
from test_semantic_intake import report
from test_single_order_intake import flow as intake_flow
from test_single_order_intake import ready

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import CONTINUE, FrontDoor, Incoming
from wasel_core.conversation.topics import (
    BurstTimings,
    HeldMessage,
    NewerMessage,
    TaskReply,
    TopicKind,
    person_key,
)
from wasel_core.memory.database import SCHEMA_VERSION, SQLiteDatabase
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_runtime.front_door import FrontDoorRuntime
from wasel_runtime.intake_turn import run_turn
from wasel_runtime.order_task import OrderTask

flow = intake_flow


class Bursty(Task):
    """Stand-in task that takes a burst as separate messages and can act during a turn."""

    def __init__(self, name):
        super().__init__(name)
        self.bursts, self.during, self.reply = [], None, None

    async def receive_many(self, topic, messages):
        self.bursts.append(messages)
        if self.during:
            self.during()
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("synthetic failure")
        if self.reply:
            return self.reply(messages)
        return TaskReply(texts=(f"{self.name} got {len(messages)}",))


@pytest.fixture
def world(tmp_path):
    path = tmp_path / "app.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    memory = SQLiteTopicMemory(SQLiteDatabase(path, dataset="synthetic"))
    w = SimpleNamespace(memory=memory, path=path, n=0)
    w.now = datetime(2026, 11, 16, 9, tzinfo=UTC)
    w.channel = RecordingMessagingAdapter()
    w.order, w.pickup, w.coordination = Bursty("Order"), Task("Pickup"), Coordination()

    def door():
        return FrontDoor(
            memory,
            w.channel,
            {TopicKind.ORDER: w.order, TopicKind.PICKUP: w.pickup},
            w.coordination,
            lambda: w.now,
            bursts=BurstTimings(),
        )

    w.door = door()
    w.new_door = door

    def send(text="", **fields):
        w.n += 1
        fields.setdefault("dedupe_key", f"in-{w.n}")
        return asyncio.run(w.door.receive(Incoming(person=MERCHANT, text=text, **fields)))

    def later(seconds):
        w.now += timedelta(seconds=seconds)
        return asyncio.run(w.door.run_bursts())

    def arrive(text):
        """A message that lands while a turn is running."""
        w.n += 1
        memory.hold_inbound(MERCHANT, f"in-{w.n}", text, None, w.now)

    w.send, w.later, w.arrive = send, later, arrive
    w.texts = lambda: [m.text for m in w.channel.messages]
    return w


def started(world, kind=TopicKind.ORDER):
    world.send(menu=kind)
    world.channel.messages.clear()


def test_messages_sent_in_a_row_become_one_turn_and_one_reply(world):
    started(world)
    assert [world.send(t).route for t in ("Name is Rana", "phone 03 111222", "Hamra")] == [
        "held"
    ] * 3
    assert world.later(3.9) == 0 and not world.order.bursts and not world.texts()
    assert world.later(0.2) == 1
    (burst,) = world.order.bursts
    assert [m.text for m in burst] == ["Name is Rana", "phone 03 111222", "Hamra"]
    assert [m.dedupe_key for m in burst] == ["in-2", "in-3", "in-4"]  # each kept apart (B4)
    assert all(isinstance(m, HeldMessage) for m in burst)
    assert world.texts() == ["New order / طلب جديد\nOrder got 3"]
    assert world.later(60) == 0 and not world.memory.pending(MERCHANT)


def test_each_message_restarts_the_wait_up_to_the_longest_wait(world):
    started(world)
    world.send("one")
    for n in range(9):  # a message every 3 seconds: the 4-second wait never ends
        assert world.later(3) == 0
        world.send(f"more {n}")
    assert world.later(2.9) == 0  # 29.9 s since the first message
    assert world.later(0.2) == 1  # B2: 30 s, handle what we have
    assert len(world.order.bursts[0]) == 10


def test_a_single_message_waits_only_the_short_wait(world):
    started(world)
    world.send("only one")
    assert world.later(7) == 1 and len(world.order.bursts[0]) == 1


def test_a_task_without_burst_support_gets_one_text_with_line_breaks(world):
    started(world, TopicKind.PICKUP)
    world.send("two parcels")
    world.send("after 3 pm")
    world.later(7)
    assert world.pickup.seen == ["two parcels\nafter 3 pm"]


def test_taps_and_menu_choices_skip_the_wait_after_held_text(world):
    started(world)
    world.send("Name is Rana")
    # B3: the menu choice is handled now, and the text sent just before it comes first.
    assert world.send(menu=TopicKind.PICKUP).route == "asked_continue_or_new"
    assert [len(b) for b in world.order.bursts] == [1]
    assert world.texts()[0].endswith("Order got 1") and "Continue it" in world.texts()[1]
    assert world.send(choice=CONTINUE).route == "continued"
    assert not world.memory.pending(MERCHANT)


def test_duplicate_delivery_is_held_once_and_a_restart_loses_nothing(world):
    started(world)
    assert world.send("hello", dedupe_key="same").route == "held"
    assert world.send("hello", dedupe_key="same").route == "duplicate"
    world.door = world.new_door()  # restart during the wait
    assert world.later(7) == 1
    assert [m.text for m in world.order.bursts[0]] == ["hello"]
    assert world.send("hello", dedupe_key="same").route == "duplicate"  # still after handling


def test_a_reply_made_stale_by_a_newer_message_is_not_sent_but_never_twice(world):
    started(world)
    world.order.during = lambda: world.arrive("and one more thing")
    world.send("first")
    world.later(7)
    assert not world.texts()  # B5: the merchant already wrote again
    world.later(7)  # the newer message's own turn; another one arrives during it too
    assert world.texts() == ["New order / طلب جديد\nOrder got 1"]
    world.later(7)
    assert len(world.texts()) == 1  # sending cleared the limit, so this stale one is skipped


@pytest.mark.parametrize("field", ["finished", "always"])
def test_records_and_closing_replies_are_always_sent(world, field):
    started(world)
    world.order.during = lambda: world.arrive("newer")
    world.order.reply = lambda messages: TaskReply(texts=("Summary",), **{field: True})
    world.send("first")
    world.later(7)
    assert world.texts()[0].endswith("Summary")


def test_a_task_that_stops_before_acting_gets_the_burst_again_with_the_newer_message(world):
    started(world)
    acted = []

    def reply(messages):
        if world.door.newer(MERCHANT):  # B6, about to do something that cannot be undone
            return TaskReply(superseded=True)
        acted.append([m.text for m in messages])
        return TaskReply(texts=("Done",), finished=True)

    world.order.reply = reply
    world.order.during = lambda: world.arrive("wait, change the price") if not acted else None
    world.send("yes")
    world.later(7)
    assert not acted and not world.texts()
    assert [m.text for m in world.memory.pending(MERCHANT)] == ["yes", "wait, change the price"]
    world.order.during = None
    world.later(7)
    assert acted == [["yes", "wait, change the price"]]


def test_a_failed_turn_keeps_its_messages_and_waits_for_the_next_message(world):
    started(world)
    world.order.fail_next = True
    world.send("first")
    assert world.later(7) == 1
    assert isinstance(world.door.burst_errors[MERCHANT], RuntimeError)
    assert world.later(60) == 0 and len(world.order.bursts) == 1  # no retry loop
    world.send("second")
    assert world.later(7) == 1
    assert [m.text for m in world.order.bursts[-1]] == ["first", "second"]
    assert MERCHANT not in world.door.burst_errors


def test_a_burst_is_split_only_where_its_messages_belong_to_different_work(world):
    started(world)
    world.send("pickup please", dedupe_key="x")
    world.later(7)
    old = asyncio.run(world.door.receive(Incoming(person=MERCHANT, text="x", dedupe_key="m")))
    assert old.route == "held"
    world.later(7)
    world.order.bursts.clear()
    world.coordination.owned.add("coordination-message")
    world.send("about that case", reply_to="coordination-message")
    world.send("and the order name is Rana")
    world.send("phone 03 111222")
    world.later(7)
    assert world.coordination.seen == [("about that case", "coordination-message", None)]
    assert [[m.text for m in b] for b in world.order.bursts] == [
        ["and the order name is Rana", "phone 03 111222"]
    ]


def test_coordination_gets_the_burst_as_one_text(world):
    world.coordination.open_cases = True
    world.send("he said tomorrow")
    world.send("before noon")
    world.later(7)
    assert world.coordination.seen == [("he said tomorrow\nbefore noon", None, None)]


def test_runtime_holds_text_without_waiting_for_a_running_turn(world):
    runtime = FrontDoorRuntime(world.door)
    try:
        started(world)
        event = Incoming(person=MERCHANT, text="hello", dedupe_key="rt-1")
        with runtime.person_locks.hold(person_key(MERCHANT)):  # a turn for this person is running
            done = []
            import threading

            thread = threading.Thread(target=lambda: done.append(runtime.receive(event)))
            thread.start()
            thread.join(2)
            assert done and done[0].route == "held"
        assert runtime.run_bursts(force=True) == 1 and len(world.order.bursts) == 1
    finally:
        runtime.close()


def test_without_burst_settings_text_is_handled_at_once(world):
    door = FrontDoor(
        world.memory,
        world.channel,
        {TopicKind.ORDER: world.order},
        world.coordination,
        lambda: world.now,
    )
    asyncio.run(
        door.receive(Incoming(person=MERCHANT, text="", dedupe_key="a", menu=TopicKind.ORDER))
    )
    routed = asyncio.run(door.receive(Incoming(person=MERCHANT, text="hi", dedupe_key="b")))
    assert routed.route == "task" and world.order.seen == ["hi"]


def test_schema18_upgrade_adds_held_messages(tmp_path):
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
        con.execute("DROP TABLE operations_actions")
        con.execute("DROP TABLE staff_messages")
        con.execute("DROP TABLE staff_inbound")
        con.execute("ALTER TABLE topic_people DROP COLUMN staff_until")
        con.execute("DROP TABLE channel_sent")
        con.execute("DROP TABLE jobs")
        con.execute("DROP TABLE topic_pending")
        con.execute("ALTER TABLE topic_people DROP COLUMN skipped_reply")
        con.execute("PRAGMA user_version=18")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute("SELECT COUNT(*) FROM topic_pending").fetchone()[0] == 0
        assert con.execute("SELECT language, skipped_reply FROM topic_people").fetchone() == (
            "ar",
            0,
        )


# The real order turn with scripted model transport.


class Scripted:
    """Returns one prepared proposal, then a fixed reply; records what the model was shown."""

    def __init__(self, proposal):
        self.proposal, self.contexts, self.reply_calls = proposal, [], 0

    def generate(self, messages, *, proposal, audit=False, **kwargs):
        if audit:
            request = json.loads(messages[-1]["content"])
            return {"content": report(request.get("request", request)).model_dump_json()}, {}
        if proposal:
            self.contexts.append(json.loads(messages[-1]["content"]))
            arguments = json.dumps(self.proposal | {"response_language": "en"})
            call = {
                "id": "p",
                "function": {"name": "propose_order_changes", "arguments": arguments},
            }
            return {"tool_calls": [call]}, {}
        self.reply_calls += 1
        return {"content": "Noted."}, {}


def summarised(flow):
    ready(flow)
    host = host_for(flow, Scripted({"changes": []}))
    state = run_turn(host, flow.intake, "Those are all the details.")
    assert state["review"]["status"] == "awaiting_approval"
    return state["review"]["summary"]["message_reference"]


def approval(reference, message_id, text):
    return {
        "changes": [],
        "review_decision": "approve",
        "review_reference": reference,
        "review_evidence": [{"message_id": message_id, "excerpt": text}],
    }


def test_order_turn_reads_a_burst_as_separate_source_messages(flow):
    ready(flow)
    evidence = [{"message_id": "m2", "excerpt": "Rana Khoury"}]
    endpoint = Scripted(
        {
            "changes": [
                {
                    "field": "customer_name",
                    "value": "Rana Khoury",
                    "kind": "correction",
                    "evidence": evidence,
                }
            ]
        }
    )
    state = run_turn(
        host_for(flow, endpoint),
        flow.intake,
        "that is the right spelling",
        ("The name is Rana Khoury", "not Synthetic Customer"),
    )
    assert not state["last_error"]
    merchant = [(m["id"], m["text"]) for m in state["transcript"] if m["role"] == "merchant"]
    assert merchant[-3:] == [
        ("m2", "The name is Rana Khoury"),
        ("m3", "not Synthetic Customer"),
        ("m4", "that is the right spelling"),
    ]
    assert endpoint.contexts[0]["request"]["current_turn_messages"] == ["m2", "m3", "m4"]
    assert flow.intake.details["customer_name"] == "Rana Khoury"  # cited from the first one


def test_single_message_turn_is_unchanged(flow):
    ready(flow)
    endpoint = Scripted({"changes": []})
    run_turn(host_for(flow, endpoint), flow.intake, "hello")
    assert "current_turn_messages" not in endpoint.contexts[0]["request"]


def test_approval_may_be_evidenced_by_any_message_of_the_burst(flow):
    reference = summarised(flow)
    endpoint = Scripted(approval(reference, "m3", "Yes"))
    state = run_turn(host_for(flow, endpoint), flow.intake, "thank you", ("Yes",))
    assert not state["last_error"] and state["review"]["status"] == "confirmed"


def test_approval_evidence_from_before_the_burst_is_still_refused(flow):
    reference = summarised(flow)
    endpoint = Scripted(approval(reference, "m2", "Those are all the details."))
    state = run_turn(host_for(flow, endpoint), flow.intake, "thank you", ("ok",))
    assert state["last_error"] and state["review"]["confirmation"] is None


def test_no_confirmation_while_a_newer_message_waits(flow):
    reference = summarised(flow)
    before = flow.review()
    flow.intake.newer_message = lambda: True
    endpoint = Scripted(approval(reference, "m3", "Yes"))
    with pytest.raises(NewerMessage):
        run_turn(host_for(flow, endpoint), flow.intake, "Yes")
    assert flow.review() == before and flow.review().confirmation is None  # B6: nothing saved
    assert endpoint.reply_calls == 0


def test_newer_message_does_not_stop_a_turn_that_confirms_nothing(flow):
    ready(flow)
    flow.intake.newer_message = lambda: True
    state = run_turn(host_for(flow, Scripted({"changes": []})), flow.intake, "hello")
    assert not state["last_error"]


def test_out_of_date_reply_is_not_written(flow):
    summarised(flow)
    flow.intake.skip_reply = lambda: True
    endpoint = Scripted({"changes": []})
    state = run_turn(host_for(flow, endpoint), flow.intake, "Can I change the address?")
    assert endpoint.reply_calls == 0 and state["transcript"][-1]["role"] == "merchant"
    assert not state["last_error"] and not flow.intake.interpretation_pending


def test_summary_is_shown_even_when_a_newer_message_waits(flow):
    ready(flow)
    flow.intake.skip_reply = lambda: True
    state = run_turn(host_for(flow, Scripted({"changes": []})), flow.intake, "That is all.")
    assert state["review"]["status"] == "awaiting_approval"
    assert state["transcript"][-1]["id"].startswith("summary-")  # SV35: no second request


# The application order task.


class Host:
    """Minimal order host: records what the task passes to the turn."""

    def __init__(self, person):
        self.person, self.sessions, self.turns, self.newer = person, {}, [], False

    def new_session(self):
        account = SimpleNamespace(merchant_id="m", actor_id="a")
        flow = SimpleNamespace(
            recipient=self.person,
            submission_started=False,
            confirmed_saved=False,
            load=lambda saved: None,
            save=lambda: {},
        )
        return SimpleNamespace(
            id="11111111-1111-4111-8111-111111111111",
            account=account,
            transcript=[],
            cancelled=False,
            flow=flow,
        )

    def conversation(self, session):
        return session.flow

    def turn(self, session, text, earlier=()):
        self.turns.append((*earlier, text))
        if self.newer:
            self.newer = False
            raise NewerMessage()
        if not session.skip_reply():
            session.transcript.append({"id": "a1", "role": "agent", "text": "Noted."})


def test_order_task_passes_the_burst_and_never_applies_it_twice(world):
    host = Host(MERCHANT)
    world.door.handlers[TopicKind.ORDER] = OrderTask(lambda topic: host, world.memory)
    started(world)
    world.send("Name is Rana")
    world.send("phone 03 111222")
    world.later(7)
    assert host.turns == [("Name is Rana", "phone 03 111222")]
    assert world.texts() == ["New order / طلب جديد\nNoted."]
    topic = world.memory.active(MERCHANT)
    held = (
        HeldMessage(sequence=1, dedupe_key="in-2", text="Name is Rana", received_at=world.now),
        HeldMessage(sequence=2, dedupe_key="in-3", text="phone 03 111222", received_at=world.now),
    )
    # A crash after saving and before clearing would deliver the same burst again.
    again = asyncio.run(world.door.handlers[TopicKind.ORDER].receive_many(topic, held))
    assert again == TaskReply() and len(host.turns) == 1


def test_order_task_keeps_the_saved_state_when_the_turn_stops_before_confirming(world):
    host = Host(MERCHANT)
    world.door.handlers[TopicKind.ORDER] = OrderTask(lambda topic: host, world.memory)
    started(world)
    topic = world.memory.active(MERCHANT)
    saved = world.memory.order_state(topic.topic_id)
    host.newer = True
    world.send("yes")
    world.later(7)
    assert world.memory.order_state(topic.topic_id) == saved and not world.texts()
    assert [m.text for m in world.memory.pending(MERCHANT)] == ["yes"]
    world.send("actually change the price")
    world.later(7)
    assert host.turns[-1] == ("yes", "actually change the price")
