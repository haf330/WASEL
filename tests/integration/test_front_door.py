"""CR-1 front door: every routing rule, the CR5 question, labels, restart and duplicates.
Invented people and stand-in tasks; no model or provider calls."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import (
    CONTINUE,
    SAVE_AND_START,
    FrontDoor,
    Incoming,
)
from wasel_core.conversation.topics import TaskReply, TopicKind, TopicState
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.topics import SQLiteTopicMemory

MERCHANT = MessageRecipient(channel=SourceChannel.WHATSAPP, recipient_reference="synthetic:m1")


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 16, 9, tzinfo=UTC)

    def __call__(self):
        self.now += timedelta(seconds=1)
        return self.now


class Task:
    """Stand-in order or pickup conversation: says what it got, finishes on "done"."""

    def __init__(self, name, language=None):
        self.name, self.language = name, language
        self.seen, self.saved, self.fail_next = [], [], False

    async def start(self, topic):
        return TaskReply(texts=(f"{self.name} started.",), language=self.language)

    async def receive(self, topic, text):
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("synthetic failure")
        self.seen.append(text)
        return TaskReply(texts=(f"{self.name} got: {text}",), finished=text == "done")

    async def save_draft(self, topic):
        self.saved.append(topic.topic_id)


class Coordination:
    def __init__(self, open_cases=False, owned=()):
        self.open_cases, self.owned, self.seen = open_cases, set(owned), []

    def has_open_cases(self, person):
        return self.open_cases

    def owns_message(self, person, provider_reference):
        return provider_reference in self.owned

    async def receive(self, person, text, *, dedupe_key, reply_to, choice):
        self.seen.append((text, reply_to, choice))
        return "attached"


@pytest.fixture
def world(tmp_path):
    path = tmp_path / "app.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    memory = SQLiteTopicMemory(SQLiteDatabase(path, dataset="synthetic"))
    messaging, clock = RecordingMessagingAdapter(), Clock()
    order, pickup, coordination = Task("Order"), Task("Pickup"), Coordination()
    state = {"n": 0}

    def door():
        return FrontDoor(
            memory,
            messaging,
            {TopicKind.ORDER: order, TopicKind.PICKUP: pickup},
            coordination,
            clock,
        )

    def send(text="", **fields):
        state["n"] += 1
        event = Incoming(person=MERCHANT, text=text, dedupe_key=f"in-{state['n']}", **fields)
        return asyncio.run(door().receive(event))

    return dict(
        memory=memory,
        messaging=messaging,
        order=order,
        pickup=pickup,
        coordination=coordination,
        send=send,
        door=door,
        path=path,
    )


def last(world):
    return world["messaging"].messages[-1]


def test_with_nothing_open_a_fixed_reply_points_to_the_menu(world):
    assert world["send"]("hello").route == "menu_reply"
    assert "choose what you need from the menu" in last(world).text
    assert "القائمة" in last(world).text  # language not known yet: both


def test_a_menu_choice_starts_a_labelled_task_and_text_continues_it(world):
    started = world["send"](menu=TopicKind.ORDER)
    assert started.route == "started"
    assert last(world).text.startswith("New order / طلب جديد\nOrder started.")
    assert world["send"]("Ahmad, Hamra").route == "task"
    assert world["order"].seen == ["Ahmad, Hamra"]
    world["send"]("done")
    assert world["memory"].active(MERCHANT) is None
    assert world["send"]("anything else").route == "menu_reply"


def test_a_new_menu_choice_mid_task_asks_first_and_can_save_a_draft(world):
    world["send"](menu=TopicKind.ORDER)
    order_topic = world["memory"].active(MERCHANT)
    asked = world["send"](menu=TopicKind.PICKUP)
    assert asked.route == "asked_continue_or_new"
    question = last(world)
    assert "unfinished new order" in question.text
    assert [c.choice_id for c in question.choices] == [CONTINUE, SAVE_AND_START]
    # Typing instead of tapping still goes to the current order.
    assert world["send"]("still typing").route == "task"
    saved = world["send"](choice=SAVE_AND_START)
    assert saved.route == "started"
    assert world["order"].saved == [order_topic.topic_id]
    assert world["memory"].topic(order_topic.topic_id).state == TopicState.SAVED
    assert world["memory"].active(MERCHANT).kind == TopicKind.PICKUP
    assert last(world).text.startswith("Pickup request")


def test_continue_keeps_the_current_task(world):
    world["send"](menu=TopicKind.ORDER)
    world["send"](menu=TopicKind.PICKUP)
    assert world["send"](choice=CONTINUE).route == "continued"
    assert "continuing your new order" in last(world).text
    assert world["memory"].active(MERCHANT).kind == TopicKind.ORDER
    assert world["memory"].pending_menu(MERCHANT) is None


def test_a_reply_to_our_message_goes_to_that_messages_topic(world):
    world["send"](menu=TopicKind.ORDER)
    provider = _first_provider(world)
    # While the order is current, a reply to its message continues it.
    assert world["send"]("Ahmad", reply_to=provider).route == "task"
    world["send"]("done")
    # Once finished, a reply to that message is told the order is finished.
    routed = world["send"]("one more thing", reply_to=provider)
    assert routed.route == "old_topic"
    assert "already finished" in last(world).text


def test_mid_order_text_stays_with_the_order_but_coordination_signals_go_there(world):
    world["coordination"].open_cases = True
    world["coordination"].owned = {"coordination:msg-1"}
    world["send"](menu=TopicKind.ORDER)
    assert world["send"]("customer is Sara").route == "task"
    assert world["coordination"].seen == []
    routed = world["send"]("she is home after 5", reply_to="coordination:msg-1")
    assert routed.route == "coordination:attached"
    tapped = world["send"]("Order 4001", choice="case-id-1")
    assert tapped.route == "coordination:attached"
    assert world["order"].seen == ["customer is Sara"]


def test_with_no_task_open_cases_get_the_message(world):
    world["coordination"].open_cases = True
    assert world["send"]("the parcel is at the branch").route == "coordination:attached"
    assert world["coordination"].seen[0][0] == "the parcel is at the branch"


def test_a_repeated_delivery_is_handled_once(world):
    world["send"](menu=TopicKind.ORDER)
    event = Incoming(person=MERCHANT, text="Ahmad", dedupe_key="same")
    assert asyncio.run(world["door"]().receive(event)).route == "task"
    assert asyncio.run(world["door"]().receive(event)).route == "duplicate"
    assert world["order"].seen == ["Ahmad"]


def test_a_failure_lets_a_redelivery_try_again(world):
    world["send"](menu=TopicKind.ORDER)
    world["order"].fail_next = True
    event = Incoming(person=MERCHANT, text="Ahmad", dedupe_key="retry")
    with pytest.raises(RuntimeError):
        asyncio.run(world["door"]().receive(event))
    assert asyncio.run(world["door"]().receive(event)).route == "task"


def test_a_restart_continues_the_current_task(world):
    world["send"](menu=TopicKind.ORDER)
    fresh = SQLiteTopicMemory(SQLiteDatabase(world["path"], dataset="synthetic"))
    assert fresh.active(MERCHANT).kind == TopicKind.ORDER
    assert world["send"]("after restart").route == "task"


def test_labels_follow_the_persons_language_once_known(world):
    world["order"].language = "en"
    world["send"](menu=TopicKind.ORDER)
    assert last(world).text.startswith("New order\nOrder started.")
    world["send"]("done")
    world["send"]("hi")
    assert last(world).text == "Please choose what you need from the menu."


def _first_provider(world):
    """The channel id of the first message the front door remembered for a topic."""
    with world["memory"].database.transaction() as con:
        row = con.execute(
            "SELECT provider_reference FROM topic_messages ORDER BY recorded_at LIMIT 1"
        ).fetchone()
    assert row is not None, "no message was remembered"
    return row["provider_reference"]
