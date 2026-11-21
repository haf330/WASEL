"""OL1 order loop: the background result reaches the merchant through the front door, with a
next step, a fixed "being sent" notice meanwhile and one follow-up after an unknown result.
Invented data, the local simulator and recorded messaging only; no model or provider calls."""

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_front_door import Coordination, Task
from test_order_reconciliation import Probe, identity
from test_order_submission import orders, submitter
from test_order_submission import ready as submission_ready

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import FrontDoor, Incoming
from wasel_core.conversation.topics import TaskReply, Topic, TopicKind, TopicState
from wasel_core.domain.order_review import ReviewKey
from wasel_core.intake.replies import outcome_notice
from wasel_core.memory.database import SCHEMA_VERSION, SQLiteDatabase
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_core.reconciliation import OrderReconciler
from wasel_runtime.confirmed_orders import ConfirmedOrders
from wasel_runtime.front_door import FrontDoorRuntime
from wasel_runtime.order_task import OrderTask

ready = submission_ready


class Channel(RecordingMessagingAdapter):
    """Keeps each provider reference so a test can reply to a specific message."""

    def __init__(self):
        super().__init__()
        self.references = []

    async def send_text(self, request):
        result = await super().send_text(request)
        self.references.append(result.provider_reference)
        return result


class ConfirmingOrder(Task):
    """Stand-in order chat: "confirm" links the order to its topic, then queues it, in the
    order the application task uses."""

    def __init__(self, memory, world):
        super().__init__("Order", language="en")
        self.memory, self.world = memory, world

    async def receive(self, topic, text):
        if text != "confirm":
            return await super().receive(topic, text)
        key = self.world.review.key
        self.memory.await_result(str(key.draft_id), topic.topic_id)
        self.world.jobs.enqueue(key)
        return TaskReply(texts=("Thank you.",), finished=True)


@pytest.fixture
def world(tmp_path, ready, database, company):
    reviewer, review, checker = ready
    memory = SQLiteTopicMemory(database)
    channel = Channel()
    now = SimpleNamespace(at=datetime(2026, 11, 16, 9, tzinfo=UTC), n=0)

    def clock():
        now.at += timedelta(seconds=1)
        return now.at

    w = SimpleNamespace(review=review, channel=channel, memory=memory, person=review.recipient)
    handlers = {TopicKind.ORDER: ConfirmingOrder(memory, w), TopicKind.PICKUP: Task("Pickup")}
    w.runtime = FrontDoorRuntime(FrontDoor(memory, channel, handlers, Coordination(), clock))
    path = tmp_path / "jobs.sqlite3"
    ConfirmedOrders.initialize(path)
    w.probe = Probe(company)

    async def reconcile(key):
        return await OrderReconciler(SQLiteReconciliations(database), w.probe, w.probe).reconcile(
            key, identity()
        )

    def jobs(scenario="normal", *, reconcile=reconcile, results=w.runtime):
        w.jobs = ConfirmedOrders(
            path,
            reviewer,
            checker,
            submitter(database, company.for_scenario(scenario)),
            results=results,
            reconcile=reconcile,
        )
        return w.jobs

    def send(text="", **fields):
        now.n += 1
        return w.runtime.receive(
            Incoming(person=w.person, text=text, dedupe_key=f"in-{now.n}", **fields)
        )

    def confirm():
        topic = send(menu=TopicKind.ORDER).topic_id
        send("confirm")
        return topic

    w.use, w.send, w.confirm = jobs, send, confirm
    w.work = lambda: asyncio.run(w.jobs.run_pending())
    w.phase = lambda: w.jobs.jobs()[0]["phase"]
    w.last = lambda: channel.messages[-1].text
    w.state = lambda: memory.awaited(str(review.key.draft_id))[1]
    jobs()
    return w


def test_created_order_is_reported_under_its_label_with_a_next_step(world, company):
    topic = world.confirm()
    assert world.memory.topic(topic).state == TopicState.CLOSED and world.state() == "pending"
    order_message = world.channel.references[-1]

    # OL3: before the result, a reply to the order gets the fixed notice; nothing else changes.
    assert world.send("change the price", reply_to=order_message).route == "being_sent"
    assert (
        world.last() == "New order\n\nYour order is being sent. We will tell you the result first."
    )
    assert world.send("hello").route == "menu_reply"

    world.work()
    text = world.last()
    assert text.startswith("New order\n\nYour order is confirmed. Order number: ")
    assert text.endswith("\nChoose from the menu for anything else.")
    assert world.phase() == "done" and world.state() == "created" and len(orders(company)) == 1

    # The result belongs to the order topic. OL4: a later reply cannot change the order.
    sent = len(world.channel.messages)
    routed = world.send("make it 20 dollars", reply_to=world.channel.references[-1])
    assert routed.route == "change_unavailable" and routed.topic_id == topic
    assert "Changing an order after it is sent is not available yet." in world.last()
    world.work()
    assert len(world.channel.messages) == sent + 1 and len(orders(company)) == 1


