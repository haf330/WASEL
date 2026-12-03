"""SV38 reply timings: each order-model call records its phase and seconds, and each handled
message or burst records how long it waited and how long it took. Recording only: turns are
unchanged. Scripted transport and stand-in tasks; no model or provider calls."""

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from test_front_door import MERCHANT, Coordination, Task
from test_message_bursts import Bursty

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import FrontDoor, Incoming
from wasel_core.conversation.topics import BurstTimings, TopicKind
from wasel_core.geography.execution import LimitReached
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.intake_turn import ROUTES, Endpoint, IntakeUsage, TechnicalFailure
from wasel_runtime.service import TurnTimings


def rows(path, table, columns):
    with sqlite3.connect(path) as db:
        return db.execute(f"SELECT {columns} FROM {table} ORDER BY id").fetchall()


# The order model's usage records.


def test_an_older_usage_file_gains_the_timing_columns_and_keeps_its_rows(tmp_path):
    path = tmp_path / "calls.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE attempts(id INTEGER PRIMARY KEY, status TEXT, model TEXT, "
            "provider TEXT, reported TEXT, prompt_tokens INTEGER, completion_tokens INTEGER)"
        )
        db.execute("INSERT INTO attempts(status,reported) VALUES('returned','0.001')")
    usage = IntakeUsage(path)
    IntakeUsage(path)  # opening again changes nothing
    assert usage.view()["calls"] == 1 and usage.view()["reported_usd"] == "0.001"
    assert rows(path, "attempts", "phase, seconds") == [(None, None)]


def test_a_returned_call_keeps_its_phase_seconds_and_reused_tokens(tmp_path):
    usage = IntakeUsage(tmp_path / "calls.sqlite3")
    attempt = usage.reserve("m", "p", phase="reply", check_seconds=0.4)
    reply = {"usage": {"cost": 0.001, "prompt_tokens": 900, "prompt_tokens_details": {}}}
    reply["usage"]["prompt_tokens_details"]["cached_tokens"] = 640
    usage.finish(attempt, reply, seconds=3.25)
    usage.elapsed(attempt, 99.0)  # never overwrites the recorded time
    ((phase, started, seconds, check, cached),) = rows(
        usage.path, "attempts", "phase, started_at, seconds, check_seconds, cached_tokens"
    )
    assert (phase, seconds, check, cached) == ("reply", 3.25, 0.4, 640)
    assert datetime.fromisoformat(started).tzinfo is not None


def test_a_refused_reading_keeps_its_reason_with_the_call(tmp_path):
    usage = IntakeUsage(tmp_path / "calls.sqlite3")
    attempt = usage.reserve("m", "p", phase="proposal")
    usage.refused(attempt, '[{"field": "order_price", "reason": "evidence"}]')
    assert rows(usage.path, "attempts", "refused") == [
        ('[{"field": "order_price", "reason": "evidence"}]',)
    ]


class Recorded(Endpoint):
    """The real request code on a scripted transport; route checks pass without network."""

    def __init__(self, usage, status=200):
        super().__init__("key", usage, True, model="openai/m", provider="openai")
        self.status = status
        self.verified_at[("openai/m", "openai", False)] = 10**12
        self.route_names[("openai/m", "openai")] = "OpenAI"

    def answer(self, request):
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "busy"}})
        return httpx.Response(
            200,
            json={
                "model": "openai/m",
                "provider": "OpenAI",
                "choices": [{"message": {"content": "Hello"}, "finish_reason": "stop"}],
                "usage": {"cost": 0.0002, "prompt_tokens": 50, "completion_tokens": 5},
            },
        )


@pytest.fixture
def transport(monkeypatch):
    holder = SimpleNamespace(endpoint=None)
    real = httpx.Client

    def client(**options):
        return real(transport=httpx.MockTransport(holder.endpoint.answer), **options)

    monkeypatch.setattr("wasel_runtime.intake_turn.httpx.Client", client)
    return holder


def test_each_order_model_call_records_its_phase_and_seconds(tmp_path, transport):
    usage = IntakeUsage(tmp_path / "calls.sqlite3")
    transport.endpoint = endpoint = Recorded(usage)
    message, details = endpoint.generate(
        [{"role": "system", "content": "x"}], proposal=False, timeout=5
    )
    assert message["content"] == "Hello"
    assert details["phase"] == "reply" and details["seconds"] >= 0
    ((status, phase, seconds),) = rows(usage.path, "attempts", "status, phase, seconds")
    assert (status, phase) == ("returned", "reply") and seconds >= 0


def test_successful_intake_calls_reuse_headroom_under_a_limit(tmp_path, transport):
    path = tmp_path / "budget.sqlite3"
    limit = Decimal("0.08")
    UsageLedger.initialize(path, limit)
    ledger = UsageLedger(path, limit)
    usage = IntakeUsage(tmp_path / "calls.sqlite3", ledger=ledger)
    transport.endpoint = endpoint = Recorded(usage)
    for _ in range(2):
        endpoint.generate([{"role": "system", "content": "x"}], proposal=False, timeout=5)
    assert usage.view()["calls"] == 2
    assert ledger.reserved_usd == Decimal("0.0004")


