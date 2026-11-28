import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.messages import CaseMessenger
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.coordination import (
    CancellationRejectionsRequest,
    CaseClaim,
    CaseDeadline,
    CoordinationCase,
    OutboundState,
)
from wasel_core.domain.exceptions import AttributedStatement
from wasel_core.domain.logistics import CompanyOrderReadRequest, ParcelHolder
from wasel_core.domain.messaging import MessageChoice, MessageRecipient, MessageSendResult
from wasel_core.domain.policy import BranchCoordinationLimits
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory, MemoryConflict, MemoryNotFound
from wasel_runtime.__main__ import main
from wasel_runtime.settings import FilePolicy, RuntimeSettings, load_settings
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.state import SimulatorState

NOW = datetime(2026, 11, 2, 12, tzinfo=UTC)
ORDER = "SIM-T-000001"
OTHER_ORDER = "SIM-T-000002"
MERCHANT = "fixture-merchant"
BETA = "fixture-merchant-beta"
DRIVER = ParcelHolder(kind="person", reference="driver-7", display_name="Invented Driver")
TRANSFER = ParcelHolder(kind="virtual", reference="transfer-line-3", display_name="Transfer line")


def person(reference):
    return MessageRecipient(channel="whatsapp", recipient_reference=reference)


def new_case(store, *, merchant=MERCHANT, order=ORDER, reference=None):
    case, created = store.open_case(
        CoordinationCase(
            merchant_id=merchant,
            company_order_number=order,
            trigger="rejected_cancellation",
            trigger_reference=reference or f"sim-crm:{uuid4()}",
            opened_at=NOW,
        )
    )
    assert created
    return case


def joined(store, case, reference="synthetic:merchant", role="merchant"):
    thread = store.thread_for(person(reference), at=NOW)
    store.add_participant(case.merchant_id, case.case_id, thread.thread_id, role, at=NOW)
    return thread


def reopened(database):
    return SQLiteCoordinationStore(SQLiteDatabase(database.path, dataset="synthetic"))


def context(company, sender="fixture-merchant-sender"):
    result = asyncio.run(
        company.resolve_account_context(
            AccountContextRequest(actor_reference=sender, source_channel="whatsapp")
        )
    )
    assert result.status == "ready"
    return result.context


@pytest.fixture
def store(database):
    return SQLiteCoordinationStore(database)


class CountingMessaging(RecordingMessagingAdapter):
    """Counts real send calls, which the store cannot do for itself."""

    def __init__(self, status="accepted"):
        super().__init__()
        self.status = status

    async def send_text(self, request):
        result = await super().send_text(request)
        if self.status == "accepted":
            return result
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=self.status,
            recorded_at=NOW,
            reason="Invented failure",
        )


def scenario_c_order(company):
    """Invented timeline in the shape of pattern C: delay, then a cancel request."""
    number = company.state.add_portal_order(MERCHANT)
    steps = company.coordination
    steps.add_step(
        number, "In Warehouse", holder=TRANSFER, assigner="Invented Clerk", branch_id="A"
    )
    steps.add_step(
        number,
        "Delayed",
        holder=DRIVER,
        assigner="Invented Driver",
        reason="سيتم توصيله في المرة الثانية",
        branch_id="A",
    )
    steps.add_step(
        number,
        "Request Cancel",
        holder=DRIVER,
        detail="by Customer Service",
        assigner="Invented CS",
        reason="Wrong Number رقم غلط",
        branch_id="A",
    )
    steps.set_delivery_branch(number, "A")
    return number


# Simulated company


def test_order_history_keeps_steps_holders_and_counts(company):
    number = scenario_c_order(company)
    request = CompanyOrderReadRequest(company_order_number=number, account_context=context(company))
    result = asyncio.run(company.read_order_history(request))
    assert result.status == "found" and result.matches_request(request)
    history = result.history
    assert [s.status for s in history.steps] == ["In Warehouse", "Delayed", "Request Cancel"]
    assert history.steps[0].holder.kind == "virtual"
    assert history.current_step.detail == "by Customer Service"
    assert history.current_step.reason == "Wrong Number رقم غلط"
    assert history.current_step.assigner == "Invented CS"
    assert history.delivery_branch_id == "A"
    assert (history.delay_count, history.request_cancel_count) == (1, 1)


def test_rejection_event_adds_no_step_and_reads_once_by_cursor(company):
    number = scenario_c_order(company)
    event = company.coordination.reject_cancellation(
        number, "لا تلغي، الزبون موجود", "synthetic:merchant"
    )
    assert event.merchant_reply == "لا تلغي، الزبون موجود"
    assert event.merchant_contact.recipient_reference == "synthetic:merchant"
    ctx = context(company)
    read = CompanyOrderReadRequest(company_order_number=number, account_context=ctx)
    # Our assumption: only staff move the order back.
    assert asyncio.run(company.read_order_history(read)).history.current_step.status == (
        "Request Cancel"
    )
    feed = asyncio.run(
        company.list_cancellation_rejections(CancellationRejectionsRequest(account_context=ctx))
    )
    assert [e.event_reference for e in feed.events] == [event.event_reference]
    after = asyncio.run(
        company.list_cancellation_rejections(
            CancellationRejectionsRequest(account_context=ctx, after_sequence=event.sequence)
        )
    )
    assert after.status == "found" and after.events == ()


def test_rejection_needs_a_current_cancel_request_and_happens_once(company):
    number = company.state.add_portal_order(MERCHANT)
    with pytest.raises(ValueError, match="no current cancel request"):
        company.coordination.reject_cancellation(number, "no", "synthetic:merchant")
    company.coordination.add_step(number, "Picked Up", holder=DRIVER)
    with pytest.raises(ValueError, match="no current cancel request"):
        company.coordination.reject_cancellation(number, "no", "synthetic:merchant")
    company.coordination.add_step(number, "Request Cancel", holder=DRIVER)
    company.coordination.reject_cancellation(number, "no", "synthetic:merchant")
    with pytest.raises(ValueError, match="already rejected"):
        company.coordination.reject_cancellation(number, "no", "synthetic:merchant")
    # A later cancel request can be rejected on its own.
    company.coordination.add_step(number, "Picked Up", holder=DRIVER)
    company.coordination.add_step(number, "Request Cancel", holder=DRIVER)
    company.coordination.reject_cancellation(number, "again no", "synthetic:merchant")


def test_other_merchants_order_reads_like_a_missing_one(company):
    theirs = company.state.add_portal_order(BETA)
    company.coordination.add_step(theirs, "Picked Up", holder=DRIVER)
    company.coordination.add_step(theirs, "Request Cancel", holder=DRIVER)
    company.coordination.reject_cancellation(theirs, "secret reply", "synthetic:beta")
    ctx = context(company)
    read = asyncio.run(
        company.read_order_history(
            CompanyOrderReadRequest(company_order_number=theirs, account_context=ctx)
        )
    )
    missing = asyncio.run(
        company.read_order_history(
            CompanyOrderReadRequest(company_order_number="SIM-absent", account_context=ctx)
        )
    )
    assert read.status == missing.status == "no_information"
    assert read.reason == missing.reason and read.history is None
    feed = asyncio.run(
        company.list_cancellation_rejections(CancellationRejectionsRequest(account_context=ctx))
    )
    assert feed.status == "found" and feed.events == ()


