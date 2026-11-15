"""CR-4b application task persistence with real intake/conversation records, no LLM calls."""

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_front_door import Coordination
from test_single_order_intake import flow as fresh_flow
from test_single_order_intake import proposed

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import DELETE_DRAFT, OPEN_DRAFT, FrontDoor, Incoming
from wasel_core.conversation.topics import TopicKind, TopicState
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_runtime.front_door import FrontDoorRuntime
from wasel_runtime.order_task import OrderTask


class Host:
    """Real order state, scripted interpretation only; the moved loop has separate checks."""

    def __init__(self):
        self.sessions, self.flows, self.seen = {}, {}, []
        self.account_override = None
        self.person_override = None

    def new_session(self):
        flow = fresh_flow.__wrapped__()
        flow.intake.defer_geography = True
        if self.account_override:
            flow.intake.account = flow.intake.account.model_copy(update=self.account_override)
        if self.person_override:
            flow.recipient = self.person_override
        session = flow.intake
        self.sessions[session.id] = session
        self.flows[id(session)] = flow
        return session

    def conversation(self, session):
        return self.flows[id(session)]

    def turn(self, session, text):
        flow = self.conversation(session)
        self.seen.append((session.id, dict(session.details), flow.conversation_id))
        turn = flow.begin_turn(f"m{flow.turn + 1}", text)
        proposal = proposed(
            flow,
            changes=[] if text == "cancel" else [("customer_name", text, "addition")],
            intent="cancel" if text == "cancel" else "continue",
        )
        asyncio.run(flow.apply(proposal, turn=turn))
        session.transcript.append({"id": f"a{turn}", "role": "agent", "text": "Recorded: " + text})
        return flow.snapshot()


@pytest.fixture
def world(tmp_path, monkeypatch):
    # The existing fixture reads the application-relative sanitized example.
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    path = tmp_path / "topics.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    memory = SQLiteTopicMemory(SQLiteDatabase(path, dataset="synthetic"))
    clock = SimpleNamespace(now=datetime(2026, 11, 15, tzinfo=UTC))
    channel, host = RecordingMessagingAdapter(), Host()
    person = fresh_flow.__wrapped__().recipient

    def runtime():
        return FrontDoorRuntime(
            FrontDoor(
                memory,
                channel,
                {TopicKind.ORDER: OrderTask(lambda topic: host, memory)},
                Coordination(),
                lambda: clock.now,
            )
        )

    def event(text="", **kwargs):
        return Incoming(person=person, text=text, dedupe_key=str(uuid4()), **kwargs)

    return SimpleNamespace(
        memory=memory,
        clock=clock,
        channel=channel,
        host=host,
        person=person,
        runtime=runtime,
        event=event,
        path=path,
    )


def test_active_order_survives_runtime_restart_and_keeps_identity(world):
    runtime = world.runtime()
    started = runtime.receive(world.event(menu=TopicKind.ORDER))
    runtime.receive(world.event("Invented Name"))
    saved = json.loads(world.memory.order_state(started.topic_id))
    order_id = saved["conversation"]["intake"]["state"]["id"]
    assert world.host.sessions == {}
    world.runtime().receive(world.event("Changed Name"))
    seen_id, details, conversation_id = world.host.seen[-1]
    assert seen_id == order_id and str(conversation_id) == order_id
    assert details["customer_name"] == "Invented Name"
    assert world.memory.draft(started.topic_id) is None  # checkpoint is not a labelled draft


def test_restart_timer_saves_reopens_reminds_and_deletes_real_order(world):
    first = world.runtime()
    started = first.receive(world.event(menu=TopicKind.ORDER))
    first.receive(world.event("Invented Name"))
    world.clock.now += timedelta(hours=25)
    restarted = world.runtime()
    assert restarted.run_due() == 1
    assert world.memory.order_state(started.topic_id) is None
    draft = world.memory.draft(started.topic_id)
    assert "Invented Name" in draft["payload"]
    assert world.host.sessions == {}
    restarted.receive(world.event(choice=OPEN_DRAFT + str(started.topic_id)))
    assert world.memory.active(world.person).topic_id == started.topic_id
    assert world.memory.order_state(started.topic_id)
    restarted.receive(world.event("Changed Name"))
    assert world.host.seen[-1][1]["customer_name"] == "Invented Name"
    world.clock.now += timedelta(hours=25)
    assert restarted.run_due() == 1
    changed_at = datetime.fromisoformat(world.memory.draft(started.topic_id)["last_change_at"])
    world.clock.now = changed_at + timedelta(days=6, seconds=1)
    assert restarted.run_due() == 1
    assert world.memory.draft(started.topic_id)["payload"] is not None
    assert restarted.run_due() == 0
    world.clock.now += timedelta(days=1, seconds=1)
    assert restarted.run_due() == 1
    assert world.memory.draft(started.topic_id)["payload"] is None
    assert world.memory.order_state(started.topic_id) is None
    assert world.host.sessions == {}


