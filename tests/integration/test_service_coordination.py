"""SV4 coordination in the single service: the real case coordinator runs beside the order
chat, unchanged (owner decision F1). Scripted model answers, the local simulator and real
SQLite; no model or provider calls."""

import asyncio
import re
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from investigation_support import settings_in
from test_coordination_records import DRIVER, MERCHANT
from test_coordination_staff import CURRENT_MANAGER, DELIVERY_MANAGER, STAFF, seed
from test_investigation_agent import Models, ask, step
from test_service import Model

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.outbox import ANSWER_NOW
from wasel_core.conversation.topics import TopicKind
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.policy import BranchRecipient
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.service import NOTHING_OPEN, UNKNOWN_SENDER, Service
from wasel_runtime.settings import FilePolicy, ServiceSettings
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.fixtures import load_catalogs
from wasel_runtime.simulator.state import SimulatorState


def person(reference):
    return MessageRecipient(channel="whatsapp", recipient_reference=reference)


SHOP = person("fixture-merchant-sender")  # one number for order chat and coordination (J2)
HOLDER = person("synthetic:driver-7")
FIRST = "What happened?"
SECOND = "What number did the customer give?"


def staffed(policy):
    return policy.model_copy(
        update={
            "branch_staff": (BranchRecipient(branch_id="current", recipient=STAFF),),
            "branch_managers": (
                BranchRecipient(branch_id="current", recipient=CURRENT_MANAGER),
                BranchRecipient(branch_id="delivery", recipient=DELIVERY_MANAGER),
            ),
        }
    )


def company_in(folder):
    """A simulator on its own files; the example merchant writes from the same number
    coordination contacts (owner decision J2)."""
    folder.mkdir(parents=True, exist_ok=True)
    settings = settings_in(folder)
    SimulatorState.initialize(settings.simulator_database)
    SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
    catalogs = load_catalogs(settings)
    return settings, SimulatedCompany(settings, catalogs=catalogs)


def script(models):
    models.queue("decide", step("ask", ask=[ask("parcel_holder", FIRST)]))
    models.m["decide"].default = step("wait")


@pytest.fixture
def world(tmp_path):
    settings, company = company_in(tmp_path / "service")
    options = ServiceSettings(coordination_merchants=(MERCHANT,), coordination_seconds=0.05)
    settings = settings.model_copy(update={"service": options})
    w = SimpleNamespace(company=company, models=Models(), n=0, settings=settings)
    script(w.models)

    def build():
        w.service = Service(
            settings,
            endpoint=Model(),
            company=company,
            coordinator=lambda store, messaging, firm, policy, clock: w.models.factory(
                store, messaging, firm, staffed(policy), clock
            ),
        )
        return w.service

    def send(who, text="", **fields):
        w.n += 1
        routed = w.service.receive(
            Incoming(person=who, text=text, dedupe_key=f"in-{w.n}", **fields)
        )
        if routed.route == "held":
            w.service.runtime.run_bursts(force=True)
        return routed.route

    w.build, w.send = build, send
    w.sent = lambda who: [m.text for m in w.service.messaging.messages if m.recipient == who]
    build()
    return w


def plain(texts, number):
    return [re.sub(re.escape(number), "ORDER", text) for text in texts]


def test_connected_coordination_says_what_standalone_coordination_says(world, tmp_path):
    """F1: the same scripted case, once through the coordinator alone and once through the
    service's front door, driver and outbox. Every message to every person is the same."""
    # Standalone, as the existing coordination tests run it.
    settings, company = company_in(tmp_path / "alone")
    number = seed(company, DRIVER, "delay")
    models, messaging = Models(), RecordingMessagingAdapter()
    script(models)
    store = SQLiteCoordinationStore(
        SQLiteDatabase(settings.application_database, dataset="synthetic")
    )
    policy = staffed(FilePolicy(settings).get_policy())
    alone = models.factory(store, messaging, company, policy, company.state.now)
    asyncio.run(alone.poll_delays(MERCHANT))
    models.queue("decide", step("ask", ask=[ask("merchant", SECOND)]))
    asyncio.run(alone.receive(HOLDER, "The number reached a stranger.", dedupe_key="h1"))
    asyncio.run(alone.receive(SHOP, "03 999888", dedupe_key="m1"))
    expected = {
        who.recipient_reference: plain(
            [m.text for m in messaging.messages if m.recipient == who], number
        )
        for who in (HOLDER, SHOP)
    }
    assert any(FIRST in text for text in expected[HOLDER.recipient_reference])
    assert any(SECOND in text for text in expected[SHOP.recipient_reference])

    # Connected.
    number = seed(world.company, DRIVER, "delay")
    world.service.coordinate_once()
    world.models.queue("decide", step("ask", ask=[ask("merchant", SECOND)]))
    assert world.send(HOLDER, "The number reached a stranger.") == "held"
    assert world.send(SHOP, "03 999888") == "held"
    got = {who.recipient_reference: plain(world.sent(who), number) for who in (HOLDER, SHOP)}
    assert got == expected
    seen = lambda m: [s["wake"]["reason"] for s in m.m["decide"].seen]  # noqa: E731
    assert seen(world.models) == seen(models)  # the agent woke for the same reasons