def test_order_without_steps_is_no_information_not_a_failure(company):
    number = company.state.add_portal_order(MERCHANT)
    result = asyncio.run(
        company.read_order_history(
            CompanyOrderReadRequest(company_order_number=number, account_context=context(company))
        )
    )
    assert result.status == "no_information"


def test_revoked_access_is_denied_on_both_reads(company):
    number = scenario_c_order(company)
    ctx = context(company)
    company.accounts.set_permissions("fixture-merchant-actor", (), True)
    history = asyncio.run(
        company.read_order_history(
            CompanyOrderReadRequest(company_order_number=number, account_context=ctx)
        )
    )
    assert history.status == "access_denied" and history.history is None
    feed = asyncio.run(
        company.list_cancellation_rejections(CancellationRejectionsRequest(account_context=ctx))
    )
    assert feed.status == "access_denied" and feed.events == ()


def test_simulator_rejects_bad_steps(company):
    number = company.state.add_portal_order(MERCHANT)
    with pytest.raises(ValueError, match="unknown synthetic step status"):
        company.coordination.add_step(number, "Teleported", holder=DRIVER)
    with pytest.raises(ValueError, match="unknown synthetic order"):
        company.coordination.add_step("SIM-absent", "Picked Up", holder=DRIVER)
    company.coordination.add_step(number, "Picked Up", holder=DRIVER, at=NOW)
    with pytest.raises(ValueError, match="cannot precede"):
        company.coordination.add_step(
            number, "Delayed", holder=DRIVER, at=NOW - timedelta(seconds=1)
        )


def test_malformed_stored_steps_read_as_invalid_company_data(company):
    number = scenario_c_order(company)
    with sqlite3.connect(company.state.path) as con:
        con.execute("UPDATE order_steps SET payload='{\"status\":1}' WHERE number=?", (number,))
    result = asyncio.run(
        company.read_order_history(
            CompanyOrderReadRequest(company_order_number=number, account_context=context(company))
        )
    )
    assert result.status == "invalid_company_data" and result.history is None


def test_http_client_reads_and_failures(company, simulator_url):
    number = scenario_c_order(company)
    company.coordination.reject_cancellation(number, "keep it", "synthetic:merchant")
    ctx = context(company)
    read = CompanyOrderReadRequest(company_order_number=number, account_context=ctx)
    feed = CancellationRejectionsRequest(account_context=ctx)
    client = SimulatorHTTPClient(simulator_url)
    history = asyncio.run(client.read_order_history(read))
    assert history.status == "found" and history.history.steps[0].holder.kind == "virtual"
    assert asyncio.run(client.list_cancellation_rejections(feed)).events[0].merchant_reply == (
        "keep it"
    )
    for scenario, status in (
        ("unavailable", "temporarily_unavailable"),
        ("invalid_data", "invalid_company_data"),
    ):
        selected = SimulatorHTTPClient(simulator_url, scenario=scenario)
        assert asyncio.run(selected.read_order_history(read)).status == status
        assert asyncio.run(selected.list_cancellation_rejections(feed)).status == status
    closed = SimulatorHTTPClient("http://127.0.0.1:9", timeout_seconds=0.5)
    assert asyncio.run(closed.read_order_history(read)).status == "temporarily_unavailable"


def test_client_refuses_history_of_another_merchant(company, monkeypatch):
    number = scenario_c_order(company)
    ctx = context(company)
    read = CompanyOrderReadRequest(company_order_number=number, account_context=ctx)
    genuine = asyncio.run(company.read_order_history(read))
    forged = genuine.model_copy(
        update={"history": genuine.history.model_copy(update={"merchant_id": BETA})}
    )
    client = SimulatorHTTPClient("http://127.0.0.1:9")

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _):
            return json.dumps({"simulated": True, "data": forged.model_dump(mode="json")}).encode()

    class Opener:
        def open(self, *_, **__):
            return Response()

    monkeypatch.setattr("wasel_runtime.simulator.client.build_opener", lambda *_: Opener())
    assert asyncio.run(client.read_order_history(read)).status == "invalid_company_data"


def test_v2_simulator_upgrades_and_keeps_orders(tmp_path):
    path = tmp_path / "company.sqlite3"
    SimulatorState.initialize(path)
    state = SimulatorState(path)
    number = state.add_portal_order(MERCHANT)
    with sqlite3.connect(path) as con:
        con.execute("DROP TABLE order_details")
        con.execute("DROP TABLE order_steps")
        con.execute("DROP TABLE cancellation_rejections")
        con.execute("DROP TABLE order_changes")
        con.execute("ALTER TABLE orders DROP COLUMN delivery_branch")
        con.execute("PRAGMA user_version=2")
    SimulatorState(path)
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 5
        assert con.execute("SELECT number,delivery_branch FROM orders").fetchone() == (number, None)


def test_reset_clears_steps_and_events(company):
    number = scenario_c_order(company)
    company.coordination.reject_cancellation(number, "no", "synthetic:merchant")
    company.state.reset()
    with company.state.transaction() as con:
        for table in ("order_steps", "cancellation_rejections"):
            assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_admin_commands_build_a_rejection(tmp_path, capsys):
    source = Path("examples/simulator.toml").read_text()
    for name in ("accounts", "scenarios", "geography"):
        (tmp_path / f"{name}.json").write_text(Path(f"examples/{name}.json").read_text())
    source = source.replace("../data/wasel.sqlite3", "wasel.sqlite3").replace(
        "../data/simulator.sqlite3", "company.sqlite3"
    )
    config = tmp_path / "settings.toml"
    config.write_text(source)
    args = ["--settings", str(config)]

    def run(*extra):
        code = main(args + list(extra))
        return code, capsys.readouterr().out

    assert run("sim-init")[0] == 0
    number = json.loads(run("sim-portal-order", "--merchant", MERCHANT)[1])["company_order_number"]
    code, out = run(
        "sim-order-step",
        "--number",
        number,
        "--status",
        "In Warehouse",
        "--holder-kind",
        "virtual",
        "--holder-reference",
        "warehouse-1",
        "--branch",
        "A",
    )
    assert code == 0 and json.loads(out)["step"]["holder"]["kind"] == "virtual"
    assert run("sim-delivery-branch", "--number", number, "--branch", "A")[0] == 0
    assert run("sim-cancel-reject", "--number", number, "--reply", "x", "--contact", "c")[0] == 1
    assert (
        run(
            "sim-order-step",
            "--number",
            number,
            "--status",
            "Request Cancel",
            "--holder-kind",
            "person",
            "--holder-reference",
            "driver-1",
        )[0]
        == 0
    )
    code, out = run("sim-cancel-reject", "--number", number, "--reply", "keep", "--contact", "c")
    assert code == 0 and json.loads(out)["rejection"]["merchant_reply"] == "keep"
    assert run("sim-order-step", "--number", number, "--status", "Teleported")[0] == 1


