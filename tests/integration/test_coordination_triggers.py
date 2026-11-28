"""D2 event/clock machinery with a recording agent; no provider calls or prompt claims."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from test_coordination_records import BETA, DRIVER, MERCHANT, TRANSFER

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.agent import CaseCoordinator, WakeOutcome
from wasel_core.coordination.clocks import clock_fire_time
from wasel_core.domain.coordination import CoordinationCase, CoordinationTrigger
from wasel_core.domain.policy import BranchCoordinationLimits
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory, MemoryConflict, MemoryNotFound
from wasel_runtime.settings import FilePolicy

LOCAL = ZoneInfo("Asia/Beirut")
NOW = datetime(2026, 11, 14, 12, tzinfo=UTC)


class Recorder:
    supports_delay_triggers = True

    def __init__(self):
        self.wakes = []

    async def run(self, wake):
        self.wakes.append(wake)
        return WakeOutcome("waiting")


@pytest.fixture
def store(database):
    return SQLiteCoordinationStore(database)


@pytest.fixture
def setup(company, store, simulator_settings):
    agent = Recorder()
    policy = FilePolicy(simulator_settings).get_policy()

    def coordinator(*, model=agent, at=None, policy_override=None, storage=store):
        return CaseCoordinator(
            storage,
            RecordingMessagingAdapter(),
            company,
            policy_override or policy,
            lambda _: model,
            actor_reference="fixture-coordination-sender",
            clock=(lambda: at) if at else company.state.now,
        )

    return company, store, agent, coordinator


def order(company, *, status="Delayed", branch="A", at=NOW):
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.add_step(
        number, status, holder=DRIVER, branch_id=branch, reason="No Answer لم يرد", at=at
    )
    return number


def trigger(reference="delay:one", *, merchant=MERCHANT, number="SIM-ONE", kind="delay"):
    return CoordinationTrigger(
        merchant_id=merchant,
        company_order_number=number,
        trigger=kind,
        trigger_reference=reference,
        step_sequence=1,
        occurred_at=NOW,
        recorded_at=NOW,
        data={"reason": "No Answer لم يرد"},
    )


def test_first_delay_opens_without_merchant_claim_and_second_delay_wakes_same_case(setup):
    company, store, agent, coordinator = setup
    number = order(company)
    (first,) = asyncio.run(coordinator().poll_delays(MERCHANT))
    assert first.trigger == "delay" and first.opened_at_step == 1
    assert not store.case_claims(MERCHANT, first.case_id)
    assert not store.participants(MERCHANT, first.case_id)
    assert len(agent.wakes) == 1 and agent.wakes[0].reason == "case_opened"
    company.coordination.add_step(number, "Delayed", holder=TRANSFER, branch_id="B")
    (second,) = asyncio.run(coordinator().poll_delays(MERCHANT))
    assert second.case_id == first.case_id and len(agent.wakes) == 2
    assert agent.wakes[-1].reason == "trigger_received"
    records = store.case_triggers(MERCHANT, first.case_id)
    assert [r.data["step"]["holder"]["kind"] for r in records] == ["person", "virtual"]
    assert (
        len([e for e in store.case_trace(MERCHANT, first.case_id) if e.kind == "trigger_received"])
        == 2
    )
    assert asyncio.run(coordinator().poll_delays(MERCHANT)) == ()
    assert len(agent.wakes) == 2


def test_delay_joins_open_cancellation_and_a_later_rejection_is_also_recorded(setup):
    company, store, agent, coordinator = setup
    number = order(company, status="Request Cancel")
    event = company.coordination.reject_cancellation(number, "Keep it", "synthetic:merchant")
    (first,) = asyncio.run(coordinator().poll_rejections(MERCHANT))
    company.coordination.add_step(number, "Delayed", holder=DRIVER, branch_id="A")
    (second,) = asyncio.run(coordinator().poll_delays(MERCHANT))
    assert second.case_id == first.case_id
    assert [r.trigger for r in store.case_triggers(MERCHANT, first.case_id)] == [
        "rejected_cancellation",
        "delay",
    ]
    assert (
        store.case_claims(MERCHANT, first.case_id)[0].statement.source_reference
        == event.event_reference
    )
    company.coordination.add_step(number, "Request Cancel", holder=DRIVER, branch_id="A")
    company.coordination.reject_cancellation(number, "Still keep it", "synthetic:merchant")
    (third,) = asyncio.run(coordinator().poll_rejections(MERCHANT))
    assert third.case_id == first.case_id and len(agent.wakes) == 3
    assert [c.statement.text for c in store.case_claims(MERCHANT, first.case_id)] == [
        "Keep it",
        "Still keep it",
    ]


def test_repeat_after_closure_does_not_reopen_but_new_event_does(setup):
    company, store, agent, coordinator = setup
    number = order(company)
    (first,) = asyncio.run(coordinator().poll_delays(MERCHANT))
    store.close_case(
        MERCHANT, first.case_id, closed_by="manager", reason="Resolved", at=company.state.now()
    )
    assert asyncio.run(coordinator().poll_delays(MERCHANT)) == ()
    company.coordination.add_step(number, "Delayed", holder=DRIVER)
    (next_case,) = asyncio.run(coordinator().poll_delays(MERCHANT))
    assert next_case.case_id != first.case_id and len(agent.wakes) == 2
    assert len(store.cases_for_order(MERCHANT, number)) == 2


def test_crash_after_commit_before_wake_resumes_with_recorded_evidence(setup, database):
    company, store, agent, coordinator = setup
    order(company)
    (first,) = asyncio.run(coordinator(model=object()).poll_delays(MERCHANT))
    assert len(agent.wakes) == 0
    restarted = SQLiteCoordinationStore(SQLiteDatabase(database.path, dataset="synthetic"))
    assert asyncio.run(coordinator(storage=restarted).run_due()) == 1
    assert len(agent.wakes) == 1 and agent.wakes[0].case.case_id == first.case_id
    assert (
        restarted.case_triggers(MERCHANT, first.case_id)[0].data["step"]["reason"]
        == "No Answer لم يرد"
    )
    assert asyncio.run(coordinator(storage=restarted).run_due()) == 0
    assert asyncio.run(coordinator(storage=restarted).poll_delays(MERCHANT)) == ()


def test_incomplete_investigator_defers_delay_work_but_ordinary_cancellation_runs(setup):
    company, store, agent, coordinator = setup
    agent.supports_delay_triggers = False
    delayed = order(company)
    (case,) = asyncio.run(coordinator().poll_delays(MERCHANT))
    assert asyncio.run(coordinator().run_due()) == 0 and agent.wakes == []
    assert any(d.state == "pending" for d in store.case_deadlines(MERCHANT, case.case_id))
    canceled = order(company, status="Request Cancel")
    company.coordination.reject_cancellation(canceled, "Keep", "synthetic:merchant")
    (opened,) = asyncio.run(coordinator().poll_rejections(MERCHANT))
    assert opened.company_order_number == canceled and delayed != canceled
    assert len(agent.wakes) == 1


def test_concurrent_workers_attach_all_triggers_to_one_open_case(store, database):
    def accept(i):
        independent = SQLiteCoordinationStore(SQLiteDatabase(database.path, dataset="synthetic"))
        return independent.accept_trigger(trigger(f"delay:{i}"))

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(accept, range(6)))
    ids = {case.case_id for case, fresh, marker in results}
    assert len(ids) == 1 and all(fresh for _, fresh, _ in results)
    case_id = next(iter(ids))
    assert len(store.case_triggers(MERCHANT, case_id)) == 6
    assert len([d for d in store.case_deadlines(MERCHANT, case_id) if d.state == "pending"]) == 1


def test_transaction_failure_leaves_neither_trigger_case_nor_wake(store, database, monkeypatch):
    original = store._save_trigger

    def crash(*args):
        original(*args)
        raise RuntimeError("Injected interruption")

    monkeypatch.setattr(store, "_save_trigger", crash)
    with pytest.raises(RuntimeError, match="Injected"):
        store.accept_trigger(trigger())
    with sqlite3.connect(database.path) as con:
        for table in (
            "coordination_cases",
            "coordination_triggers",
            "coordination_trace",
            "coordination_deadlines",
        ):
            assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_store_scopes_trigger_identity_and_refuses_reference_reuse_for_other_order(store):
    mine, _, _ = store.accept_trigger(trigger())
    other, _, _ = store.accept_trigger(trigger(merchant=BETA))
    assert mine.case_id != other.case_id
    with pytest.raises(MemoryNotFound):
        store.case_triggers(BETA, mine.case_id)
    with pytest.raises(MemoryConflict, match="another order"):
        store.accept_trigger(trigger(number="SIM-OTHER"))


def test_open_case_also_enforces_m41_without_losing_trigger_reference(store):
    first, created = store.open_case(
        CoordinationCase(
            merchant_id=MERCHANT,
            company_order_number="SIM-ONE",
            trigger="delay",
            trigger_reference="one",
            opened_at=NOW,
        )
    )
    assert created
    second, created = store.open_case(
        CoordinationCase(
            merchant_id=MERCHANT,
            company_order_number="SIM-ONE",
            trigger="no_action_limit",
            trigger_reference="two",
            opened_at=NOW,
        )
    )
    assert not created and second == first
    assert [r.trigger_reference for r in store.case_triggers(MERCHANT, first.case_id)] == [
        "one",
        "two",
    ]


@pytest.mark.parametrize(
    "hour,minute,day,target_hour",
    [
        (20, 59, 14, 20),
        (21, 0, 15, 8),
        (23, 59, 15, 8),
        (0, 0, 14, 8),
        (7, 59, 14, 8),
        (8, 0, 14, 8),
    ],
)
def test_night_clock_boundary(hour, minute, day, target_hour):
    expiry = datetime(2026, 11, 14, hour, minute, tzinfo=LOCAL)
    result = clock_fire_time(expiry).astimezone(LOCAL)
    assert (result.day, result.hour) == (day, target_hour)
    assert result.minute == (minute if hour in (8, 20) else 0)


@pytest.mark.parametrize("month,day", [(3, 28), (10, 24)])
def test_night_deferral_uses_local_08_across_beirut_dst_changes(month, day):
    expiry = datetime(2026, month, day, 21, tzinfo=LOCAL)
    result = clock_fire_time(expiry).astimezone(LOCAL)
    assert result.date() == (expiry + timedelta(days=1)).date() and result.hour == 8


def test_per_branch_clocks_cross_once_and_inactivity_restarts_on_new_step(
    setup, simulator_settings
):
    company, store, agent, coordinator = setup
    first = datetime(2026, 11, 10, 10, tzinfo=LOCAL)
    number = order(company, status="In Warehouse", branch="start", at=first)
    current = company.coordination.add_step(
        number, "Picked Up", holder=DRIVER, branch_id="current", at=first + timedelta(hours=10)
    )
    company.coordination.set_delivery_branch(number, "delivery")
    policy = (
        FilePolicy(simulator_settings)
        .get_policy()
        .model_copy(
            update={
                "coordination_limits": (
                    BranchCoordinationLimits(branch_id="delivery", late_limit_hours=24),
                    BranchCoordinationLimits(branch_id="current", no_action_limit_hours=12),
                )
            }
        )
    )
    before = first + timedelta(hours=21)
    assert asyncio.run(coordinator(at=before, policy_override=policy).check_clocks(MERCHANT)) == ()
    after = first + timedelta(hours=25)
    changed = asyncio.run(coordinator(at=after, policy_override=policy).check_clocks(MERCHANT))
    assert len(changed) == 2 and changed[0].case_id == changed[1].case_id
    case = changed[0]
    assert {r.trigger for r in store.case_triggers(MERCHANT, case.case_id)} == {
        "late_limit",
        "no_action_limit",
    }
    assert len(agent.wakes) == 2
    assert asyncio.run(coordinator(at=after, policy_override=policy).check_clocks(MERCHANT)) == ()
    company.coordination.add_step(number, "Picked Up", holder=DRIVER, branch_id="current", at=after)
    assert asyncio.run(coordinator(at=after, policy_override=policy).check_clocks(MERCHANT)) == ()
    again = after + timedelta(hours=24)
    changed = asyncio.run(coordinator(at=again, policy_override=policy).check_clocks(MERCHANT))
    assert len(changed) == 1 and changed[0].case_id == case.case_id
    records = store.case_triggers(MERCHANT, case.case_id)
    assert len(records) == 3 and records[-1].data["clock"]["step_sequence"] == current.sequence + 1


@pytest.mark.parametrize(
    ("status", "detail"),
    [("Picked Up", None), ("In Warehouse", "To Be Delivered")],
)
def test_a_parcel_silent_72_hours_with_a_driver_opens_a_no_action_case(setup, status, detail):
    """Proposal 6 (2026-11-28): the September record had 937 open orders silent over 72 hours
    while with a driver. The existing no-action clock already covers them, whatever the status
    reads: it counts from the last step at the current branch, with the 72-hour default. The
    company's own 72-hour rules are unanswered (T009); this is WASEL's working assumption."""
    company, store, agent, coordinator = setup
    dispatched = datetime(2026, 11, 10, 10, tzinfo=LOCAL)
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.add_step(
        number, status, holder=DRIVER, detail=detail, branch_id="A", at=dispatched
    )
    early = dispatched + timedelta(hours=71, minutes=59)
    assert asyncio.run(coordinator(at=early).check_clocks(MERCHANT)) == ()
    due = dispatched + timedelta(hours=72)
    changed = asyncio.run(coordinator(at=due).check_clocks(MERCHANT))
    assert {case.company_order_number for case in changed} == {number}
    records = store.case_triggers(MERCHANT, changed[0].case_id)
    silent = next(r for r in records if r.trigger == "no_action_limit")
    assert silent.data["clock"]["limit_hours"] == 72
    assert silent.data["current_step"]["holder"]["reference"] == DRIVER.reference
    assert agent.wakes  # the case wakes the agent, which opens with the holder's account (M69)


def test_missing_late_inputs_do_not_block_no_action_and_missing_both_are_logged(setup, database):
    company, store, agent, coordinator = setup
    number = order(company, status="Picked Up", branch="A", at=NOW - timedelta(hours=100))
    empty = company.state.add_portal_order(MERCHANT)
    (case,) = asyncio.run(coordinator(at=NOW).check_clocks(MERCHANT))
    assert case.company_order_number == number and case.trigger == "no_action_limit"
    assert len(agent.wakes) == 1
    with sqlite3.connect(database.path) as con:
        logs = [json.loads(row[0]) for row in con.execute("SELECT payload FROM audit")]
    skipped = [r for r in logs if r["action"] == "coordination.clock_skipped"]
    assert any(
        r["subject_reference"] == number and r["outcome"].startswith("late_missing")
        for r in skipped
    )
    assert sum(r["subject_reference"] == empty for r in skipped) == 2


def test_delay_is_immediate_at_night_but_clock_waits_for_08(setup):
    company, store, agent, coordinator = setup
    expiry = datetime(2026, 11, 13, 22, tzinfo=LOCAL)
    number = order(company, status="In Warehouse", branch="A", at=expiry - timedelta(hours=72))
    company.coordination.set_delivery_branch(number, "A")
    assert asyncio.run(coordinator(at=expiry).check_clocks(MERCHANT)) == ()
    company.coordination.add_step(number, "Delayed", holder=DRIVER, branch_id="A", at=expiry)
    (case,) = asyncio.run(coordinator(at=expiry).poll_delays(MERCHANT))
    assert len(agent.wakes) == 1
    assert (
        asyncio.run(coordinator(at=expiry + timedelta(hours=9, minutes=59)).check_clocks(MERCHANT))
        == ()
    )
    changed = asyncio.run(coordinator(at=expiry + timedelta(hours=10)).check_clocks(MERCHANT))
    assert len(changed) == 1 and changed[0].case_id == case.case_id


def test_other_merchant_events_and_clocks_open_nothing(setup):
    company, store, agent, coordinator = setup
    number = company.state.add_portal_order(BETA)
    company.coordination.add_step(
        number, "Delayed", holder=DRIVER, branch_id="A", at=NOW - timedelta(hours=100)
    )
    company.coordination.set_delivery_branch(number, "A")
    assert asyncio.run(coordinator(at=NOW).poll_delays(MERCHANT)) == ()
    assert asyncio.run(coordinator(at=NOW).check_clocks(MERCHANT)) == ()
    assert agent.wakes == []


def test_legacy_upgrade_preserves_closed_trigger_dedupe_and_refuses_duplicate_open_cases(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=11)
    case = CoordinationCase(
        merchant_id=MERCHANT,
        company_order_number="SIM-ONE",
        trigger="delay",
        trigger_reference="old",
        opened_at=NOW,
    )
    with sqlite3.connect(path) as con:
        con.execute(
            "INSERT INTO coordination_cases VALUES (?,?,?,?,?,?)",
            (str(case.case_id), MERCHANT, "SIM-ONE", "old", None, case.model_dump_json()),
        )
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    store = SQLiteCoordinationStore(SQLiteDatabase(path, dataset="synthetic"))
    records = store.case_triggers(MERCHANT, case.case_id)
    assert records[0].data == {"legacy_opening": True}
    store.close_case(MERCHANT, case.case_id, closed_by="manager", reason="Done", at=NOW)
    original, fresh, marker = store.accept_trigger(trigger("old"))
    assert original.case_id == case.case_id and not fresh and marker is None
    duplicate_path = tmp_path / "duplicates.sqlite3"
    SQLiteDatabase.initialize(duplicate_path, dataset="synthetic", version=11)
    with sqlite3.connect(duplicate_path) as con:
        for i in range(2):
            other = case.model_copy(update={"case_id": uuid4(), "trigger_reference": f"old:{i}"})
            con.execute(
                "INSERT INTO coordination_cases VALUES (?,?,?,?,?,?)",
                (
                    str(other.case_id),
                    MERCHANT,
                    "SIM-ONE",
                    other.trigger_reference,
                    None,
                    other.model_dump_json(),
                ),
            )
    with pytest.raises(InvalidMemory, match="duplicate open"):
        SQLiteDatabase.upgrade(duplicate_path, dataset="synthetic")
    with sqlite3.connect(duplicate_path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 11
        assert con.execute("SELECT count(*) FROM coordination_cases").fetchone()[0] == 2


def test_expired_clock_replay_stays_consumed_after_closure_and_new_step_rearms_inactivity(setup):
    company, store, agent, coordinator = setup
    number = order(company, status="In Warehouse", at=NOW - timedelta(hours=100))
    company.coordination.set_delivery_branch(number, "A")
    changed = asyncio.run(coordinator(at=NOW).check_clocks(MERCHANT))
    first = changed[0]
    assert len(changed) == 2
    store.close_case(MERCHANT, first.case_id, closed_by="manager", reason="Handled", at=NOW)
    assert asyncio.run(coordinator(at=NOW + timedelta(days=1)).check_clocks(MERCHANT)) == ()
    company.coordination.add_step(number, "Picked Up", holder=DRIVER, branch_id="A", at=NOW)
    (reopened,) = asyncio.run(coordinator(at=NOW + timedelta(days=4)).check_clocks(MERCHANT))
    assert reopened.case_id != first.case_id and reopened.trigger == "no_action_limit"


@pytest.mark.parametrize("missing", ["registration", "delivery_branch"])
def test_each_missing_late_input_still_allows_no_action(setup, missing):
    company, store, agent, coordinator = setup
    number = order(
        company,
        status="In Warehouse" if missing == "delivery_branch" else "Picked Up",
        at=NOW - timedelta(hours=100),
    )
    if missing == "registration":
        company.coordination.set_delivery_branch(number, "A")
    (opened,) = asyncio.run(coordinator(at=NOW).check_clocks(MERCHANT))
    assert opened.trigger == "no_action_limit"


@pytest.mark.parametrize("scenario", ["unavailable", "invalid_data"])
def test_unavailable_or_invalid_reads_do_not_create_cases(setup, scenario):
    company, store, agent, coordinator = setup
    number = order(company, status="Delayed", at=NOW - timedelta(hours=100))
    current = coordinator(at=NOW)
    current.company = company.for_scenario(scenario)
    assert asyncio.run(current.poll_delays(MERCHANT)) == ()
    assert asyncio.run(current.check_clocks(MERCHANT)) == ()
    assert not store.cases_for_order(MERCHANT, number) and not agent.wakes


def test_changed_limit_is_a_new_clock_basis_but_unchanged_late_clock_survives_new_steps(
    setup, simulator_settings
):
    company, store, agent, coordinator = setup
    number = order(company, status="In Warehouse", at=NOW - timedelta(hours=100))
    company.coordination.set_delivery_branch(number, "A")
    asyncio.run(coordinator(at=NOW).check_clocks(MERCHANT))
    company.coordination.add_step(number, "Picked Up", holder=DRIVER, branch_id="A", at=NOW)
    assert asyncio.run(coordinator(at=NOW).check_clocks(MERCHANT)) == ()
    policy = (
        FilePolicy(simulator_settings)
        .get_policy()
        .model_copy(
            update={
                "coordination_limits": (
                    BranchCoordinationLimits(branch_id="A", late_limit_hours=48),
                )
            }
        )
    )
    (reopened,) = asyncio.run(coordinator(at=NOW, policy_override=policy).check_clocks(MERCHANT))
    assert store.case_triggers(MERCHANT, reopened.case_id)[-1].trigger == "late_limit"


def test_trigger_payload_is_append_only_and_corrupt_identity_is_refused(store, database):
    case, _, _ = store.accept_trigger(trigger())
    payload = store.case_triggers(MERCHANT, case.case_id)[0].model_dump(mode="json") | {
        "merchant_id": BETA
    }
    with sqlite3.connect(database.path) as con:
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            con.execute("UPDATE coordination_triggers SET payload='{}'")
        con.execute("DROP TRIGGER coordination_trigger_no_update")
        con.execute("UPDATE coordination_triggers SET payload=?", (json.dumps(payload),))
    with pytest.raises(InvalidMemory, match="trigger identity"):
        store.case_triggers(MERCHANT, case.case_id)