def test_a_merchant_busy_in_an_order_gets_the_question_when_free_and_the_reply_reaches_the_case(
    world,
):
    seed(world.company, DRIVER, "delay")
    world.service.coordinate_once()
    assert world.send(SHOP, menu=TopicKind.ORDER) == "started"
    world.models.queue("decide", step("ask", ask=[ask("merchant", SECOND)]))
    world.send(HOLDER, "The number reached a stranger.")
    to_shop = world.sent(SHOP)
    assert not any(SECOND in text for text in to_shop), "held behind one notice"
    assert sum("need" in text for text in to_shop) == 1
    assert world.send(SHOP, choice=ANSWER_NOW) == "answer_now"
    assert any(SECOND in text for text in world.sent(SHOP))
    assert world.service.memory.active(SHOP) is None and world.service.memory.saved_drafts(SHOP)
    before = len(world.models.m["decide"].seen)
    assert world.send(SHOP, "03 999888") == "held"
    wake = world.models.m["decide"].seen[-1]
    # The scripted "wait" is refused while a reply is owed, so the agent decides again;
    # every one of those decisions belongs to this one reply.
    woke = [seen["wake"]["reason"] for seen in world.models.m["decide"].seen[before:]]
    assert woke and set(woke) == {"reply_from_merchant"}
    assert any(m.get("text") == "03 999888" for m in wake["messages"])


def test_people_who_are_not_merchants_are_admitted_only_for_their_cases(world):
    seed(world.company, DRIVER, "delay")
    world.service.coordinate_once()
    assert world.send(HOLDER, "It rang, nobody answered.") == "held"
    assert world.sent(HOLDER)[-1] != UNKNOWN_SENDER
    stranger = person("synthetic:stranger")
    world.send(stranger, "hello")
    assert world.sent(stranger) == [UNKNOWN_SENDER]
    world.service.entry.has_open_cases = lambda who: False  # the driver's case is over
    said = len(world.sent(HOLDER))
    world.send(HOLDER, "anything else?")
    assert world.sent(HOLDER)[said:] == [NOTHING_OPEN]  # F2


def test_new_reply_replaces_the_pending_marker_and_retains_its_role(world):
    number = seed(world.company, DRIVER, "delay")
    world.service.coordinate_once()
    coordinator = world.service.coordinator

    def attribute(key, text):
        result, wakes = asyncio.run(coordinator.receive_attributed(HOLDER, text, dedupe_key=key))
        assert result.status == "attached"
        ((case, reason, marker),) = wakes
        assert case.company_order_number == number
        assert marker.note == reason == "reply_from_parcel_holder"
        return marker

    first = attribute("first-reply", "I called the customer.")
    second = attribute("second-reply", "The customer did not answer.")
    assert first.deadline_id != second.deadline_id
    assert not coordinator.store.deadline_is_pending(MERCHANT, first.deadline_id)
    assert coordinator.store.due_deadlines(world.service.clock()) == (second,)


def test_staff_takeover_makes_coordination_wait_without_its_notice(world):
    seed(world.company, DRIVER, "delay")
    world.service.coordinate_once()
    world.service.runtime.staff_wrote(SHOP, "Hello from the office", "staff-1")
    world.models.queue("decide", step("ask", ask=[ask("merchant", SECOND)]))
    world.send(HOLDER, "The number reached a stranger.")
    assert world.sent(SHOP) == []
    world.service.runtime.hand_back(SHOP)
    assert [SECOND in text for text in world.sent(SHOP)] == [True]


def test_started_service_opens_cases_by_itself_and_stops_cleanly(world):
    seed(world.company, DRIVER, "delay")
    world.service.start()
    try:
        deadline = time.monotonic() + 10
        while not world.sent(HOLDER) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert any(FIRST in text for text in world.sent(HOLDER))
        health = world.service.health()
        assert health["coordination_running"] and not health["coordination_error"]
    finally:
        world.service.stop()
    assert not world.service.health()["coordination_running"]


def test_a_restarted_service_continues_the_same_case(world):
    seed(world.company, DRIVER, "delay")
    world.service.coordinate_once()
    asked = world.sent(HOLDER)
    world.build()  # a new service object on the same database
    world.service.coordinate_once()
    assert world.sent(HOLDER) == []  # the same event opens nothing new
    world.models.queue("decide", step("ask", ask=[ask("merchant", SECOND)]))
    world.send(HOLDER, "The number reached a stranger.")
    assert any(SECOND in text for text in world.sent(SHOP)) and len(asked) == 1


def test_without_a_coordinator_nothing_changes(tmp_path):
    settings, company = company_in(tmp_path / "plain")
    service = Service(settings, endpoint=Model(), company=company)
    service.coordinate_once()
    assert service.coordinator is None and not service.health()["coordination_running"]


def test_the_recorded_history_never_wakes_the_agent(world):
    """Owner, 2026-12-04: the graders' recorded plays are a frozen snapshot. Their unfinished
    cases keep their recorded next check, yet a sweep long past it wakes nothing, schedules no
    new check and sends nothing."""
    from wasel_runtime import history
    from wasel_runtime.viewer_scope import HISTORY

    service = world.service
    now = service.clock()
    history.load(service, now)

    def pending():
        with service.database.transaction() as con:
            return con.execute(
                "SELECT deadline_id, state FROM coordination_deadlines d JOIN coordination_cases "
                "c USING(case_id) WHERE c.merchant_id=? ORDER BY deadline_id",
                (HISTORY,),
            ).fetchall()

    before = [tuple(row) for row in pending()]
    assert sum(state == "pending" for _, state in before) == 6
    coordinator = service.coordinator
    later = now + timedelta(days=3)
    coordinator.clock = coordinator.latest_clock = lambda: later
    service.coordinate_once()
    assert [tuple(row) for row in pending()] == before
    assert not [m for m in service.messaging.messages if "history" in str(m.recipient)]