# Settings


def test_branch_limits_default_to_72_hours_and_can_differ(simulator_settings):
    policy = FilePolicy(simulator_settings).get_policy()
    assert policy.coordination_limits_for("fixture-branch").late_limit_hours == 72
    unlisted = policy.coordination_limits_for("unlisted")
    assert (unlisted.late_limit_hours, unlisted.no_action_limit_hours) == (72, 72)
    changed = RuntimeSettings.model_validate(
        simulator_settings.model_dump()
        | {"coordination_limits": [{"branch_id": "A", "late_limit_hours": 24}]}
    )
    limits = FilePolicy(changed).get_policy().coordination_limits_for("A")
    assert (limits.late_limit_hours, limits.no_action_limit_hours) == (24, 72)


@pytest.mark.parametrize(
    "limits",
    [
        [{"branch_id": "A"}, {"branch_id": "A"}],
        [{"branch_id": "A", "late_limit_hours": 0}],
        [{"branch_id": "A", "no_action_limit_hours": -1}],
        [{"branch_id": "A", "late_limit_hours": "72"}],
        [{"branch_id": "A", "unknown": 1}],
    ],
)
def test_settings_reject_bad_branch_limits(simulator_settings, limits):
    with pytest.raises(ValidationError):
        RuntimeSettings.model_validate(
            simulator_settings.model_dump() | {"coordination_limits": limits}
        )


def test_example_settings_load_limits():
    settings = load_settings(Path("examples/simulator.toml"))
    assert settings.coordination_limits == (BranchCoordinationLimits(branch_id="fixture-branch"),)


# Durable records: restart


def test_everything_survives_a_restart(store, database):
    case = new_case(store)
    thread = joined(store, case)
    messaging = CountingMessaging()
    sent = asyncio.run(
        CaseMessenger(store, messaging, clock=lambda: NOW).send(
            thread.thread_id, ((MERCHANT, case.case_id),), f"Order {ORDER}?", dedupe_key="ask-1"
        )
    )
    reply, _ = store.record_inbound(thread.thread_id, "keep it", dedupe_key="in-1", at=NOW)
    store.attach_inbound(MERCHANT, case.case_id, reply.message_id)
    claim = store.add_claim(
        MERCHANT,
        CaseClaim(
            case_id=case.case_id,
            role="merchant",
            source_message_id=reply.message_id,
            statement=AttributedStatement(
                actor_reference="synthetic:merchant",
                text="keep it",
                source_reference=f"message:{reply.message_id}",
                recorded_at=NOW,
            ),
        ),
    )
    deadline, _ = store.schedule_deadline(
        MERCHANT,
        CaseDeadline(
            case_id=case.case_id,
            kind="reminder",
            thread_id=thread.thread_id,
            due_at=NOW + timedelta(hours=2),
            created_at=NOW,
        ),
    )
    restarted = reopened(database)
    assert restarted.load_case(MERCHANT, case.case_id) == case
    assert restarted.thread_for(person("synthetic:merchant"), at=NOW) == thread
    assert restarted.participants(MERCHANT, case.case_id)[0].role == "merchant"
    assert restarted.case_messages(MERCHANT, case.case_id) == (sent, reply)
    assert restarted.thread_messages(thread.thread_id) == (sent, reply)
    assert restarted.case_claims(MERCHANT, case.case_id) == (claim,)
    assert restarted.case_deadlines(MERCHANT, case.case_id) == (deadline,)
    assert restarted.due_deadlines(NOW + timedelta(hours=2)) == (deadline,)


def test_same_trigger_opens_one_case_even_after_restart(store, database):
    case = new_case(store, reference="sim-crm:one")
    repeat, created = reopened(database).open_case(
        CoordinationCase(
            merchant_id=MERCHANT,
            company_order_number=ORDER,
            trigger="rejected_cancellation",
            trigger_reference="sim-crm:one",
            opened_at=NOW + timedelta(hours=1),
        )
    )
    assert not created and repeat == case


def test_each_person_has_one_thread_across_cases(store):
    first, second = new_case(store), new_case(store, order=OTHER_ORDER)
    assert joined(store, first) == joined(store, second)
    assert store.thread_for(person("synthetic:other"), at=NOW).thread_id != (
        store.thread_for(person("synthetic:merchant"), at=NOW).thread_id
    )


# Durable records: no duplicate sends


def test_repeated_dedupe_key_sends_once_even_after_restart(store, database):
    case = new_case(store)
    thread = joined(store, case)
    messaging = CountingMessaging()
    cases = ((MERCHANT, case.case_id),)
    text = f"Order {ORDER}: is the customer reachable?"
    first = asyncio.run(
        CaseMessenger(store, messaging).send(thread.thread_id, cases, text, dedupe_key="ask")
    )
    assert first.state == "sent" and len(messaging.messages) == 1
    again = asyncio.run(
        CaseMessenger(reopened(database), messaging).send(
            thread.thread_id, cases, text, dedupe_key="ask"
        )
    )
    assert again == first and len(messaging.messages) == 1
    with pytest.raises(MemoryConflict, match="different message"):
        asyncio.run(
            CaseMessenger(store, messaging).send(
                thread.thread_id, cases, f"Order {ORDER}: other", dedupe_key="ask"
            )
        )
    with pytest.raises(MemoryConflict, match="different message"):
        asyncio.run(
            CaseMessenger(store, messaging).send(
                thread.thread_id,
                cases,
                text,
                dedupe_key="ask",
                choices=(MessageChoice(choice_id="yes", title="Yes"),),
            )
        )
    assert len(messaging.messages) == 1


def test_concurrent_callers_send_once(store, database, monkeypatch):
    case = new_case(store)
    thread = joined(store, case)
    messaging = CountingMessaging()
    first = CaseMessenger(store, messaging)
    second = CaseMessenger(reopened(database), messaging)
    labelling, sent = Event(), Event()
    label = second._labelled

    def label_after_first_send(*args):
        # The second caller starts before the first claim but reads labels after it.
        labelling.set()
        assert sent.wait(timeout=10)
        return label(*args)

    monkeypatch.setattr(second, "_labelled", label_after_first_send)

    def send(messenger):
        return asyncio.run(
            messenger.send(
                thread.thread_id,
                ((MERCHANT, case.case_id),),
                f"Order {ORDER}?",
                dedupe_key="same",
            )
        )

    with ThreadPoolExecutor(1) as pool:
        retry = pool.submit(send, second)
        try:
            assert labelling.wait(timeout=10)
            original = send(first)
        finally:
            sent.set()
        repeated = retry.result(timeout=10)
    assert len(messaging.messages) == 1
    assert repeated == original