@pytest.mark.parametrize(
    ("reply", "trusted"),
    [({"usage": {}}, True), ({"usage": {"cost": "0.001"}}, False)],
)
def test_intake_holds_the_bound_when_no_cost_can_be_trusted(tmp_path, reply, trusted):
    path = tmp_path / "budget.sqlite3"
    limit = Decimal("0.08")
    UsageLedger.initialize(path, limit)
    ledger = UsageLedger(path, limit)
    usage = IntakeUsage(tmp_path / "calls.sqlite3", ledger=ledger)
    attempt = usage.reserve("m", "p")
    # A restarted caller can still see the reservation associated with this attempt.
    usage = IntakeUsage(usage.path, ledger=UsageLedger(path, limit))
    usage.finish(attempt, reply, trusted=trusted)
    assert ledger.reserved_usd == Decimal("0.06")
    with pytest.raises(LimitReached, match="usage_budget_exhausted"):
        usage.reserve("m", "p")


def test_a_failed_call_still_records_how_long_it_took(tmp_path, transport):
    path = tmp_path / "budget.sqlite3"
    UsageLedger.initialize(path, None)
    ledger = UsageLedger(path, None)
    usage = IntakeUsage(tmp_path / "calls.sqlite3", ledger=ledger)
    transport.endpoint = endpoint = Recorded(usage, status=503)
    with pytest.raises(TechnicalFailure):
        endpoint.generate([{"role": "system", "content": "x"}], proposal=True, timeout=5)
    ((status, phase, seconds),) = rows(usage.path, "attempts", "status, phase, seconds")
    assert (status, phase) == ("reserved", "proposal") and seconds is not None
    assert ledger.reserved_usd == Decimal("0.06")


class Checked(Endpoint):
    """Route chain whose checks take measurable time; the call itself is a stand-in."""

    def __init__(self, outcomes):
        super().__init__("key", None, True, routes=ROUTES)
        self.outcomes, self.seen = list(outcomes), []
        self.pause = lambda seconds: None

    def verify(self, model=None, provider=None, *, audit=False):
        self.verified_at[(model, provider, audit)] = 10**12

    def _ready(self, model, provider, audit):
        if (model, provider, audit) not in self.verified_at:
            self.verify(model, provider, audit=audit)
            import time

            time.sleep(0.01)

    def _generate(self, messages, model, provider, **options):
        self.seen.append(options.get("check_seconds"))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return {"content": outcome}, {}


def test_route_check_time_goes_with_the_first_call_after_the_check():
    endpoint = Checked([TechnicalFailure("Model request failed (HTTP 429)."), "ok", "again"])
    endpoint.generate([], proposal=True, timeout=5)
    endpoint.generate([], proposal=True, timeout=5)
    first, retry, later = endpoint.seen
    assert first >= 0.01 and retry is None and later is None


# Turn timings.


@pytest.fixture
def world(tmp_path):
    path = tmp_path / "app.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    memory = SQLiteTopicMemory(SQLiteDatabase(path, dataset="synthetic"))
    w = SimpleNamespace(memory=memory, n=0, order=Bursty("Order"))
    w.now = datetime(2026, 11, 17, 9, tzinfo=UTC)
    w.timings = TurnTimings(tmp_path / "usage" / "turns.sqlite3")
    w.door = FrontDoor(
        memory,
        RecordingMessagingAdapter(),
        {TopicKind.ORDER: w.order, TopicKind.PICKUP: Task("Pickup")},
        Coordination(),
        lambda: w.now,
        bursts=BurstTimings(),
        record_turn=w.timings,
    )

    def send(text="", **fields):
        w.n += 1
        fields.setdefault("dedupe_key", f"in-{w.n}")
        return asyncio.run(w.door.receive(Incoming(person=MERCHANT, text=text, **fields)))

    def later(seconds):
        w.now += timedelta(seconds=seconds)
        return asyncio.run(w.door.run_bursts())

    w.send, w.later = send, later
    w.turns = lambda: rows(
        w.timings.path,
        "turns",
        "messages, outcome, waited_seconds, since_first_seconds, handled_seconds",
    )
    return w


def test_a_burst_records_its_wait_since_the_last_and_first_message(world):
    world.send(menu=TopicKind.ORDER)
    world.send("Name is Rana")
    world.later(3)
    world.send("phone 03 111222")
    world.later(7.5)
    menu, burst = world.turns()
    assert menu[:3] == (1, "started", 0.0)
    assert burst[:4] == (2, "task", 7.5, 10.5) and burst[4] >= 0


def test_a_failed_turn_is_timed_too(world):
    world.send(menu=TopicKind.ORDER)
    world.order.fail_next = True
    world.send("Name is Rana")
    world.later(8)
    assert world.turns()[-1][:2] == (1, "failed")


def test_a_timing_file_that_cannot_be_written_never_stops_a_turn(world):
    world.timings.path.unlink()
    world.timings.path.mkdir()  # a folder where the file should be: every write fails
    assert world.send(menu=TopicKind.ORDER).route == "started"
    assert world.timings.failures == 1