@pytest.mark.parametrize("finish", ["cancel", "delete"])
def test_completion_and_explicit_delete_remove_order_payloads(world, finish):
    runtime = world.runtime()
    started = runtime.receive(world.event(menu=TopicKind.ORDER))
    runtime.receive(world.event("Invented Name"))
    world.clock.now += timedelta(hours=25)
    runtime.run_due()
    if finish == "delete":
        runtime.receive(world.event(choice=DELETE_DRAFT + str(started.topic_id)))
    else:
        runtime.receive(world.event(choice=OPEN_DRAFT + str(started.topic_id)))
        runtime.receive(world.event("cancel"))
    assert world.memory.topic(started.topic_id).state == TopicState.CLOSED
    assert world.memory.order_state(started.topic_id) is None
    assert world.memory.draft(started.topic_id)["payload"] is None


@pytest.mark.parametrize("changed", ["account", "person"])
def test_wrong_account_or_recipient_cannot_consume_checkpoint(world, changed):
    runtime = world.runtime()
    started = runtime.receive(world.event(menu=TopicKind.ORDER))
    runtime.receive(world.event("Invented Name"))
    original = world.memory.order_state(started.topic_id)
    if changed == "account":
        world.host.account_override = {"merchant_id": "another-merchant"}
    else:
        world.host.person_override = world.person.model_copy(
            update={"recipient_reference": "other"}
        )
    with pytest.raises(ValueError, match="does not belong"):
        world.runtime().receive(world.event("Wrong account"))
    assert world.memory.order_state(started.topic_id) == original
    assert world.host.sessions == {}


def test_schema_15_requires_explicit_upgrade_and_preserves_draft(tmp_path):
    from wasel_core.conversation.topics import Topic
    from wasel_core.domain.messaging import MessageRecipient
    from wasel_core.memory.database import InvalidMemory

    path = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=15)
    import sqlite3

    topic = Topic(
        person=MessageRecipient(channel="whatsapp", recipient_reference="invented"),
        kind="order",
        started_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO topics VALUES (?,?,?,?,?,?)",
            (
                str(topic.topic_id),
                "whatsapp:invented",
                "order",
                "saved",
                topic.started_at.isoformat(),
                topic.updated_at.isoformat(),
            ),
        )
        db.execute(
            "INSERT INTO topic_drafts VALUES (?,?,?,?,?,?)",
            (
                str(topic.topic_id),
                '{"invented":"preserved"}',
                topic.started_at.isoformat(),
                topic.updated_at.isoformat(),
                None,
                None,
            ),
        )
    with pytest.raises(InvalidMemory, match="explicit upgrade"):
        SQLiteDatabase(path, dataset="synthetic")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    memory = SQLiteTopicMemory(SQLiteDatabase(path, dataset="synthetic"))
    assert memory.draft(topic.topic_id)["payload"] == '{"invented":"preserved"}'
    assert memory.order_state(topic.topic_id) is None


def test_timer_runs_without_incoming_and_stops_on_failure():
    called = threading.Event()

    class Door:
        async def run_due(self):
            called.set()
            raise ValueError("invented storage failure")

    runtime = FrontDoorRuntime(Door(), timer_seconds=0.01)
    runtime.start_timer()
    assert called.wait(2)
    runtime.close()
    assert isinstance(runtime.timer_error, ValueError)
    assert not runtime._thread.is_alive()


def test_timer_waits_for_an_in_flight_turn():
    entered, release, tick = threading.Event(), threading.Event(), threading.Event()
    trace = []

    class Door:
        async def receive(self, event):
            entered.set()
            assert release.wait(2)
            trace.append("turn")

        async def run_due(self):
            trace.append("tick")
            tick.set()
            return 0

    runtime = FrontDoorRuntime(Door())
    worker = threading.Thread(target=lambda: runtime.receive(None))
    worker.start()
    assert entered.wait(2)
    runtime.start_timer()
    assert not tick.wait(0.02)
    release.set()
    worker.join(2)
    assert tick.wait(2)
    runtime.close()
    assert trace == ["turn", "tick"]


def test_failed_reopen_keeps_the_original_draft(world):
    runtime = world.runtime()
    started = runtime.receive(world.event(menu=TopicKind.ORDER))
    runtime.receive(world.event("Invented Name"))
    world.clock.now += timedelta(hours=25)
    runtime.run_due()
    original = world.memory.draft(started.topic_id)["payload"]
    world.host.account_override = {"merchant_id": "another-merchant"}
    with pytest.raises(ValueError, match="does not belong"):
        runtime.receive(world.event(choice=OPEN_DRAFT + str(started.topic_id)))
    assert world.memory.active(world.person) is None
    assert world.memory.draft(started.topic_id)["payload"] == original


def test_missing_active_state_never_starts_a_replacement_order(world):
    runtime = world.runtime()
    started = runtime.receive(world.event(menu=TopicKind.ORDER))
    with world.memory.database.transaction(write=True) as db:
        db.execute("DELETE FROM topic_order_state WHERE topic_id=?", (str(started.topic_id),))
    with pytest.raises(ValueError, match="Active order state is missing"):
        runtime.receive(world.event("Invented Name"))
    assert world.host.seen == [] and world.host.sessions == {}