def test_interrupted_send_is_never_repeated(store, database):
    class Stopped(BaseException):
        pass

    class Crashing(CountingMessaging):
        async def send_text(self, request):
            raise Stopped

    case = new_case(store)
    thread = joined(store, case)
    cases = ((MERCHANT, case.case_id),)
    with pytest.raises(Stopped):
        asyncio.run(
            CaseMessenger(store, Crashing()).send(
                thread.thread_id, cases, f"Order {ORDER}?", dedupe_key="ask"
            )
        )
    restarted = reopened(database)
    [unresolved] = restarted.unresolved_outbound()
    assert unresolved.state == "claimed"
    messaging = CountingMessaging()
    again = asyncio.run(
        CaseMessenger(restarted, messaging).send(
            thread.thread_id, cases, f"Order {ORDER}?", dedupe_key="ask"
        )
    )
    assert again == unresolved and messaging.messages == []


def test_process_killed_mid_send_leaves_a_claim_and_no_resend(store, database):
    case = new_case(store)
    thread = joined(store, case)
    script = """
import asyncio, os, sys
from pathlib import Path
from uuid import UUID
from wasel_core.coordination.messages import CaseMessenger
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase

class Killed:
    async def send_text(self, request):
        os._exit(9)

store = SQLiteCoordinationStore(SQLiteDatabase(Path(sys.argv[1]), dataset="synthetic"))
asyncio.run(CaseMessenger(store, Killed()).send(
    UUID(sys.argv[2]), ((sys.argv[3], UUID(sys.argv[4])),), sys.argv[5], dedupe_key="ask"))
"""
    text = f"Order {ORDER}?"
    finished = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(database.path),
            str(thread.thread_id),
            MERCHANT,
            str(case.case_id),
            text,
        ],
        env=os.environ,
        timeout=60,
    )
    assert finished.returncode == 9
    restarted = reopened(database)
    assert len(restarted.unresolved_outbound()) == 1
    messaging = CountingMessaging()
    asyncio.run(
        CaseMessenger(restarted, messaging).send(
            thread.thread_id, ((MERCHANT, case.case_id),), text, dedupe_key="ask"
        )
    )
    assert messaging.messages == []


class Raising(CountingMessaging):
    async def send_text(self, request):
        raise OSError("invented outage")


class Mismatched(CountingMessaging):
    async def send_text(self, request):
        return MessageSendResult(
            message_reference=uuid4(),
            input_fingerprint=request.fingerprint(),
            status="accepted",
            recorded_at=NOW,
            provider_reference="x",
        )


@pytest.mark.parametrize(
    ("messaging", "state"),
    [
        (CountingMessaging("failed"), "failed"),
        (CountingMessaging("unknown"), "unknown"),
        (Raising(), "unknown"),
        (Mismatched(), "unknown"),
    ],
)
def test_failed_and_uncertain_sends_are_recorded_and_not_repeated(store, messaging, state):
    case = new_case(store)
    thread = joined(store, case)
    send = CaseMessenger(store, messaging).send
    args = (thread.thread_id, ((MERCHANT, case.case_id),), f"Order {ORDER}?")
    first = asyncio.run(send(*args, dedupe_key="ask"))
    assert first.state == state
    count = len(messaging.messages)
    assert asyncio.run(send(*args, dedupe_key="ask")) == first
    assert len(messaging.messages) == count and store.unresolved_outbound() == ()


def test_outcome_is_recorded_once_and_must_match_the_claim(store):
    case = new_case(store)
    thread = joined(store, case)
    claimed, _ = store.claim_outbound(
        thread.thread_id, ((MERCHANT, case.case_id),), f"Order {ORDER}?", dedupe_key="a", at=NOW
    )
    with pytest.raises(ValueError, match="sent, failed or unknown"):
        store.record_send_outcome(claimed)
    other = claimed.model_copy(
        update={
            "state": OutboundState.UNKNOWN,
            "detail": "x",
            "claimed_at": NOW + timedelta(seconds=1),
        }
    )
    with pytest.raises(MemoryConflict, match="does not match"):
        store.record_send_outcome(other)
    store.record_send_outcome(
        claimed.model_copy(update={"state": OutboundState.UNKNOWN, "detail": "x"})
    )
    with pytest.raises(MemoryConflict, match="already recorded"):
        store.record_send_outcome(
            claimed.model_copy(update={"state": OutboundState.UNKNOWN, "detail": "y"})
        )


def test_repeated_inbound_delivery_is_saved_once_in_order(store, database):
    case = new_case(store)
    thread = joined(store, case)
    first, created = store.record_inbound(thread.thread_id, "one", dedupe_key="p1", at=NOW)
    second, _ = store.record_inbound(thread.thread_id, "two", dedupe_key="p2", at=NOW)
    repeat, again = reopened(database).record_inbound(
        thread.thread_id, "one", dedupe_key="p1", at=NOW
    )
    assert created and not again and repeat == first
    assert store.thread_messages(thread.thread_id) == (first, second)


# Durable records: scoping


def test_other_merchant_cannot_reach_a_case(store):
    case = new_case(store)
    thread = joined(store, case)
    calls = [
        lambda: store.load_case(BETA, case.case_id),
        lambda: store.participants(BETA, case.case_id),
        lambda: store.case_messages(BETA, case.case_id),
        lambda: store.case_claims(BETA, case.case_id),
        lambda: store.case_deadlines(BETA, case.case_id),
        lambda: store.add_participant(
            BETA, case.case_id, thread.thread_id, "parcel_holder", at=NOW
        ),
        lambda: store.claim_outbound(
            thread.thread_id, ((BETA, case.case_id),), f"Order {ORDER}", dedupe_key="x", at=NOW
        ),
        lambda: store.close_case(BETA, case.case_id, closed_by="x", reason="y", at=NOW),
        lambda: store.cancel_deadlines(BETA, case.case_id, at=NOW),
    ]
    for call in calls:
        with pytest.raises(MemoryNotFound):
            call()
    assert store.load_case(MERCHANT, case.case_id).is_open


def test_message_needs_a_participant_and_a_named_order(store):
    case = new_case(store)
    outsider = store.thread_for(person("synthetic:outsider"), at=NOW)
    cases = ((MERCHANT, case.case_id),)
    with pytest.raises(MemoryConflict, match="not part of this case"):
        store.claim_outbound(outsider.thread_id, cases, f"Order {ORDER}", dedupe_key="a", at=NOW)
    member = joined(store, case)
    with pytest.raises(ValueError, match="name its order number"):
        store.claim_outbound(member.thread_id, cases, "Your order?", dedupe_key="a", at=NOW)
    with pytest.raises(ValueError, match="at least one case"):
        store.claim_outbound(member.thread_id, (), f"Order {ORDER}", dedupe_key="a", at=NOW)
    assert store.thread_messages(member.thread_id) == ()


