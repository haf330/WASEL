import asyncio
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.messaging import MessageSendResult
from wasel_core.domain.pickup import PickupReadRequest
from wasel_core.domain.records import utc_now
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.pickups import SQLitePickupRequests
from wasel_core.pickup.coordinator import PickupCoordinator
from wasel_runtime.__main__ import main
from wasel_runtime.settings import FilePolicy, RuntimeSettings
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.state import SCHEMA_VERSION as SIMULATOR_SCHEMA
from wasel_runtime.simulator.state import SimulatorState


def context(company, sender="fixture-merchant-sender", merchant=None):
    result = asyncio.run(
        company.resolve_account_context(
            AccountContextRequest(
                actor_reference=sender, source_channel="whatsapp", merchant_id=merchant
            )
        )
    )
    assert result.status == "ready"
    return result.context


def coordinator(company, database, settings, messaging=None, policy=None):
    messaging = messaging or RecordingMessagingAdapter()
    store = SQLitePickupRequests(database)
    return (
        PickupCoordinator(company, store, messaging, policy or FilePolicy(settings).get_policy()),
        messaging,
        store,
    )


def seeded(company, creation_request):
    """One WASEL-created order, one portal order, one collected, one other merchant."""
    wasel = asyncio.run(company.create_order(creation_request)).company_order_number
    portal = company.state.add_portal_order("fixture-merchant")
    collected = company.state.add_portal_order("fixture-merchant")
    company.state.set_pickup_status(collected, "collected")
    company.state.add_portal_order("fixture-merchant-beta")
    return wasel, portal


def test_simulator_lists_only_this_merchants_awaiting_orders(company, creation_request):
    wasel, portal = seeded(company, creation_request)
    read = PickupReadRequest(account_context=context(company))
    orders = asyncio.run(company.list_orders_awaiting_pickup(read))
    assert orders.matches_request(read) and orders.status == "found"
    assert [o.company_order_number for o in orders.orders] == [wasel, portal]
    assert {o.original_status for o in orders.orders} == {"awaiting_pickup"}
    profile = asyncio.run(company.read_pickup_profile(read))
    assert profile.profile.pickup_branch_id == "fixture-branch"


def test_sent_request_notifies_branch_recipient_once(
    company, creation_request, database, simulator_settings
):
    wasel, portal = seeded(company, creation_request)
    pickup, messaging, store = coordinator(company, database, simulator_settings)
    reference = uuid4()
    request = asyncio.run(pickup.request_pickup(context(company), reference, confirmation="yes"))
    assert request.state == "sent" and request.send_result.status == "accepted"
    assert [o.company_order_number for o in request.orders] == [wasel, portal]
    [message] = messaging.messages
    assert message.recipient.recipient_reference == "synthetic:fixture-branch-manager"
    for text in ("SIMULATED", str(reference), "fixture-branch", "Invented pickup street 1"):
        assert text in message.text
    assert wasel in message.text and portal in message.text
    again = asyncio.run(pickup.request_pickup(context(company), reference, confirmation="yes"))
    assert again == request and len(messaging.messages) == 1
    restarted = SQLitePickupRequests(SQLiteDatabase(database.path, dataset="synthetic"))
    assert restarted.load("fixture-merchant", reference) == request


def test_data_entry_staff_can_request(company, creation_request, database, simulator_settings):
    seeded(company, creation_request)
    pickup, messaging, _ = coordinator(company, database, simulator_settings)
    staff = context(company, "fixture-staff-sender")
    request = asyncio.run(pickup.request_pickup(staff, uuid4(), confirmation="yes"))
    assert request.state == "sent" and request.requested_by == "fixture-staff-actor"


@pytest.mark.parametrize("scenario", ["unavailable", "invalid_data", "denied"])
def test_failed_company_reads_hold_without_message(
    company, creation_request, database, simulator_settings, scenario
):
    seeded(company, creation_request)
    ready = context(company)
    if scenario == "denied":
        company.accounts.set_permissions("fixture-merchant-actor", (), True)
        selected = company
    else:
        selected = company.for_scenario(scenario)
    pickup, messaging, _ = coordinator(selected, database, simulator_settings)
    request = asyncio.run(pickup.request_pickup(ready, uuid4(), confirmation="yes"))
    assert request.state == "held" and request.hold_reason == "profile_unavailable"
    assert request.detail.split(":")[0] in (
        "temporarily_unavailable",
        "invalid_company_data",
        "access_denied",
    )
    assert messaging.messages == []