def test_result_arrives_at_once_while_the_merchant_is_in_another_task(world):
    world.confirm()
    pickup = world.send(menu=TopicKind.PICKUP).topic_id
    world.work()
    assert world.last().startswith("New order\n\nYour order is confirmed.")
    assert world.memory.active(world.person).topic_id == pickup
    assert world.send("two parcels").route == "task"
    assert world.last() == "Pickup got: two parcels"


@pytest.mark.parametrize(
    "scenario,start",
    [
        ("rejected", "New order\n\nThe company rejected the order: "),
        ("definite_failure", "New order\n\nSubmission failed without creating an order."),
    ],
)
def test_no_order_created_points_to_a_new_order(world, company, scenario, start):
    world.use(scenario)
    world.confirm()
    world.work()
    text = world.last()
    assert text.startswith(start)
    assert text.endswith(" You can start a new order from the menu.")
    assert ("No order was created." in text) == (scenario == "rejected")
    assert world.state() == "not_created" and world.phase() == "done" and not orders(company)
    assert world.send("why?", reply_to=world.channel.references[-1]).route == "old_topic"
    assert "already finished" in world.last()


def test_unknown_result_promises_a_check_and_sends_one_follow_up(world, company):
    world.use("lost_reply")
    world.confirm()
    world.work()
    assert world.last() == (
        "New order\n\nWe could not confirm the result of your order yet. We are checking and "
        "will message you. Please do not send it again."
    )
    assert world.phase() == "checking" and world.state() == "pending" and world.probe.lookups == 0
    assert world.send("?", reply_to=world.channel.references[-1]).route == "being_sent"

    world.work()
    assert "Your order is confirmed. Order number: " in world.last()
    assert world.last().endswith("\nChoose from the menu for anything else.")
    assert world.phase() == "done" and world.state() == "created" and world.probe.lookups == 1
    sent = len(world.channel.messages)
    world.work()
    assert len(world.channel.messages) == sent and world.probe.lookups == 1
    assert len(orders(company)) == 1


def test_unverified_after_the_check_says_so_once_and_stops_for_investigation(world, company):
    world.use("unavailable")
    world.confirm()
    world.work()
    world.work()
    assert world.last() == (
        "New order\n\nWe still could not confirm the result of your order. It needs a manual "
        "check. Please do not send it again."
    )
    assert world.phase() == "blocked" and world.state() == "unknown" and world.probe.lookups == 1
    sent = len(world.channel.messages)
    world.work()
    assert len(world.channel.messages) == sent and not orders(company)


def test_unknown_without_a_lookup_makes_no_promise(world):
    world.use("lost_reply", reconcile=None)
    world.confirm()
    world.work()
    assert world.last().startswith("New order\n\nThe order outcome could not be verified yet.")
    assert "will message you" not in world.last()
    assert world.phase() == "done" and world.state() == "unknown"


def test_order_not_confirmed_through_a_front_door_keeps_the_direct_notice(world, company):
    world.use("lost_reply")
    world.jobs.enqueue(world.review.key)  # no topic waits for this order
    world.work()
    text = world.jobs.reviewer.messaging.messages[-1].text
    assert text.startswith("The order outcome could not be verified yet.")
    assert world.phase() == "done" and world.probe.lookups == 0 and not world.channel.messages


def test_failed_result_send_is_not_repeated_and_the_order_stays_pending(world, company):
    world.confirm()
    world.channel.send_text = AsyncMock(side_effect=OSError("send interrupted"))
    world.work()
    world.work()
    assert world.phase() == "blocked" and world.state() == "pending"
    assert world.channel.send_text.await_count == 1 and len(orders(company)) == 1


def test_result_for_an_order_nobody_waits_for_is_refused(world):
    with pytest.raises(ValueError, match="waiting for this result"):
        world.runtime.report_result(
            "missing", "text", state="created", message_reference=world.review.key.draft_id
        )
    assert not world.channel.messages