def test_another_orders_longer_number_does_not_count_as_naming_this_one(store):
    case = new_case(store)
    thread = joined(store, case)
    cases = ((MERCHANT, case.case_id),)
    for text in (f"Order {ORDER}0?", f"Order X{ORDER}?", f"Order {ORDER}-2?"):
        with pytest.raises(ValueError, match="name its order number"):
            store.claim_outbound(thread.thread_id, cases, text, dedupe_key="a", at=NOW)
    for text in (f"Order {ORDER}?", f"طلب {ORDER}،", f"({ORDER})"):
        assert store.claim_outbound(thread.thread_id, cases, text, dedupe_key=text, at=NOW)[1]


def test_attaching_the_same_words_twice_is_harmless(store):
    case = new_case(store)
    thread = joined(store, case)
    reply, _ = store.record_inbound(thread.thread_id, "keep it please", dedupe_key="p", at=NOW)
    store.attach_inbound(MERCHANT, case.case_id, reply.message_id, excerpt="keep it")
    store.attach_inbound(MERCHANT, case.case_id, reply.message_id, excerpt="keep it")
    assert store.case_messages(MERCHANT, case.case_id) == (
        reply.model_copy(update={"text": "keep it"}),
    )
    with pytest.raises(MemoryConflict, match="other words"):
        store.attach_inbound(MERCHANT, case.case_id, reply.message_id, excerpt="please")


def test_combined_message_names_every_case_or_is_refused(store):
    first, second = new_case(store), new_case(store, order=OTHER_ORDER)
    thread = joined(store, first)
    joined(store, second)
    cases = ((MERCHANT, first.case_id), (MERCHANT, second.case_id))
    with pytest.raises(ValueError, match="name its order number"):
        store.claim_outbound(thread.thread_id, cases, f"Order {ORDER}?", dedupe_key="a", at=NOW)
    message, _ = store.claim_outbound(
        thread.thread_id, cases, f"Orders {ORDER} and {OTHER_ORDER}?", dedupe_key="a", at=NOW
    )
    assert store.thread_messages(thread.thread_id) == (message,)
    first_view = store.case_messages(MERCHANT, first.case_id)[0]
    second_view = store.case_messages(MERCHANT, second.case_id)[0]
    assert ORDER in first_view.request.text and OTHER_ORDER not in first_view.request.text
    assert OTHER_ORDER in second_view.request.text and ORDER not in second_view.request.text


def test_case_view_excludes_other_cases_on_the_same_thread(store):
    mine, other = new_case(store), new_case(store, merchant=BETA, order=OTHER_ORDER)
    manager = joined(store, mine, "synthetic:manager", "branch_manager")
    joined(store, other, "synthetic:manager", "branch_manager")
    secret, _ = store.claim_outbound(
        manager.thread_id,
        ((BETA, other.case_id),),
        f"Order {OTHER_ORDER}: other merchant's detail",
        dedupe_key="beta",
        at=NOW,
    )
    visible, _ = store.claim_outbound(
        manager.thread_id, ((MERCHANT, mine.case_id),), f"Order {ORDER}?", dedupe_key="mine", at=NOW
    )
    assert store.case_messages(MERCHANT, mine.case_id) == (visible,)
    assert store.case_messages(BETA, other.case_id) == (secret,)
    # A merchant's own thread holds nothing from the other merchant's case.
    merchant = joined(store, mine)
    assert store.thread_messages(merchant.thread_id) == ()
    assert [c.case_id for c in store.open_cases_for_thread(merchant.thread_id)] == [mine.case_id]


def test_open_cases_for_thread_drops_closed_cases(store):
    first, second = new_case(store), new_case(store, order=OTHER_ORDER)
    thread = joined(store, first)
    joined(store, second)
    assert [c.case_id for c in store.open_cases_for_thread(thread.thread_id)] == [
        first.case_id,
        second.case_id,
    ]
    store.close_case(MERCHANT, first.case_id, closed_by="manager", reason="done", at=NOW)
    assert [c.case_id for c in store.open_cases_for_thread(thread.thread_id)] == [second.case_id]


def test_person_keeps_one_role_in_a_case(store):
    case = new_case(store)
    thread = joined(store, case)
    joined(store, case)  # Same role again is harmless.
    with pytest.raises(MemoryConflict, match="another role"):
        store.add_participant(MERCHANT, case.case_id, thread.thread_id, "parcel_holder", at=NOW)


def test_customer_has_no_role():
    with pytest.raises(ValidationError):
        CaseClaim(
            case_id=uuid4(),
            role="customer",
            statement=AttributedStatement(
                actor_reference="x", text="y", source_reference="z", recorded_at=NOW
            ),
        )


def _reply_claim(case, message, actor="synthetic:merchant", role="merchant"):
    return CaseClaim(
        case_id=case.case_id,
        role=role,
        source_message_id=message.message_id,
        statement=AttributedStatement(
            actor_reference=actor,
            text=message.text if hasattr(message, "text") else "x",
            source_reference=f"message:{message.message_id}",
            recorded_at=NOW,
        ),
    )


def test_claim_must_cite_its_senders_attached_reply(store):
    case, other = new_case(store), new_case(store, order=OTHER_ORDER)
    thread = joined(store, case)
    reply, _ = store.record_inbound(thread.thread_id, "keep it", dedupe_key="p", at=NOW)
    with pytest.raises(MemoryConflict, match="not attached"):
        store.add_claim(MERCHANT, _reply_claim(case, reply))
    store.attach_inbound(MERCHANT, case.case_id, reply.message_id)
    with pytest.raises(MemoryConflict, match="not attached"):
        store.add_claim(MERCHANT, _reply_claim(other, reply))
    with pytest.raises(MemoryConflict, match="sender"):
        store.add_claim(MERCHANT, _reply_claim(case, reply, actor="synthetic:driver"))
    question, _ = store.claim_outbound(
        thread.thread_id, ((MERCHANT, case.case_id),), f"Order {ORDER}?", dedupe_key="q", at=NOW
    )
    with pytest.raises(ValueError, match="message from a person"):
        store.add_claim(MERCHANT, _reply_claim(case, question))
    with pytest.raises(MemoryConflict, match="role"):
        store.add_claim(MERCHANT, _reply_claim(case, reply, role="driver"))
    saved = store.add_claim(MERCHANT, _reply_claim(case, reply))
    assert store.case_claims(MERCHANT, case.case_id) == (saved,)