class OrdersFail:
    def __init__(self, company):
        self.company = company

    async def read_pickup_profile(self, request):
        return await self.company.read_pickup_profile(request)

    async def list_orders_awaiting_pickup(self, request):
        return await self.company.for_scenario("unavailable").list_orders_awaiting_pickup(request)


def test_order_read_failure_keeps_profile_and_holds(company, database, simulator_settings):
    pickup, messaging, _ = coordinator(OrdersFail(company), database, simulator_settings)
    request = asyncio.run(pickup.request_pickup(context(company), uuid4(), confirmation="yes"))
    assert request.hold_reason == "orders_unavailable" and request.profile is not None
    assert messaging.messages == []


def test_no_awaiting_orders_holds_even_with_wasel_history(
    company, creation_request, database, simulator_settings
):
    created = asyncio.run(company.create_order(creation_request)).company_order_number
    company.state.set_pickup_status(created, "collected")
    pickup, messaging, store = coordinator(company, database, simulator_settings)
    reference = uuid4()
    request = asyncio.run(pickup.request_pickup(context(company), reference, confirmation="yes"))
    assert request.hold_reason == "no_awaiting_orders" and messaging.messages == []
    assert store.load("fixture-merchant", reference) == request


def test_unmapped_branch_uses_fallback_or_holds(company, database, simulator_settings):
    company.accounts.set_permissions(
        "fixture-merchant-actor", ("fixture-merchant", "fixture-merchant-beta"), True
    )
    company.state.add_portal_order("fixture-merchant-beta")
    beta = context(company, merchant="fixture-merchant-beta")
    pickup, messaging, _ = coordinator(company, database, simulator_settings)
    sent = asyncio.run(pickup.request_pickup(beta, uuid4(), confirmation="yes"))
    assert sent.recipient.recipient_reference == "synthetic:customer-service"
    policy = FilePolicy(simulator_settings).get_policy()
    policy = policy.model_copy(update={"pickup_fallback_recipient": None})
    pickup, messaging, _ = coordinator(company, database, simulator_settings, policy=policy)
    held = asyncio.run(pickup.request_pickup(beta, uuid4(), confirmation="yes"))
    assert held.hold_reason == "no_recipient" and len(held.orders) == 1
    assert messaging.messages == []


class Messenger:
    def __init__(self, behaviour):
        self.behaviour, self.calls = behaviour, 0

    async def send_text(self, message):
        self.calls += 1
        if self.behaviour == "raise":
            raise ConnectionError("synthetic")
        reference = message.message_reference if self.behaviour != "mismatch" else uuid4()
        return MessageSendResult(
            message_reference=reference,
            input_fingerprint=message.fingerprint(),
            status=self.behaviour if self.behaviour in ("failed", "unknown") else "accepted",
            recorded_at=utc_now(),
            provider_reference=None if self.behaviour in ("failed", "unknown") else "p",
            reason="synthetic" if self.behaviour in ("failed", "unknown") else None,
        )


@pytest.mark.parametrize(
    ("behaviour", "state"),
    [("failed", "failed"), ("unknown", "unknown"), ("raise", "unknown"), ("mismatch", "unknown")],
)
def test_unsuccessful_send_is_recorded_and_never_resent(
    company, creation_request, database, simulator_settings, behaviour, state
):
    seeded(company, creation_request)
    messenger = Messenger(behaviour)
    pickup, _, _ = coordinator(company, database, simulator_settings, messaging=messenger)
    reference = uuid4()
    request = asyncio.run(pickup.request_pickup(context(company), reference, confirmation="yes"))
    assert request.state == state and messenger.calls == 1
    asyncio.run(pickup.request_pickup(context(company), reference, confirmation="yes"))
    assert messenger.calls == 1


def test_claim_left_by_crash_is_not_resent(company, creation_request, database, simulator_settings):
    seeded(company, creation_request)
    messenger = Messenger("raise")
    pickup, _, store = coordinator(company, database, simulator_settings, messaging=messenger)

    class Crash(BaseException):
        pass

    def crash(_request):
        raise Crash

    store.record_outcome = crash  # Process dies after claim and send attempt.
    reference = uuid4()
    with pytest.raises(Crash):
        asyncio.run(pickup.request_pickup(context(company), reference, confirmation="yes"))
    pickup, _, _ = coordinator(company, database, simulator_settings, messaging=messenger)
    request = asyncio.run(pickup.request_pickup(context(company), reference, confirmation="yes"))
    assert request.state == "claimed" and messenger.calls == 1


