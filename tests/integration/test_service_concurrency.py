"""Bounded concurrency, per-person/per-case locking, MB1 interleavings, shared contacts,
and SQLite WAL contention tests for WASEL.

All offline with scripted models, local simulator/synthetic accounts, PretendFrinzo, and
real SQLite (zero live model or external network calls).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from test_coordination_records import DRIVER
from test_investigation_agent import Models, ask, step
from test_pickup_conversation import ScriptedModel, turn
from test_service import DETAILS, Model, expand
from test_service_coordination import HOLDER, SHOP, staffed

from wasel_core.conversation.front_door import Incoming, TurnTiming
from wasel_core.conversation.topics import BurstTimings, RetryTimings, TopicKind
from wasel_core.coordination.investigation.agent import case_file_content
from wasel_core.domain.messaging import MessageRecipient, TextMessage
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.channel import LocalChannel
from wasel_runtime.frinzo.channel import FrinzoChannel
from wasel_runtime.frinzo.fake import PretendFrinzo, PretendFrinzoTransport
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.http import create_app
from wasel_runtime.intake_turn import CALL_RESERVATION, IntakeUsage
from wasel_runtime.operations_page import render
from wasel_runtime.service import Service
from wasel_runtime.settings import (
    FrinzoSettings,
    RuntimeSettings,
    ServiceSettings,
    load_settings,
)
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.fixtures import load_catalogs
from wasel_runtime.simulator.state import SimulatorState

MERCHANT_ALPHA = MessageRecipient(channel="whatsapp", recipient_reference="fixture-merchant-sender")
MERCHANT_BETA = MessageRecipient(
    channel="whatsapp", recipient_reference="fixture-merchant-beta-sender"
)
MERCHANT_GAMMA = MessageRecipient(
    channel="whatsapp", recipient_reference="fixture-merchant-gamma-sender"
)
MERCHANT_DELTA = MessageRecipient(
    channel="whatsapp", recipient_reference="fixture-merchant-delta-sender"
)


class _ConcurrentOrderModel(Model):
    """Thread-safe scripted order model supporting barriers/gates on proposal turns."""

    def __init__(self, *, on_proposal=None):
        super().__init__()
        self._lock = threading.Lock()
        self.on_proposal = on_proposal

    def generate(self, messages, *, proposal, audit=False, **kwargs):
        raw = json.loads(messages[-1]["content"]) if proposal and not audit else {}
        # OC6: a completion check is the same turn's second reading, not a new turn.
        if proposal and not audit and self.on_proposal is not None and "request" in raw:
            context = expand(raw["request"], raw["shared_values"], raw["reference_key"])
            self.on_proposal(context)
        with self._lock:
            return super().generate(messages, proposal=proposal, audit=audit, **kwargs)


class _ThreadSafeModels(Models):
    """Thread-safe wrapper around investigation scripted models with per-call hooks."""

    def __init__(self, *, on_decide=None):
        super().__init__()
        self._lock = threading.Lock()
        self.on_decide = on_decide
        for name, script_obj in list(self.m.items()):
            orig_complete = script_obj.complete

            async def _locked_complete(messages, context, _orig=orig_complete, _name=name):
                if _name == "decide" and self.on_decide is not None:
                    self.on_decide(case_file_content(messages))
                with self._lock:
                    return await _orig(messages, context)

            script_obj.complete = _locked_complete


def _make_four_merchant_settings(
    tmp_path: Path,
    *,
    max_turn_workers: int = 8,
    max_coordination_workers: int = 4,
    coordination_merchants: tuple[str, ...] = (),
    bursts: BurstTimings | None = None,
    usage_directory: Path | None = None,
) -> tuple[RuntimeSettings, SimulatedCompany]:
    folder = tmp_path / "svc"
    folder.mkdir(parents=True, exist_ok=True)
    accounts = json.loads(Path("examples/accounts.json").read_text(encoding="utf-8"))
    for tag in ("gamma", "delta"):
        merchant_id = f"fixture-merchant-{tag}"
        sender = f"fixture-merchant-{tag}-sender"
        accounts["merchants"].append(
            {
                "merchant_id": merchant_id,
                "display_name": f"Fixture {tag.title()} Shop",
                "defaults": {},
                "pickup": {
                    "pickup_address": f"Invented pickup street {tag}",
                    "pickup_branch_id": "fixture-branch",
                },
                "coordination_contact": {
                    "channel": "whatsapp",
                    "recipient_reference": sender,
                },
            }
        )
        accounts["accounts"].append(
            {
                "actor_reference": sender,
                "actor_id": f"fixture-merchant-{tag}-actor",
                "entry_mode": "merchant",
                "merchant_ids": [merchant_id],
            }
        )
    accounts["accounts"][-3]["merchant_ids"] = [
        "fixture-merchant",
        "fixture-merchant-beta",
        "fixture-merchant-gamma",
        "fixture-merchant-delta",
    ]
    accounts_path = folder / "accounts.json"
    accounts_path.write_text(json.dumps(accounts), encoding="utf-8")

    base = load_settings(Path("examples/simulator.toml"))
    svc_opts = ServiceSettings(
        usage_directory=usage_directory or (folder / "usage"),
        max_turn_workers=max_turn_workers,
        max_coordination_workers=max_coordination_workers,
        coordination_merchants=coordination_merchants,
        coordination_seconds=60.0,
        bursts=bursts or BurstTimings(),
        retries=RetryTimings(delays_seconds=()),
    )
    settings = base.model_copy(
        update={
            "application_database": folder / "application.sqlite3",
            "simulator_database": folder / "simulator.sqlite3",
            "accounts_file": accounts_path,
            "port": 0,
            "service": svc_opts,
        }
    )
    SimulatorState.initialize(settings.simulator_database)
    SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
    catalogs = load_catalogs(settings)
    return settings, SimulatedCompany(settings, catalogs=catalogs)


def _check_integrity(db_path: Path) -> None:
    if not db_path.is_file():
        return
    with sqlite3.connect(db_path) as con:
        rows = con.execute("PRAGMA integrity_check").fetchall()
    assert rows == [("ok",)], f"{db_path} integrity check failed: {rows}"


def _make_clock(start: datetime | None = None):
    now = {"t": start or datetime(2026, 11, 18, 9, tzinfo=UTC)}
    lock = threading.Lock()

    def clock() -> datetime:
        with lock:
            now["t"] += timedelta(milliseconds=1)
            return now["t"]

    return clock, lock


def test_concurrent_merchants_reach_order_and_pickup_barrier_simultaneously(tmp_path):
    settings, company = _make_four_merchant_settings(tmp_path, max_turn_workers=4)
    company.state.add_portal_order("fixture-merchant-beta")
    barrier = threading.Barrier(2, timeout=5)
    saw_barrier = []
    hook_lock = threading.Lock()

    def wait_barrier(context):
        text = context["conversation"][-1]["text"]
        if text.startswith("it is a normal parcel") or text == "New order for Rana Khoury":
            # Only block during the first burst that collects details for each merchant.
            pass
        if text == DETAILS[-1][2]:
            barrier.wait()
            with hook_lock:
                saw_barrier.append(text)

    order_model = _ConcurrentOrderModel(on_proposal=wait_barrier)
    pickup_barrier = threading.Barrier(2, timeout=5)
    pickup_lock = threading.Lock()

    class BarrierPickupModel(ScriptedModel):
        async def complete(self, messages, context):
            with pickup_lock:
                if not self.outputs:
                    raise AssertionError("missing pickup scripted reply")
            await asyncio.to_thread(pickup_barrier.wait)
            with pickup_lock:
                return await super().complete(messages, context)

    pickup_model = BarrierPickupModel()
    clock, _ = _make_clock()
    service = Service(
        settings,
        endpoint=order_model,
        company=company,
        clock=clock,
        pickup_conversation=lambda coordinator: __import__(
            "wasel_core.pickup.conversation", fromlist=["PickupConversation"]
        ).PickupConversation(coordinator, pickup_model),
    )
    try:
        seq = {"n": 0}
        seq_lock = threading.Lock()

        def next_id():
            with seq_lock:
                seq["n"] += 1
                return f"ord-{seq['n']}"

        assert (
            service.receive(
                Incoming(person=MERCHANT_ALPHA, text="", dedupe_key=next_id(), menu=TopicKind.ORDER)
            ).route
            == "started"
        )
        assert (
            service.receive(
                Incoming(person=MERCHANT_BETA, text="", dedupe_key=next_id(), menu=TopicKind.ORDER)
            ).route
            == "started"
        )
        for _, _, text, _ in DETAILS:
            assert (
                service.receive(
                    Incoming(person=MERCHANT_ALPHA, text=text, dedupe_key=next_id())
                ).route
                == "held"
            )
            assert (
                service.receive(
                    Incoming(person=MERCHANT_BETA, text=text, dedupe_key=next_id())
                ).route
                == "held"
            )
        # Both merchants execute concurrently inside run_bursts and pass the 2-way barrier.
        assert service.runtime.run_bursts(force=True) == 2
        assert len(saw_barrier) == 2

        order_model.on_proposal = None
        for person in (MERCHANT_ALPHA, MERCHANT_BETA):
            service.receive(Incoming(person=person, text="That is all.", dedupe_key=next_id()))
        assert service.runtime.run_bursts(force=True) == 2
        for person in (MERCHANT_ALPHA, MERCHANT_BETA):
            service.receive(Incoming(person=person, text="Yes", dedupe_key=next_id()))
        assert service.runtime.run_bursts(force=True) == 2
        service.work_once()
        assert service.health()["jobs"] == {"done": 2}

        # Now prove OrderTask (ALPHA) and PickupTask (BETA) also reach a barrier simultaneously.
        order_barrier = threading.Barrier(2, timeout=5)
        order_reached = []

        def both_barriers(context):
            if context["conversation"][-1]["text"] == DETAILS[-1][2]:
                order_barrier.wait()
                order_reached.append("order")

        order_model.on_proposal = both_barriers
        pickup_barrier = order_barrier
        pickup_model.outputs.append(
            turn("add_notes", ready_time="at 5", reply="Car or motorcycle?")
        )

        assert (
            service.receive(
                Incoming(person=MERCHANT_ALPHA, text="", dedupe_key=next_id(), menu=TopicKind.ORDER)
            ).route
            == "started"
        )
        assert (
            service.receive(
                Incoming(person=MERCHANT_BETA, text="", dedupe_key=next_id(), menu=TopicKind.PICKUP)
            ).route
            == "started"
        )
        for _, _, text, _ in DETAILS:
            service.receive(Incoming(person=MERCHANT_ALPHA, text=text, dedupe_key=next_id()))
        service.receive(Incoming(person=MERCHANT_BETA, text="ready at 5", dedupe_key=next_id()))

        assert service.runtime.run_bursts(force=True) == 2
        assert order_reached == ["order"]
        assert service.lock_wait_failures() == 0
    finally:
        service.stop()


def test_concurrent_bursts_and_midturn_mb1_newer_message_protection(tmp_path):
    settings, company = _make_four_merchant_settings(tmp_path, max_turn_workers=4)
    alpha_started = threading.Event()
    alpha_release = threading.Event()
    alpha_gated = {"done": False}
    alpha_lock = threading.Lock()

    def gate_alpha(context):
        merchant_msgs = [m["text"] for m in context["conversation"] if m["role"] == "merchant"]
        if DETAILS[0][2] in merchant_msgs and "correction" not in " ".join(merchant_msgs):
            with alpha_lock:
                first_time = not alpha_gated["done"]
                alpha_gated["done"] = True
            if first_time:
                alpha_started.set()
                assert alpha_release.wait(5)

    model = _ConcurrentOrderModel(on_proposal=gate_alpha)
    clock, _ = _make_clock()
    service = Service(settings, endpoint=model, company=company, clock=clock)
    try:
        assert (
            service.receive(
                Incoming(person=MERCHANT_ALPHA, text="", dedupe_key="a-menu", menu=TopicKind.ORDER)
            ).route
            == "started"
        )
        assert (
            service.receive(
                Incoming(person=MERCHANT_BETA, text="", dedupe_key="b-menu", menu=TopicKind.ORDER)
            ).route
            == "started"
        )
        assert (
            service.receive(
                Incoming(person=MERCHANT_ALPHA, text=DETAILS[0][2], dedupe_key="a-1")
            ).route
            == "held"
        )

        # Start ALPHA's turn on one thread and wait until it sits inside its model call.
        alpha_thread = threading.Thread(
            target=lambda: asyncio.run(
                service.door.flush_person(MERCHANT_ALPHA, non_blocking=False)
            )
        )
        alpha_thread.start()
        assert alpha_started.wait(5)

        alpha_replies_before = sum(
            1 for m in service.messaging.messages if m.recipient == MERCHANT_ALPHA
        )

        # 1) Mid-turn newer text for ALPHA holds at once without waiting for its turn lock.
        routed_late = service.receive(
            Incoming(person=MERCHANT_ALPHA, text="correction from merchant", dedupe_key="a-2")
        )
        assert routed_late.route == "held"

        # 2) Meanwhile BETA runs its own full burst completely unblocked by stalled ALPHA.
        for idx, (_, _, text, _) in enumerate(DETAILS):
            assert (
                service.receive(
                    Incoming(person=MERCHANT_BETA, text=text, dedupe_key=f"b-{idx}")
                ).route
                == "held"
            )
        assert service.runtime.run_bursts(force=True) >= 1
        assert any(
            m.recipient == MERCHANT_BETA and "Noted. Anything else?" in m.text
            for m in service.messaging.messages
        )

        # 3) Release ALPHA's in-flight turn: MB1 must withhold its stale reply!
        alpha_release.set()
        alpha_thread.join(timeout=5)
        alpha_replies_during_stale = sum(
            1 for m in service.messaging.messages if m.recipient == MERCHANT_ALPHA
        )
        assert alpha_replies_during_stale == alpha_replies_before

        # 4) Next burst processes ALPHA's newer message cleanly and produces a reply.
        assert service.runtime.run_bursts(force=True) == 1
        alpha_replies_after = sum(
            1 for m in service.messaging.messages if m.recipient == MERCHANT_ALPHA
        )
        assert alpha_replies_after == alpha_replies_before + 1
    finally:
        service.stop()


def test_parallel_order_intake_unblocked_by_stalled_coordination_wake(tmp_path):
    settings, company = _make_four_merchant_settings(
        tmp_path,
        max_turn_workers=4,
        max_coordination_workers=2,
        coordination_merchants=("fixture-merchant",),
    )
    number = company.state.add_portal_order("fixture-merchant")
    company.coordination.add_step(
        number, "Delayed", holder=DRIVER, branch_id="current", reason="No Answer لم يرد"
    )
    company.coordination.set_delivery_branch(number, "delivery")
    company.coordination.set_order_details(
        number,
        {
            "customer_name": "Invented Customer",
            "customer_phone": "03 000111",
            "address": "Invented street 5, Beirut",
            "order_price": "30",
        },
    )

    wake_entered = threading.Event()
    wake_release = threading.Event()
    models = _ThreadSafeModels(
        on_decide=lambda _payload: (wake_entered.set(), wake_release.wait(5))
    )
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]))
    models.m["decide"].default = step("wait")

    clock, _ = _make_clock()
    service = Service(
        settings,
        endpoint=Model(),
        company=company,
        clock=clock,
        coordinator=lambda store, messaging, firm, policy, clk: models.factory(
            store, messaging, firm, staffed(policy), clk
        ),
    )
    coord_errors = []
    coord_thread = threading.Thread(
        target=lambda: _run_capture(service.coordinate_once, coord_errors)
    )
    try:
        coord_thread.start()
        assert wake_entered.wait(5)

        # While coordinate_once() stalls mid-wake, BETA runs an entire order turn unblocked.
        t0 = time.monotonic()
        assert (
            service.receive(
                Incoming(person=MERCHANT_BETA, text="", dedupe_key="beta-m", menu=TopicKind.ORDER)
            ).route
            == "started"
        )
        for idx, (_, _, text, _) in enumerate(DETAILS):
            assert (
                service.receive(
                    Incoming(person=MERCHANT_BETA, text=text, dedupe_key=f"beta-{idx}")
                ).route
                == "held"
            )
        assert service.runtime.run_bursts(force=True) == 1
        assert time.monotonic() - t0 < 2.0
        assert any(
            m.recipient == MERCHANT_BETA and "Noted. Anything else?" in m.text
            for m in service.messaging.messages
        )
    finally:
        wake_release.set()
        coord_thread.join(timeout=5)
        service.stop()

    assert not coord_errors
    assert any(
        m.recipient == HOLDER and "What happened?" in m.text for m in service.messaging.messages
    )


def _run_capture(fn, errors: list[BaseException]) -> None:
    try:
        fn()
    except BaseException as exc:  # pragma: no cover - surfaced by assert
        errors.append(exc)


def test_shared_contact_coordination_cases_and_outbox_release_atomicity(tmp_path):
    # Part A: two parallel cases sharing CURRENT_MANAGER reach a 2-way barrier during AI
    # planning, then deliver labeled reports safely without blocking or lock-order violations.
    settings, company = _make_four_merchant_settings(
        tmp_path,
        max_turn_workers=4,
        max_coordination_workers=4,
        coordination_merchants=("fixture-merchant", "fixture-merchant-beta"),
    )
    for merchant in ("fixture-merchant", "fixture-merchant-beta"):
        num = company.state.add_portal_order(merchant)
        company.coordination.add_step(
            num, "Delayed", holder=DRIVER, branch_id="current", reason="No Answer لم يرد"
        )
        company.coordination.set_delivery_branch(num, "delivery")
        company.coordination.set_order_details(
            num,
            {
                "customer_name": f"Customer {merchant}",
                "customer_phone": "03 000111",
                "address": "Invented street 5, Beirut",
                "order_price": "30",
            },
        )

    case_barrier = threading.Barrier(2, timeout=5)
    barrier_hits = []
    barrier_lock = threading.Lock()

    def on_decide(_payload):
        with barrier_lock:
            if len(barrier_hits) >= 2:
                return
            barrier_hits.append(threading.get_ident())
        case_barrier.wait()

    models = _ThreadSafeModels(on_decide=on_decide)
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "Shared driver status check?")]),
        step("ask", ask=[ask("parcel_holder", "Shared driver status check?")]),
    )
    models.m["decide"].default = step("wait")

    clock, _ = _make_clock()
    service = Service(
        settings,
        endpoint=Model(),
        company=company,
        clock=clock,
        coordinator=lambda store, messaging, firm, policy, clk: models.factory(
            store, messaging, firm, staffed(policy), clk
        ),
    )
    try:
        service.coordinate_once()
        assert len(barrier_hits) == 2
        to_shared_holder = [m for m in service.messaging.messages if m.recipient == HOLDER]
        assert len(to_shared_holder) == 2
        assert service.health()["active_coordination_workers"] == 0
        assert service.lock_wait_failures() == 0

        # Part B: concurrent outbox send to SHOP vs order finish/outbox release on SHOP.
        assert (
            service.receive(
                Incoming(person=SHOP, text="", dedupe_key="s-menu", menu=TopicKind.ORDER)
            ).route
            == "started"
        )
        for idx, (_, _, text, _) in enumerate(DETAILS):
            service.receive(Incoming(person=SHOP, text=text, dedupe_key=f"s-det-{idx}"))
        assert service.runtime.run_bursts(force=True) == 1
        service.receive(Incoming(person=SHOP, text="That is all.", dedupe_key="s-done"))
        assert service.runtime.run_bursts(force=True) == 1
        service.receive(Incoming(person=SHOP, text="Yes", dedupe_key="s-yes"))

        go_barrier = threading.Barrier(2, timeout=5)
        errors = []
        send_ref = uuid4()

        def finish_order():
            try:
                go_barrier.wait()
                # Like the real burst timer loop: if send_text holds SHOP's lock on pass 1,
                # non-blocking run_bursts skips cleanly and finishes on the next pass once free.
                while service.memory.pending(SHOP):
                    if service.runtime.run_bursts(force=True) == 0:
                        time.sleep(0.005)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        def send_coord_to_shop():
            try:
                go_barrier.wait()
                asyncio.run(
                    service.outbox.send_text(
                        TextMessage(
                            message_reference=send_ref,
                            recipient=SHOP,
                            text="Order SIM-1 — please confirm address update",
                        )
                    )
                )
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        t1 = threading.Thread(target=finish_order)
        t2 = threading.Thread(target=send_coord_to_shop)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert not errors
        assert service.memory.active(SHOP) is None
        assert service.memory.held(SHOP) == ()
        assert service.memory.all_held() == ()
        assert any(
            m.recipient == SHOP and "please confirm address update" in m.text
            for m in service.messaging.messages
        )
    finally:
        service.stop()


def test_midwake_company_event_triggers_rewake_without_losing_update(tmp_path):
    settings, company = _make_four_merchant_settings(
        tmp_path,
        max_turn_workers=4,
        max_coordination_workers=2,
        coordination_merchants=("fixture-merchant",),
    )
    number = company.state.add_portal_order("fixture-merchant")
    company.coordination.add_step(
        number, "Delayed", holder=DRIVER, branch_id="current", reason="No Answer لم يرد"
    )
    company.coordination.set_delivery_branch(number, "delivery")
    company.coordination.set_order_details(
        number,
        {
            "customer_name": "Invented Customer",
            "customer_phone": "03 000111",
            "address": "Invented street 5, Beirut",
            "order_price": "30",
        },
    )

    first_wake_entered = threading.Event()
    allow_first_wake = threading.Event()
    calls = {"n": 0}

    models = _ThreadSafeModels()

    def hook(payload):
        calls["n"] += 1
        if calls["n"] == 1:
            first_wake_entered.set()
            assert allow_first_wake.wait(5)

    models.on_decide = hook
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "First question?")]),
        step("ask", ask=[ask("merchant", "Second question after mid-wake update?")]),
    )
    models.m["decide"].default = step("wait")

    clock, _ = _make_clock()
    service = Service(
        settings,
        endpoint=Model(),
        company=company,
        clock=clock,
        coordinator=lambda store, messaging, firm, policy, clk: models.factory(
            store, messaging, firm, staffed(policy), clk
        ),
    )
    try:
        # Poll once cleanly without running _wake directly via service.coordinator.poll_delays?
        # Easier: let coordinate_once run the first wake, and while it pauses inside decide,
        # record a new company event + due WAKE deadline on the case store.
        err = []
        t = threading.Thread(target=lambda: _run_capture(service.coordinate_once, err))
        t.start()
        assert first_wake_entered.wait(5)

        cases = service.coordinator.store.cases_for_order("fixture-merchant", number)
        assert len(cases) == 1
        # Simulate a concurrent company feed event arriving while _wake is mid-turn:
        # increments the case watermark without blocking behind case_locks, causing _wake's
        # post-turn check to automatically trigger a second pass.
        service.coordinator.store.record_feed_event(
            "fixture-merchant",
            "mid-wake-feed-1",
            "order_changed",
            number,
            "updated",
            at=clock(),
        )
        allow_first_wake.set()
        t.join(timeout=5)
        assert not err

        # Because case_watermark changed and deadline is due, _wake automatically ran pass #2
        # without requiring another coordinate_once() call!
        assert calls["n"] >= 2
        assert any(
            m.recipient == SHOP and "Second question after mid-wake update?" in m.text
            for m in service.messaging.messages
        )
    finally:
        service.stop()


def test_high_contention_sqlite_writes_wal_usage_and_frinzo(tmp_path):
    usage_dir = tmp_path / "svc" / "usage"
    settings, company = _make_four_merchant_settings(
        tmp_path, max_turn_workers=6, usage_directory=usage_dir
    )
    frinzo_now = {"t": datetime(2026, 11, 18, 12, tzinfo=UTC)}
    frinzo_lock = threading.Lock()

    def f_clock():
        with frinzo_lock:
            return frinzo_now["t"]

    frinzo = PretendFrinzo(clock=f_clock)
    database = SQLiteDatabase(settings.application_database, dataset="synthetic", wal=True)
    frinzo_cfg = FrinzoSettings(base_url="http://frinzo.test", business_number_id="TEST_NUMBER")
    frinzo_channel = FrinzoChannel(
        database,
        frinzo_cfg,
        token=frinzo.token,
        secret=frinzo.secret,
        clock=f_clock,
        transport=PretendFrinzoTransport(frinzo),
    )
    service = Service(settings, endpoint=Model(), company=company, messaging=frinzo_channel)
    service.frinzo = frinzo_channel

    reservations = UsageLedger.open_or_initialize(
        usage_dir / "reservations.sqlite3", expected_limit=None
    )
    pickup_ledger = UsageLedger.open_or_initialize(
        usage_dir / "pickup-usage.sqlite3", expected_limit=Decimal("1000.00")
    )
    calls_usage = IntakeUsage(usage_dir / "calls.sqlite3", ledger=reservations)
    timings = service.turn_timings

    try:
        # Verify WAL mode is active on service DB files.
        with sqlite3.connect(settings.application_database) as con:
            assert con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        with sqlite3.connect(settings.simulator_database) as con:
            assert con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"

        threads = 6
        per_thread = 12
        errors = []
        unique_sends = threads * per_thread

        def worker(tid: int):
            try:
                for i in range(per_thread):
                    idx = tid * per_thread + i
                    # 1) IntakeUsage reserve (reserves CALL_RESERVATION in UsageLedger) & finish
                    attempt = calls_usage.reserve("openai/gpt-test", "openai", phase="proposal")
                    calls_usage.finish(
                        attempt,
                        {"usage": {"cost": "0.02"}},
                        seconds=0.1,
                    )
                    # 2) Direct UsageLedger reservation on pickup ledger
                    pickup_ledger.reserve(Decimal("0.05"))
                    # 3) TurnTimings writes
                    timings(
                        TurnTiming(
                            person=MERCHANT_ALPHA.recipient_reference,
                            messages=1,
                            outcome="handled",
                            started_at=datetime(2026, 11, 18, 12, tzinfo=UTC),
                            waited_seconds=0.5,
                            since_first_seconds=0.6,
                            handled_seconds=0.1,
                        )
                    )

                    # 4) Application SQLite seen_messages + turn_failures + jobs writes
                    with database.transaction(write=True) as con:
                        con.execute(
                            "INSERT INTO seen_messages (identity, recorded_at) VALUES (?, ?)",
                            (f"msg-{idx}", datetime.now(UTC).isoformat()),
                        )
                    service.memory.record_turn_failure(
                        MERCHANT_ALPHA,
                        1,
                        "synthetic contention probe",
                        [f"text-{idx}"],
                        datetime.now(UTC),
                    )
                    with service.jobs._connect(write=True) as con:
                        con.execute(
                            "INSERT INTO jobs (id, merchant, language, confirmation, phase, "
                            "error, changed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                f"job-{idx}",
                                "fixture-merchant",
                                "en",
                                f"conf-{idx}",
                                "done",
                                None,
                                "2026-11-18T12:00:00Z",
                            ),
                        )

                    # 5) FrinzoChannel concurrent outbound send + inbound duplicate/unique events
                    ref = uuid4()
                    res = asyncio.run(
                        frinzo_channel.send_text(
                            TextMessage(
                                message_reference=ref,
                                recipient=MERCHANT_ALPHA,
                                text=f"Concurrent notice {idx}",
                            )
                        )
                    )
                    assert res.status == "accepted"
                    event_payload = {
                        "event_id": f"ev-{idx}",
                        "type": "message.received",
                        "occurred_at": "2026-11-18T12:00:00Z",
                        "data": {
                            "sender_reference": MERCHANT_ALPHA.recipient_reference,
                            "message_id": f"wamid-{idx}",
                            "kind": "text",
                            "text": "hi",
                        },
                    }
                    body, headers = frinzo.signed(event_payload)
                    sig = headers["X-Frinzo-Signature"]
                    assert frinzo_channel.receive(body, sig)["status"] == "received"
                    assert frinzo_channel.receive(body, sig)["status"] == "duplicate"
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        with ThreadPoolExecutor(max_workers=threads) as pool:
            futures = [pool.submit(worker, tid) for tid in range(threads)]
            for f in futures:
                f.result()

        assert not errors
        assert service.lock_wait_failures() == 0
        assert reservations.lock_wait_failures == 0
        assert pickup_ledger.lock_wait_failures == 0
        assert calls_usage.lock_wait_failures == 0
        assert database.lock_wait_failures == 0
        # Exact reservation conservation under concurrency:
        assert reservations.reserved_usd == CALL_RESERVATION * unique_sends
        assert pickup_ledger.reserved_usd == Decimal("0.05") * unique_sends
        assert calls_usage.view()["calls"] == unique_sends
        assert timings.failures == 0
        assert len(service.jobs.jobs()) == unique_sends
        with sqlite3.connect(settings.application_database) as con:
            assert con.execute("SELECT COUNT(*) FROM frinzo_sends").fetchone()[0] == unique_sends
            assert con.execute("SELECT COUNT(*) FROM frinzo_events").fetchone()[0] == unique_sends
            assert con.execute("SELECT COUNT(*) FROM channel_sent").fetchone()[0] == unique_sends
            assert con.execute("SELECT COUNT(*) FROM turn_failures").fetchone()[0] == unique_sends

        for path in (
            settings.application_database,
            settings.simulator_database,
            usage_dir / "reservations.sqlite3",
            usage_dir / "calls.sqlite3",
            usage_dir / "turns.sqlite3",
            usage_dir / "pickup-usage.sqlite3",
        ):
            _check_integrity(path)
    finally:
        service.stop()


def test_bounded_worker_pools_backpressure_and_health_operations_metrics(tmp_path):
    settings, company = _make_four_merchant_settings(
        tmp_path,
        max_turn_workers=2,
        max_coordination_workers=2,
        coordination_merchants=("fixture-merchant", "fixture-merchant-beta"),
    )
    active_lock = threading.Lock()
    turns_in_flight = {"now": 0, "peak": 0}
    two_turns_entered = threading.Event()
    release_turns = threading.Event()

    def bounded_turn_hook(_context):
        with active_lock:
            turns_in_flight["now"] += 1
            turns_in_flight["peak"] = max(turns_in_flight["peak"], turns_in_flight["now"])
            if turns_in_flight["now"] == 2:
                two_turns_entered.set()
        assert release_turns.wait(5)
        with active_lock:
            turns_in_flight["now"] -= 1

    coord_lock = threading.Lock()
    coord_in_flight = {"now": 0, "peak": 0}
    two_coord_entered = threading.Event()
    release_coord = threading.Event()

    def bounded_coord_hook(_payload):
        with coord_lock:
            coord_in_flight["now"] += 1
            coord_in_flight["peak"] = max(coord_in_flight["peak"], coord_in_flight["now"])
            if coord_in_flight["now"] == 2:
                two_coord_entered.set()
        assert release_coord.wait(5)
        with coord_lock:
            coord_in_flight["now"] -= 1

    # Seed 4 open coordination cases across merchants so all 4 become due at once.
    for merchant in ("fixture-merchant", "fixture-merchant-beta"):
        for _ in range(2):
            num = company.state.add_portal_order(merchant)
            company.coordination.add_step(
                num, "Delayed", holder=DRIVER, branch_id="current", reason="No Answer لم يرد"
            )
            company.coordination.set_delivery_branch(num, "delivery")
            company.coordination.set_order_details(
                num,
                {
                    "customer_name": "Invented Customer",
                    "customer_phone": "03 000111",
                    "address": "Street 1",
                    "order_price": "20",
                },
            )

    models = _ThreadSafeModels(on_decide=bounded_coord_hook)
    models.queue("decide", *(step("ask", ask=[ask("parcel_holder", "Q?")]) for _ in range(4)))
    models.m["decide"].default = step("wait")

    clock, _ = _make_clock()
    database = SQLiteDatabase(settings.application_database, dataset="synthetic", wal=True)
    channel = LocalChannel(database)
    service = Service(
        settings,
        endpoint=_ConcurrentOrderModel(on_proposal=bounded_turn_hook),
        company=company,
        messaging=channel,
        clock=clock,
        coordinator=lambda store, messaging, firm, policy, clk: models.factory(
            store, messaging, firm, staffed(policy), clk
        ),
    )
    app = create_app(service, secret="invented-test-secret-0001", channel=channel, manage=False)
    client = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 50000))

    try:
        people = (MERCHANT_ALPHA, MERCHANT_BETA, MERCHANT_GAMMA, MERCHANT_DELTA)
        for idx, person in enumerate(people):
            assert (
                service.receive(
                    Incoming(
                        person=person,
                        text="",
                        dedupe_key=f"p-menu-{idx}",
                        menu=TopicKind.ORDER,
                    )
                ).route
                == "started"
            )
            assert (
                service.receive(
                    Incoming(person=person, text=DETAILS[0][2], dedupe_key=f"p-txt-{idx}")
                ).route
                == "held"
            )

        burst_err = []
        burst_thread = threading.Thread(
            target=lambda: _run_capture(lambda: service.runtime.run_bursts(force=True), burst_err)
        )
        burst_thread.start()
        assert two_turns_entered.wait(5)

        # Wait briefly so pending/active metrics stabilize while 2 workers hold the semaphore.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and service.health()["active_turn_workers"] < 2:
            time.sleep(0.01)

        mid_health = client.get("/health").json()
        assert mid_health["max_turn_workers"] == 2
        assert mid_health["active_turn_workers"] == 2
        assert mid_health["pending_burst_people"] >= 2
        assert mid_health["lock_wait_failures"] == 0

        ops_state = client.get("/operations/state").json()
        assert ops_state["timers"]["active_turn_workers"] == 2
        assert ops_state["timers"]["max_turn_workers"] == 2
        rendered = render(ops_state, token="tok")
        assert "Workers and timers" in rendered
        assert "Turn worker pool" in rendered
        assert "Coordination worker pool" in rendered

        release_turns.set()
        burst_thread.join(timeout=15)
        assert not burst_thread.is_alive()
        assert not burst_err
        assert turns_in_flight["peak"] == 2

        # Now run 4 coordination wakes behind max_coordination_workers=2.
        coord_err = []
        coord_thread = threading.Thread(
            target=lambda: _run_capture(service.coordinate_once, coord_err)
        )
        coord_thread.start()
        assert two_coord_entered.wait(5)

        mid_coord_health = service.health()
        assert mid_coord_health["max_coordination_workers"] == 2
        assert mid_coord_health["active_coordination_workers"] == 2
        assert mid_coord_health["pending_coordination_wakes"] >= 2

        release_coord.set()
        coord_thread.join(timeout=20)
        assert not coord_thread.is_alive()
        assert not coord_err
        assert coord_in_flight["peak"] == 2

        drained = service.health()
        assert drained["active_turn_workers"] == 0
        assert drained["pending_burst_people"] == 0
        assert drained["active_coordination_workers"] == 0
        assert drained["lock_wait_failures"] == 0
    finally:
        release_turns.set()
        release_coord.set()
        service.stop()