def test_shared_reply_exposes_and_ratifies_only_each_cases_exact_words(store):
    first, second = new_case(store), new_case(store, order=OTHER_ORDER)
    thread = joined(store, first)
    joined(store, second)
    first_words = f"{ORDER}: keep it"
    second_words = f"{OTHER_ORDER}: cancel it"
    reply, _ = store.record_inbound(
        thread.thread_id, f"{first_words}; {second_words}", dedupe_key="split", at=NOW
    )
    store.attach_inbound(MERCHANT, first.case_id, reply.message_id, excerpt=first_words)
    store.attach_inbound(MERCHANT, second.case_id, reply.message_id, excerpt=second_words)
    assert store.case_messages(MERCHANT, first.case_id)[0].text == first_words
    assert store.case_messages(MERCHANT, second.case_id)[0].text == second_words
    assert store.thread_messages(thread.thread_id)[0].text == reply.text
    with pytest.raises(MemoryConflict, match="outside this case"):
        store.add_claim(MERCHANT, _reply_claim(first, reply))
    first_claim = _reply_claim(first, reply.model_copy(update={"text": first_words}))
    assert store.add_claim(MERCHANT, first_claim) == first_claim


def test_shared_span_masks_other_order_in_each_case_view(store):
    first, second = new_case(store), new_case(store, order=OTHER_ORDER)
    thread = joined(store, first)
    joined(store, second)
    text = f"Orders {ORDER} and {OTHER_ORDER} are both ready"
    reply, _ = store.record_inbound(thread.thread_id, text, dedupe_key="shared", at=NOW)
    store.attach_inbound_many(
        reply.message_id,
        ((MERCHANT, first.case_id, text), (MERCHANT, second.case_id, text)),
    )
    first_view = store.case_messages(MERCHANT, first.case_id)[0].text
    second_view = store.case_messages(MERCHANT, second.case_id)[0].text
    assert ORDER in first_view and OTHER_ORDER not in first_view
    assert OTHER_ORDER in second_view and ORDER not in second_view
    assert store.thread_messages(thread.thread_id)[0].text == text


def test_claim_cannot_invent_words_in_an_unsplit_reply(store):
    case = new_case(store)
    thread = joined(store, case)
    reply, _ = store.record_inbound(thread.thread_id, "keep it", dedupe_key="plain", at=NOW)
    store.attach_inbound(MERCHANT, case.case_id, reply.message_id)
    invented = _reply_claim(case, reply.model_copy(update={"text": "cancel it"}))
    with pytest.raises(MemoryConflict, match="outside this case"):
        store.add_claim(MERCHANT, invented)


def test_corrupt_case_excerpt_is_not_projected_as_a_persons_words(store, database):
    case = new_case(store)
    thread = joined(store, case)
    reply, _ = store.record_inbound(thread.thread_id, "keep it", dedupe_key="plain", at=NOW)
    store.attach_inbound(MERCHANT, case.case_id, reply.message_id, excerpt="keep it")
    with database.transaction(write=True) as con:
        con.execute(
            "UPDATE coordination_message_cases SET excerpt='cancel it' "
            "WHERE message_id=? AND case_id=?",
            (str(reply.message_id), str(case.case_id)),
        )
    with pytest.raises(InvalidMemory, match="excerpt"):
        store.case_messages(MERCHANT, case.case_id)


def test_held_reply_survives_restart_and_resolves_with_later_evidence(store, database):
    first, second = new_case(store), new_case(store, order=OTHER_ORDER)
    thread = joined(store, first)
    joined(store, second)
    original, _ = store.record_inbound(thread.thread_id, "it is ready", dedupe_key="held", at=NOW)
    store.hold_inbound(original.message_id, (first.case_id, second.case_id))
    restarted = SQLiteCoordinationStore(SQLiteDatabase(database.path, dataset="synthetic"))
    assert restarted.pending_hold(thread.thread_id) == (
        original,
        (first.case_id, second.case_id),
    )
    assert restarted.case_messages(MERCHANT, first.case_id) == ()
    clarification, _ = restarted.record_inbound(
        thread.thread_id, f"Order {OTHER_ORDER}", dedupe_key="clear", at=NOW
    )
    with pytest.raises(MemoryConflict, match="recorded clarification"):
        restarted.attach_inbound(MERCHANT, second.case_id, original.message_id)
    with pytest.raises(MemoryConflict, match="selected order"):
        restarted.resolve_hold(
            original.message_id,
            clarification.message_id,
            ((MERCHANT, first.case_id, original.text, clarification.text),),
            at=NOW,
        )
    restarted.resolve_hold(
        original.message_id,
        clarification.message_id,
        ((MERCHANT, second.case_id, original.text, clarification.text),),
        at=NOW,
    )
    assert restarted.pending_hold(thread.thread_id) is None
    assert [m.text for m in restarted.case_messages(MERCHANT, second.case_id)] == [
        "it is ready",
        f"Order {OTHER_ORDER}",
    ]
    assert restarted.case_messages(MERCHANT, first.case_id) == ()
    with pytest.raises(MemoryConflict, match="pending hold"):
        restarted.resolve_hold(
            original.message_id,
            clarification.message_id,
            ((MERCHANT, first.case_id, original.text, clarification.text),),
            at=NOW,
        )


def test_resolve_hold_accepts_explicit_anchored_case_ids_only_when_selected(store):
    first = new_case(store, order=ORDER)
    second = new_case(store, order=OTHER_ORDER)
    thread = joined(store, first)
    joined(store, second)
    original, _ = store.record_inbound(
        thread.thread_id, "tomorrow", dedupe_key="held-anchor", at=NOW
    )
    store.hold_inbound(original.message_id, (first.case_id, second.case_id))
    clarification, _ = store.record_inbound(
        thread.thread_id, "Ahmad's order", dedupe_key="clear-anchor", at=NOW
    )
    with pytest.raises(MemoryConflict, match="selected order"):
        store.resolve_hold(
            original.message_id,
            clarification.message_id,
            ((MERCHANT, first.case_id, original.text, clarification.text),),
            at=NOW,
            anchored_case_ids=(second.case_id,),
        )
    store.resolve_hold(
        original.message_id,
        clarification.message_id,
        ((MERCHANT, first.case_id, original.text, clarification.text),),
        at=NOW,
        anchored_case_ids=(first.case_id,),
    )
    assert [m.text for m in store.case_messages(MERCHANT, first.case_id)] == [
        "tomorrow",
        "Ahmad's order",
    ]


def test_assigned_reply_cannot_later_be_held(store):
    case = new_case(store)
    thread = joined(store, case)
    reply, _ = store.record_inbound(thread.thread_id, "ready", dedupe_key="ready", at=NOW)
    store.attach_inbound(MERCHANT, case.case_id, reply.message_id)
    with pytest.raises(MemoryConflict, match="cannot be held"):
        store.hold_inbound(reply.message_id, (case.case_id,))


def test_invalid_multi_case_assignment_rolls_back_every_link(store):
    first, second = new_case(store), new_case(store, order=OTHER_ORDER)
    thread = joined(store, first)
    joined(store, second)
    reply, _ = store.record_inbound(
        thread.thread_id, f"{ORDER} ready; {OTHER_ORDER} delayed", dedupe_key="two", at=NOW
    )
    with pytest.raises(ValueError, match="exact words"):
        store.attach_inbound_many(
            reply.message_id,
            ((MERCHANT, first.case_id, f"{ORDER} ready"), (MERCHANT, second.case_id, "invented")),
        )
    assert store.case_messages(MERCHANT, first.case_id) == ()
    assert store.case_messages(MERCHANT, second.case_id) == ()