def test_outcome_recorded_only_once(company, creation_request, database, simulator_settings):
    seeded(company, creation_request)
    pickup, _, store = coordinator(company, database, simulator_settings)
    request = asyncio.run(pickup.request_pickup(context(company), uuid4(), confirmation="yes"))
    from wasel_core.memory.errors import MemoryConflict

    with pytest.raises(MemoryConflict):
        store.record_outcome(request)


def test_http_client_reads_and_transport_failure(company, creation_request, simulator_url):
    wasel, portal = seeded(company, creation_request)
    read = PickupReadRequest(account_context=context(company))
    client = SimulatorHTTPClient(simulator_url)
    orders = asyncio.run(client.list_orders_awaiting_pickup(read))
    assert [o.company_order_number for o in orders.orders] == [wasel, portal]
    profile = asyncio.run(client.read_pickup_profile(read))
    assert profile.matches_request(read) and profile.profile.pickup_branch_id == "fixture-branch"
    unavailable = SimulatorHTTPClient(simulator_url, scenario="unavailable")
    assert asyncio.run(unavailable.read_pickup_profile(read)).status == "temporarily_unavailable"
    closed = SimulatorHTTPClient("http://127.0.0.1:9", timeout_seconds=0.5)
    assert asyncio.run(closed.list_orders_awaiting_pickup(read)).status == (
        "temporarily_unavailable"
    )


def test_v5_application_database_upgrades_to_pickup_table(tmp_path):
    path = tmp_path / "v5.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=5)
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    database = SQLiteDatabase(path, dataset="synthetic")
    with database.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM pickup_requests").fetchone()[0] == 0


def test_v1_simulator_upgrades_existing_orders_to_awaiting(tmp_path):
    path = tmp_path / "company.sqlite3"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        con.execute("CREATE TABLE permissions (actor TEXT PRIMARY KEY,payload TEXT NOT NULL)")
        con.execute(
            "CREATE TABLE orders (sequence INTEGER PRIMARY KEY,number TEXT UNIQUE NOT NULL, "
            "reference TEXT NOT NULL,merchant TEXT NOT NULL,fingerprint TEXT NOT NULL, "
            "request TEXT NOT NULL,visible_at TEXT NOT NULL)"
        )
        con.execute(
            "CREATE TABLE final_outcomes (reference TEXT PRIMARY KEY, "
            "fingerprint TEXT NOT NULL,payload TEXT NOT NULL)"
        )
        con.executemany("INSERT INTO meta VALUES (?,?)", [("epoch", "e"), ("offset", "0")])
        con.execute(
            "INSERT INTO orders VALUES (1,'SIM-e-000001','r','fixture-merchant','f','{}',?)",
            (utc_now().isoformat(),),
        )
        con.execute("PRAGMA application_id=1465076045")
        con.execute("PRAGMA user_version=1")
    SimulatorState(path)
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SIMULATOR_SCHEMA
        assert con.execute("SELECT source,pickup_status FROM orders").fetchone() == (
            "wasel",
            "awaiting_pickup",
        )


def test_settings_reject_duplicate_pickup_branches(simulator_settings):
    entry = simulator_settings.pickup_recipients[0].model_dump()
    with pytest.raises(ValidationError, match="duplicate pickup branch"):
        RuntimeSettings.model_validate(
            simulator_settings.model_dump() | {"pickup_recipients": [entry, entry]}
        )


def test_simulator_pickup_admin_commands(tmp_path, capsys):
    source = Path("examples/simulator.toml").read_text()
    for name in ("accounts", "scenarios", "geography"):
        (tmp_path / f"{name}.json").write_text(Path(f"examples/{name}.json").read_text())
    source = source.replace("../data/wasel.sqlite3", "wasel.sqlite3").replace(
        "../data/simulator.sqlite3", "company.sqlite3"
    )
    config = tmp_path / "settings.toml"
    config.write_text(source)
    args = ["--settings", str(config)]
    assert main(args + ["sim-init"]) == 0
    capsys.readouterr()
    assert main(args + ["sim-portal-order", "--merchant", "fixture-merchant"]) == 0
    number = capsys.readouterr().out.split('"')[3]
    assert number.startswith("SIM-")
    assert main(args + ["sim-pickup-status", "--number", number, "--status", "collected"]) == 0
    assert main(args + ["sim-portal-order", "--merchant", "unknown-merchant"]) == 1
    assert main(args + ["sim-pickup-status", "--number", "SIM-x", "--status", "collected"]) == 1