def test_arabic_notices_follow_the_recorded_language(world, company):
    world.confirm()
    outcome = asyncio.run(world.jobs.submitter.submit(world.review.key))
    text, state = outcome_notice(outcome, language="ar")
    assert state == "created" and text.endswith("\nاختر من القائمة لأي طلب آخر.")
    unknown = SimpleNamespace(status="unknown")
    assert outcome_notice(unknown, language="ar", checking=True) == (
        "لم نتمكن من تأكيد نتيجة طلبك بعد. نحن نتحقق وسنراسلك. يرجى عدم إرساله مرة أخرى.",
        "pending",
    )


def test_application_order_task_links_the_order_before_it_is_queued(database):
    memory = SQLiteTopicMemory(database)
    person = SimpleNamespace()
    key = ReviewKey(draft_id="11111111-1111-4111-8111-111111111111", merchant_id="m")
    seen = []

    class Flow:
        submission_started = confirmed_saved = False
        fail = False

        def __init__(self):
            self.recipient = person
            self.confirmed_handler = self.enqueue

        def enqueue(self, queued, language):
            seen.append((memory.awaited(str(queued.draft_id))[1], language))
            if Flow.fail:
                raise OSError("queue unavailable")

        def load(self, saved):
            pass

        def save(self):
            return {}

    class Host:
        sessions = {}

        def new_session(self):
            account = SimpleNamespace(merchant_id="m", actor_id="a")
            return SimpleNamespace(
                id=str(key.draft_id), account=account, transcript=[], flow=Flow()
            )

        def conversation(self, session):
            return session.flow

        def turn(self, session, text):
            session.cancelled = False
            session.flow.confirmed_handler(key, "en")
            session.flow.confirmed_saved = True

    now = datetime(2026, 11, 16, tzinfo=UTC)
    topic = Topic.model_construct(
        topic_id=key.draft_id,
        person=person,
        kind=TopicKind.ORDER,
        state=TopicState.ACTIVE,
        started_at=now,
        updated_at=now,
    )
    with database.transaction(write=True) as con:
        con.execute(
            "INSERT INTO topics VALUES (?,?,?,?,?,?)",
            (
                str(topic.topic_id),
                "whatsapp:p",
                "order",
                "active",
                now.isoformat(),
                now.isoformat(),
            ),
        )
    task = OrderTask(lambda topic: Host(), memory)
    memory.save_order_state(topic.topic_id, '{"merchant_id":"m","actor_id":"a","conversation":{}}')
    Flow.fail = True
    with pytest.raises(OSError):
        asyncio.run(task.receive(topic, "yes"))
    assert memory.order_state(topic.topic_id) is not None  # still active, nothing lost
    Flow.fail = False
    assert asyncio.run(task.receive(topic, "yes")).finished
    assert seen == [("pending", "en"), ("pending", "en")]


def test_schema17_upgrade_adds_results_and_keeps_topics(tmp_path):
    path = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=17)
    with sqlite3.connect(path) as con:
        con.execute("INSERT INTO topics VALUES ('t','whatsapp:p','order','closed','2026','2026')")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute("SELECT COUNT(*) FROM topic_results").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM topics").fetchone()[0] == 1


def test_an_order_job_links_back_to_the_message_that_confirmed_it(world, tmp_path):
    """Tracing 2d: incoming messages start traces; the confirmed-order job, run later by the
    worker, is its own trace linked to the turn that queued it."""
    from wasel_runtime.tracing import configure

    handle = configure(tmp_path / "spans.sqlite3", batch=False)
    try:
        world.confirm()
        assert world.send("hello").route == "menu_reply"
        world.work()
        spans = [s for r in handle.store.recent(50) for s in handle.store.trace(r["trace_id"])]
    finally:
        handle.stop()
    incoming = sorted(
        (s for s in spans if s["name"] == "incoming"), key=lambda s: (s["start_ns"], s["seq"])
    )
    assert [s["attributes"]["wasel.route"] for s in incoming][-1] == "menu_reply"
    [job] = [s for s in spans if s["name"] == "order_job"]
    assert job["attributes"]["wasel.phase_after"] == "done"
    [link] = job["links"]
    assert link["trace_id"] in {s["trace_id"] for s in incoming}
    assert job["trace_id"] != link["trace_id"]
    phases = [s["name"] for s in spans if s["parent_id"] == job["span_id"]]
    assert phases == ["job_check", "job_submit", "job_result_message"]  # tracing 2f