def test_conflicting_claims_both_stay_and_cannot_be_rewritten(store, database):
    case = new_case(store)
    first = store.add_claim(
        MERCHANT,
        CaseClaim(
            case_id=case.case_id,
            role="merchant",
            statement=AttributedStatement(
                actor_reference="synthetic:merchant",
                text="The customer is home",
                source_reference="sim-crm:1",
                recorded_at=NOW,
            ),
        ),
    )
    second = store.add_claim(
        MERCHANT,
        CaseClaim(
            case_id=case.case_id,
            role="parcel_holder",
            statement=AttributedStatement(
                actor_reference="synthetic:driver",
                text="Nobody answered",
                source_reference="sim-crm:2",
                recorded_at=NOW,
            ),
        ),
    )
    assert store.case_claims(MERCHANT, case.case_id) == (first, second)
    with database.transaction() as con:
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            con.execute("UPDATE coordination_claims SET payload='{}'")


def test_attach_refuses_outsiders_closed_cases_and_invented_excerpts(store):
    case = new_case(store)
    thread = joined(store, case)
    outsider = store.thread_for(person("synthetic:outsider"), at=NOW)
    theirs, _ = store.record_inbound(outsider.thread_id, "hello", dedupe_key="o", at=NOW)
    with pytest.raises(MemoryConflict, match="not part of this case"):
        store.attach_inbound(MERCHANT, case.case_id, theirs.message_id)
    reply, _ = store.record_inbound(thread.thread_id, "keep it please", dedupe_key="p", at=NOW)
    with pytest.raises(ValueError, match="exact words"):
        store.attach_inbound(MERCHANT, case.case_id, reply.message_id, excerpt="cancel it")
    store.attach_inbound(MERCHANT, case.case_id, reply.message_id, excerpt="keep it")
    late, _ = store.record_inbound(thread.thread_id, "late", dedupe_key="q", at=NOW)
    store.close_case(MERCHANT, case.case_id, closed_by="manager", reason="done", at=NOW)
    with pytest.raises(MemoryConflict, match="closed case"):
        store.attach_inbound(MERCHANT, case.case_id, late.message_id)
    # A late reply is not lost.
    assert store.thread_messages(thread.thread_id)[-1] == late


def test_closed_case_refuses_messages_and_deadlines_and_closes_once(store):
    case = new_case(store)
    thread = joined(store, case)
    closed = store.close_case(MERCHANT, case.case_id, closed_by="manager", reason="done", at=NOW)
    assert (closed.closed_by, closed.closure_reason) == ("manager", "done")
    with pytest.raises(MemoryConflict, match="closed case"):
        store.claim_outbound(
            thread.thread_id, ((MERCHANT, case.case_id),), f"Order {ORDER}", dedupe_key="a", at=NOW
        )
    with pytest.raises(MemoryConflict, match="closed case"):
        store.schedule_deadline(
            MERCHANT,
            CaseDeadline(case_id=case.case_id, kind="reminder", due_at=NOW, created_at=NOW),
        )
    with pytest.raises(MemoryConflict, match="already closed"):
        store.close_case(MERCHANT, case.case_id, closed_by="manager", reason="again", at=NOW)


# Deadlines


def test_deadline_fires_once_and_only_when_due(store, database):
    case = new_case(store)
    thread = joined(store, case)
    due = NOW + timedelta(hours=2)
    deadline, created = store.schedule_deadline(
        MERCHANT,
        CaseDeadline(
            case_id=case.case_id,
            kind="reminder",
            thread_id=thread.thread_id,
            due_at=due,
            created_at=NOW,
        ),
    )
    assert created
    assert store.due_deadlines(due - timedelta(microseconds=1)) == ()
    assert store.due_deadlines(due) == (deadline,)
    with pytest.raises(MemoryConflict, match="not due"):
        store.fire_deadline(MERCHANT, deadline.deadline_id, at=NOW)
    with pytest.raises(MemoryNotFound):
        store.fire_deadline(BETA, deadline.deadline_id, at=due)
    assert store.fire_deadline(MERCHANT, deadline.deadline_id, at=due)
    assert not reopened(database).fire_deadline(MERCHANT, deadline.deadline_id, at=due)
    assert store.due_deadlines(due) == ()


def test_deadline_order_handles_fractional_seconds(store):
    case = new_case(store)
    whole, _ = store.schedule_deadline(
        MERCHANT,
        CaseDeadline(case_id=case.case_id, kind="reminder", due_at=NOW, created_at=NOW),
    )
    fractional, _ = store.schedule_deadline(
        MERCHANT,
        CaseDeadline(
            case_id=case.case_id,
            kind="propose_without_answer",
            due_at=NOW - timedelta(microseconds=500000),
            created_at=NOW,
        ),
    )
    assert store.due_deadlines(NOW - timedelta(microseconds=500000)) == (fractional,)
    assert store.due_deadlines(NOW) == (fractional, whole)


def test_one_pending_deadline_per_kind_and_person(store):
    case = new_case(store)
    thread = joined(store, case)
    other = joined(store, case, "synthetic:driver", "parcel_holder")

    def schedule(thread_id, kind="reminder"):
        return store.schedule_deadline(
            MERCHANT,
            CaseDeadline(
                case_id=case.case_id,
                kind=kind,
                thread_id=thread_id,
                due_at=NOW + timedelta(hours=2),
                created_at=NOW,
            ),
        )

    first, created = schedule(thread.thread_id)
    repeat, again = schedule(thread.thread_id)
    assert created and not again and repeat == first
    assert schedule(other.thread_id)[1]
    assert schedule(thread.thread_id, "propose_without_answer")[1]
    assert schedule(None)[1] and not schedule(None)[1]
    outsider = store.thread_for(person("synthetic:outsider"), at=NOW)
    with pytest.raises(MemoryConflict, match="not part of this case"):
        schedule(outsider.thread_id)


def test_cancelling_deadlines_by_person_and_on_closure(store):
    case = new_case(store)
    thread = joined(store, case)
    other = joined(store, case, "synthetic:driver", "parcel_holder")
    for person_thread in (thread, other):
        store.schedule_deadline(
            MERCHANT,
            CaseDeadline(
                case_id=case.case_id,
                kind="reminder",
                thread_id=person_thread.thread_id,
                due_at=NOW,
                created_at=NOW,
            ),
        )
    # A reply from one person stops only their wait.
    assert store.cancel_deadlines(MERCHANT, case.case_id, at=NOW, thread_id=thread.thread_id) == 1
    assert [d.thread_id for d in store.due_deadlines(NOW)] == [other.thread_id]
    store.close_case(MERCHANT, case.case_id, closed_by="manager", reason="done", at=NOW)
    assert store.due_deadlines(NOW) == ()
    assert {d.state for d in store.case_deadlines(MERCHANT, case.case_id)} == {"cancelled"}


