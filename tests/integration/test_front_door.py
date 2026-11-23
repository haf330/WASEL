"""CR-1 front door: every routing rule, the CR5 question, labels, restart and duplicates.
Invented people and stand-in tasks; no model or provider calls."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import (
    BACK,
    CONTINUE,
    DELETE_DRAFT,
    OPEN_DRAFT,
    SAVE_AND_START,
    START_NEW,
    FrontDoor,
    Incoming,
)
from wasel_core.conversation.outbox import AFTER_THIS, ANSWER_NOW, MerchantOutbox
from wasel_core.conversation.topics import TaskReply, TopicKind, TopicState
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.messaging import MessageRecipient, TextMessage
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.topics import SQLiteTopicMemory

MERCHANT = MessageRecipient(channel=SourceChannel.WHATSAPP, recipient_reference="synthetic:m1")


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 16, 9, tzinfo=UTC)

    def __call__(self):
        self.now += timedelta(seconds=1)
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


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
        return json.dumps({"seen": self.seen})

    async def resume(self, topic, draft):
        self.resumed_with = draft
        return TaskReply(texts=(f"{self.name} resumed.",))


class Coordination:
    def __init__(self, open_cases=False, owned=()):
        self.open_cases, self.owned, self.seen = open_cases, set(owned), []

    def has_open_cases(self, person):
        return self.open_cases

    def owns_message(self, person, provider_reference):
        return provider_reference in self.owned

    async def receive(self, person, text, *, dedupe_key, reply_to, choice, released_references=()):
        self.released_references = released_references
        self.seen.append((text, reply_to, choice))
        return "attached"

    def restart_silence(self, person):
        self.restarted = getattr(self, "restarted", 0) + 1
        return 1


@pytest.fixture
def world(tmp_path):
    path = tmp_path / "app.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    memory = SQLiteTopicMemory(SQLiteDatabase(path, dataset="synthetic"))
    messaging, clock = RecordingMessagingAdapter(), Clock()
    order, pickup, coordination = Task("Order"), Task("Pickup"), Coordination()
    change = Task("Change")
    outbox = MerchantOutbox(messaging, memory, clock, count_cases=lambda person: 2)
    state = {"n": 0}

    def door():
        return FrontDoor(
            memory,
            messaging,
            {TopicKind.ORDER: order, TopicKind.PICKUP: pickup, TopicKind.CHANGE: change},
            coordination,
            clock,
            outbox=outbox,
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
        outbox=outbox,
        clock=clock,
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
    assert last(world).text.startswith("New order · طلب جديد\n\nOrder started.")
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
    assert last(world).text.startswith("New order\n\nOrder started.")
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


def coordination_says(world, text):
    """Coordination sends through the outbox, as the runtime wires it."""
    request = TextMessage(message_reference=uuid4(), recipient=MERCHANT, text=text)
    return asyncio.run(world["outbox"].send_text(request))


def test_while_in_an_order_coordination_waits_behind_one_notice(world):
    world["send"](menu=TopicKind.ORDER)
    before = len(world["messaging"].messages)
    first = coordination_says(world, "SIMULATED - no real delivery\nOrder 4001: what happened?")
    coordination_says(world, "SIMULATED - no real delivery\nOrder 4002: is it on the shelf?")
    assert first.provider_reference.startswith("held:")
    sent = world["messaging"].messages[before:]
    assert len(sent) == 1, "only the notice goes out"
    assert sent[0].text.startswith("2 orders need your answer. You can answer now")
    assert [c.choice_id for c in sent[0].choices] == [ANSWER_NOW, AFTER_THIS]


def test_answer_now_saves_the_order_and_sends_one_numbered_message(world):
    world["send"](menu=TopicKind.ORDER)
    order = world["memory"].active(MERCHANT)
    coordination_says(world, "SIMULATED - no real delivery\nOrder 4001: what happened?")
    coordination_says(world, "SIMULATED - no real delivery\nOrder 4002: is it on the shelf?")
    assert world["send"](choice=ANSWER_NOW).route == "answer_now"
    assert world["memory"].topic(order.topic_id).state == TopicState.SAVED
    texts = [m.text for m in world["messaging"].messages]
    combined = next(t for t in texts if "(1) Order 4001" in t)
    assert combined == (
        "SIMULATED - no real delivery\n(1) Order 4001: what happened?\n\n"
        "(2) Order 4002: is it on the shelf?"
    )
    assert world["coordination"].restarted == 1
    back = world["messaging"].messages[-1]
    assert [c.choice_id for c in back.choices] == [BACK]
    # Free now: typed text goes to coordination, and the back button resumes the order.
    world["coordination"].open_cases = True
    assert world["send"]("1 nobody answered").route == "coordination:attached"
    assert world["send"](choice=BACK).route == "resumed"
    assert world["memory"].active(MERCHANT).topic_id == order.topic_id


def test_after_this_order_waits_until_the_order_is_done(world):
    world["send"](menu=TopicKind.ORDER)
    coordination_says(world, "Order 4001: what happened?")
    assert world["send"](choice=AFTER_THIS).route == "waiting_until_done"
    assert not any("Order 4001: what happened?" == m.text for m in world["messaging"].messages)
    world["send"]("done")
    assert world["messaging"].messages[-1].text == "Order 4001: what happened?"
    assert world["coordination"].restarted == 1
    assert world["memory"].held(MERCHANT) == ()


def test_a_reply_to_the_released_message_goes_to_coordination(world):
    world["send"](menu=TopicKind.ORDER)
    coordination_says(world, "Order 4001: what happened?")
    coordination_says(world, "Order 4002: is it on the shelf?")
    world["send"](choice=ANSWER_NOW)
    with world["memory"].database.transaction() as con:
        released = con.execute("SELECT released_reference FROM topic_held LIMIT 1").fetchone()[
            "released_reference"
        ]
    routed = world["send"]("2 yes it is", reply_to=released)
    assert routed.route == "coordination:attached"
    assert world["coordination"].seen[-1] == ("2 yes it is", None, None)
    assert world["coordination"].released_references == world["memory"].held_in_release(released)


def test_people_with_no_task_are_never_held(world):
    result = coordination_says(world, "Order 4001: what happened?")
    assert not result.provider_reference.startswith("held:")
    assert world["messaging"].messages[-1].text == "Order 4001: what happened?"


def due(world):
    return asyncio.run(world["door"]().run_due())


def saved_order(world):
    """An order with two messages, saved by starting a pickup."""
    world["send"](menu=TopicKind.ORDER)
    world["send"]("Ahmad, Hamra")
    world["send"](menu=TopicKind.PICKUP)
    world["send"](choice=SAVE_AND_START)
    world["send"]("done")  # the pickup finishes
    return world["memory"].saved_drafts(MERCHANT)[0]


def test_a_saved_order_keeps_its_data_and_reopens_as_a_labelled_draft(world):
    draft = saved_order(world)
    assert json.loads(world["memory"].draft(draft.topic_id)["payload"]) == {
        "seen": ["Ahmad, Hamra"]
    }
    routed = world["send"](choice=f"{OPEN_DRAFT}{draft.topic_id}")
    assert routed.route == "resumed"
    assert json.loads(world["order"].resumed_with) == {"seen": ["Ahmad, Hamra"]}
    assert last(world).text.startswith("Draft order from 16 Nov / مسودة طلب من 16 تشرين الثاني")


def test_choosing_new_order_offers_the_drafts_first(world):
    draft = saved_order(world)
    assert world["send"](menu=TopicKind.ORDER).route == "offered_drafts"
    offer = last(world)
    assert "You have a draft order saved" in offer.text
    assert [c.choice_id for c in offer.choices] == [f"{OPEN_DRAFT}{draft.topic_id}", START_NEW]
    assert world["send"](choice=START_NEW).route == "started"
    assert world["memory"].active(MERCHANT).topic_id != draft.topic_id


def test_a_draft_cannot_open_over_a_current_task(world):
    draft = saved_order(world)
    world["send"](menu=TopicKind.PICKUP)
    assert world["send"](choice=f"{OPEN_DRAFT}{draft.topic_id}").route == "finish_first"


def test_a_pickup_is_closed_not_kept_as_a_draft(world):
    world["send"](menu=TopicKind.PICKUP)
    pickup = world["memory"].active(MERCHANT)
    world["send"](choice=ANSWER_NOW)
    assert world["memory"].topic(pickup.topic_id).state == TopicState.CLOSED
    assert world["memory"].saved_drafts(MERCHANT) == ()


def test_an_order_change_is_closed_not_kept_as_a_draft(world):
    # AM10 (owner, 2026-11-23): an unfinished change closes like a pickup.
    world["send"](menu=TopicKind.CHANGE)
    change = world["memory"].active(MERCHANT)
    assert change.kind == TopicKind.CHANGE
    world["send"](choice=ANSWER_NOW)
    assert world["memory"].topic(change.topic_id).state == TopicState.CLOSED
    assert world["memory"].saved_drafts(MERCHANT) == ()


def test_save_and_start_new_closes_an_order_change(world):
    world["send"](menu=TopicKind.CHANGE)
    change = world["memory"].active(MERCHANT)
    assert world["send"](menu=TopicKind.ORDER).route == "asked_continue_or_new"
    assert world["send"](choice=SAVE_AND_START).route == "started"
    assert world["memory"].topic(change.topic_id).state == TopicState.CLOSED
    assert world["memory"].active(MERCHANT).kind == TopicKind.ORDER
    assert world["memory"].saved_drafts(MERCHANT) == ()


def test_an_idle_order_change_is_closed(world):
    world["send"](menu=TopicKind.CHANGE)
    world["clock"].advance(hours=25)
    due(world)
    assert world["memory"].active(MERCHANT) is None
    assert "order change was closed because it was not finished. Nothing was changed" in (
        last(world).text
    )


def test_an_idle_order_becomes_a_draft_and_held_messages_go_out(world):
    world["send"](menu=TopicKind.ORDER)
    coordination_says(world, "Order 4001: what happened?")
    world["clock"].advance(hours=23)
    assert due(world) == 0
    world["clock"].advance(hours=2)
    assert due(world) == 1
    assert world["memory"].active(MERCHANT) is None
    texts = [m.text for m in world["messaging"].messages]
    assert any(t.startswith("Your unfinished order was saved as a draft") for t in texts)
    assert texts[-1] == "Order 4001: what happened?"


def test_an_idle_pickup_is_closed(world):
    world["send"](menu=TopicKind.PICKUP)
    world["clock"].advance(hours=25)
    due(world)
    assert world["memory"].active(MERCHANT) is None
    assert "pickup request was closed" in last(world).text


def test_a_draft_is_reminded_once_on_day_six_and_its_data_deleted_on_day_seven(world):
    draft = saved_order(world)
    world["clock"].advance(days=5, hours=23)
    assert due(world) == 0
    world["clock"].advance(hours=2)
    assert due(world) == 1
    reminder = last(world)
    assert "You have a draft order from 16 Nov" in reminder.text
    assert [c.choice_id for c in reminder.choices] == [
        f"{OPEN_DRAFT}{draft.topic_id}",
        f"{DELETE_DRAFT}{draft.topic_id}",
    ]
    assert due(world) == 0, "reminded once"
    world["clock"].advance(days=1)
    due(world)
    row = world["memory"].draft(draft.topic_id)
    assert row["payload"] is None and row["deleted_at"] is not None
    assert world["memory"].topic(draft.topic_id).state == TopicState.CLOSED


def test_delete_now_removes_the_draft_data(world):
    draft = saved_order(world)
    assert world["send"](choice=f"{DELETE_DRAFT}{draft.topic_id}").route == "deleted"
    assert world["memory"].draft(draft.topic_id)["payload"] is None


def test_working_on_a_draft_restarts_its_seven_days(world):
    draft = saved_order(world)
    world["clock"].advance(days=5)
    world["send"](choice=f"{OPEN_DRAFT}{draft.topic_id}")
    world["send"]("customer phone 03 111222")
    world["send"](menu=TopicKind.PICKUP)
    world["send"](choice=SAVE_AND_START)
    world["send"]("done")
    world["clock"].advance(days=3)
    due(world)
    assert world["memory"].draft(draft.topic_id)["payload"] is not None


def test_each_language_gets_its_own_task_name_until_the_language_is_known(world):
    world["send"](menu=TopicKind.ORDER)
    world["send"](menu=TopicKind.PICKUP)
    english, arabic = last(world).text.split("\n\n")  # NC7: no label mid-task
    assert "unfinished new order" in english and "طلب" not in english
    assert "طلب جديد" in arabic and "new order" not in arabic


@pytest.mark.parametrize("reopened", [False, True])
def test_idle_save_notice_and_retention_use_the_last_topic_activity(world, reopened):
    world["memory"].set_language(MERCHANT, "en")
    if reopened:
        draft = saved_order(world)
        world["clock"].advance(days=2)
        world["send"](choice=f"{OPEN_DRAFT}{draft.topic_id}")
    else:
        world["send"](menu=TopicKind.ORDER)
    world["send"]("Invented customer details")
    topic = world["memory"].active(MERCHANT)
    changed_at = topic.updated_at
    expected = changed_at + timedelta(days=7)
    world["clock"].advance(hours=25)
    due(world)
    row = world["memory"].draft(topic.topic_id)
    assert datetime.fromisoformat(row["last_change_at"]) == changed_at
    notice = next(
        m
        for m in reversed(world["messaging"].messages)
        if "Your unfinished order was saved" in m.text
    )
    assert f"until {expected.day} {expected.strftime('%b')}." in notice.text
    world["clock"].now = changed_at + timedelta(days=6, seconds=1)
    due(world)
    assert f"deleted on {expected.day} {expected.strftime('%b')}." in last(world).text
    world["clock"].now = expected + timedelta(seconds=1)
    due(world)
    assert world["memory"].draft(topic.topic_id)["payload"] is None