# Durable records: invalid data


@pytest.mark.parametrize(
    "corrupt",
    [
        "UPDATE coordination_cases SET payload='not json'",
        "UPDATE coordination_cases SET merchant_id='fixture-merchant' , payload=replace(payload,"
        '\'"merchant_id":"fixture-merchant"\',\'"merchant_id":"fixture-merchant-beta"\')',
        "UPDATE coordination_cases SET closed_at='2026-11-02T12:00:00+00:00'",
    ],
)
def test_corrupt_case_is_invalid_not_loaded(store, database, corrupt):
    case = new_case(store)
    with database.transaction(write=True) as con:
        con.execute(corrupt)
    with pytest.raises(InvalidMemory):
        store.load_case(MERCHANT, case.case_id)


def test_corrupt_message_claim_and_deadline_are_invalid(store, database):
    case = new_case(store)
    thread = joined(store, case)
    store.record_inbound(thread.thread_id, "one", dedupe_key="p", at=NOW)
    store.add_claim(
        MERCHANT,
        CaseClaim(
            case_id=case.case_id,
            role="merchant",
            statement=AttributedStatement(
                actor_reference="a", text="b", source_reference="c", recorded_at=NOW
            ),
        ),
    )
    store.schedule_deadline(
        MERCHANT,
        CaseDeadline(case_id=case.case_id, kind="reminder", due_at=NOW, created_at=NOW),
    )
    with database.transaction(write=True) as con:
        con.execute("UPDATE coordination_messages SET payload='{}'")
        con.execute("UPDATE coordination_deadlines SET payload='{}'")
        con.execute("DROP TRIGGER coordination_claim_no_update")
        con.execute("UPDATE coordination_claims SET payload='{}'")
    with pytest.raises(InvalidMemory):
        store.thread_messages(thread.thread_id)
    with pytest.raises(InvalidMemory):
        store.case_claims(MERCHANT, case.case_id)
    with pytest.raises(InvalidMemory):
        store.due_deadlines(NOW)


def test_record_validators_refuse_bad_shapes():
    with pytest.raises(ValidationError, match="closure requires"):
        CoordinationCase(
            merchant_id=MERCHANT,
            company_order_number=ORDER,
            trigger="delay",
            trigger_reference="r",
            opened_at=NOW,
            closed_by="manager",
        )
    with pytest.raises(ValidationError, match="precede"):
        CoordinationCase(
            merchant_id=MERCHANT,
            company_order_number=ORDER,
            trigger="delay",
            trigger_reference="r",
            opened_at=NOW,
            closed_by="m",
            closure_reason="r",
            closed_at=NOW - timedelta(seconds=1),
        )
    with pytest.raises(ValidationError):
        CoordinationCase(
            merchant_id=MERCHANT,
            company_order_number=ORDER,
            trigger="invented",
            trigger_reference="r",
            opened_at=NOW,
        )
    with pytest.raises(ValidationError, match="resolution time"):
        CaseDeadline(case_id=uuid4(), kind="reminder", due_at=NOW, created_at=NOW, state="fired")
    with pytest.raises(ValidationError):
        CaseDeadline(case_id=uuid4(), kind="invented", due_at=NOW, created_at=NOW)
    with pytest.raises(ValidationError, match="holder kind"):
        ParcelHolder(kind="drone", reference="x")
    with pytest.raises(ValidationError, match="company reference"):
        ParcelHolder(kind="virtual")


def test_history_validators_refuse_disorder():
    from wasel_core.domain.logistics import CompanyOrderHistory, OrderStep

    def step(sequence, at):
        return OrderStep(sequence=sequence, status="Picked Up", holder=DRIVER, occurred_at=at)

    def history(*steps):
        return CompanyOrderHistory(
            company_order_number=ORDER,
            merchant_id=MERCHANT,
            steps=steps,
            delay_count=0,
            request_cancel_count=0,
            observed_at=NOW,
            source_reference="x",
        )

    assert history(step(1, NOW), step(2, NOW)).current_step.sequence == 2
    with pytest.raises(ValidationError, match="increasing sequence"):
        history(step(2, NOW), step(1, NOW))
    with pytest.raises(ValidationError, match="precede"):
        history(step(1, NOW), step(2, NOW - timedelta(seconds=1)))
    with pytest.raises(ValidationError):
        history()


def test_audit_holds_codes_and_never_message_text(store, database):
    case = new_case(store)
    thread = joined(store, case)
    text = f"Order {ORDER}: private question"
    claimed, _ = store.claim_outbound(
        thread.thread_id, ((MERCHANT, case.case_id),), text, dedupe_key="a", at=NOW
    )
    store.record_send_outcome(
        claimed.model_copy(update={"state": OutboundState.UNKNOWN, "detail": "x"})
    )
    with database.transaction() as con:
        rows = con.execute("SELECT payload FROM audit").fetchall()
    actions = [json.loads(row["payload"])["action"] for row in rows]
    assert "coordination.case_opened" in actions
    assert "coordination.message_claimed" in actions
    assert "coordination.message_outcome" in actions
    assert all("private question" not in row["payload"] for row in rows)


def test_v6_application_database_upgrades_and_keeps_data(tmp_path):
    path = tmp_path / "v6.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=6)
    with sqlite3.connect(path) as con:
        con.execute("INSERT INTO pickup_requests VALUES ('r','m','held','{}')")
    with pytest.raises(InvalidMemory, match="explicit upgrade"):
        SQLiteDatabase(path, dataset="synthetic")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    database = SQLiteDatabase(path, dataset="synthetic")
    with database.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM pickup_requests").fetchone()[0] == 1
    case = new_case(SQLiteCoordinationStore(database))
    assert SQLiteCoordinationStore(database).load_case(MERCHANT, case.case_id) == case


def test_a_labelled_message_repeats_after_restart_without_the_label_cache(store, database):
    """Labels live in memory; a repeat after restart must still be the same message."""
    case = new_case(store)
    thread = joined(store, case)
    messaging = CountingMessaging()
    cases = ((MERCHANT, case.case_id),)
    text = f"Order {ORDER}: is the customer reachable?"
    labelled = CaseMessenger(store, messaging)
    labelled.set_label(case.case_id, ORDER, "Ahmad", "delay")
    first = asyncio.run(labelled.send(thread.thread_id, cases, text, dedupe_key="ask"))
    label = f"Order {ORDER} · Ahmad\nDelivery delay · تأخير التوصيل\n\n"
    assert first.request.text.startswith(label)
    again = asyncio.run(
        CaseMessenger(reopened(database), messaging).send(
            thread.thread_id, cases, text, dedupe_key="ask"
        )
    )
    assert again == first and len(messaging.messages) == 1
