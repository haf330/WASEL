"""D1: invented delay events and clock inputs; no agent or provider calls."""

import asyncio
import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_coordination_records import (
    BETA,
    DRIVER,
    MERCHANT,
    NOW,
    TRANSFER,
    context,
    scenario_c_order,
)

from wasel_core.domain.coordination_reads import (
    ActiveCoordinationOrdersRequest,
    ActiveCoordinationOrdersResult,
    DelayEventsRequest,
    DelayEventsResult,
)
from wasel_core.domain.policy import CompanyPolicy
from wasel_runtime.settings import FilePolicy, RuntimeSettings, load_settings
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.company import SimulatedCompany


def delays(company, ctx=None, after=0):
    request = DelayEventsRequest(account_context=ctx or context(company), after_sequence=after)
    result = asyncio.run(company.list_delay_events(request))
    assert result.matches_request(request)
    return result


def active(company, ctx=None):
    request = ActiveCoordinationOrdersRequest(account_context=ctx or context(company))
    result = asyncio.run(company.list_active_coordination_orders(request))
    assert result.matches_request(request)
    return result


def test_delay_cursor_keeps_exact_step_and_survives_restart(company, simulator_settings):
    number = scenario_c_order(company)
    first = delays(company).events[0]
    assert first.company_order_number == number
    assert first.step.reason == "سيتم توصيله في المرة الثانية"
    assert first.step.holder == DRIVER
    assert first.step.branch_id == "A" and first.step.sequence == 2
    assert first.source_reference == "simulator:order-steps"
    assert delays(company, after=first.sequence).events == ()
    company.coordination.add_step(
        number,
        "Delayed",
        holder=TRANSFER,
        detail="تفصيل كما ورد",
        reason="No Answer لم يرد",
        branch_id="B",
    )
    restarted = SimulatedCompany(simulator_settings)
    assert delays(restarted).events[0] == first
    (second,) = delays(restarted, after=first.sequence).events
    assert second.sequence > first.sequence and second.event_reference != first.event_reference
    assert second.step.detail == "تفصيل كما ورد" and second.step.holder == TRANSFER
    assert second.step.reason == "No Answer لم يرد" and second.step.branch_id == "B"
    assert second.step.sequence == 4


@pytest.mark.parametrize(
    ("warehouse_status", "warehouse_detail"),
    [("In Warehouse", None), ("Picked Up", "In Warehouse | Note: recorded at the branch")],
)
def test_active_inputs_use_first_registration_and_latest_branch_not_creation(
    company, warehouse_status, warehouse_detail
):
    number = company.state.add_portal_order(MERCHANT)
    for status, branch, at, detail in (
        ("Transfer", "A", NOW, "In Warehouse"),
        ("Picked Up", "A", NOW + timedelta(hours=1), "To Be Delivered"),
        (warehouse_status, "B", NOW + timedelta(hours=2), warehouse_detail),
        (warehouse_status, "C", NOW + timedelta(hours=4), warehouse_detail),
        ("Picked Up", "D", NOW + timedelta(hours=5), None),
    ):
        last = company.coordination.add_step(
            number, status, holder=TRANSFER, branch_id=branch, at=at, detail=detail
        )
    company.coordination.set_delivery_branch(number, "E")
    (order,) = active(company).orders
    assert order.first_registered_at == NOW + timedelta(hours=2)
    assert order.delivery_branch_id == "E" and order.current_branch_id == "D"
    assert order.current_step == last and order.last_step_at == NOW + timedelta(hours=5)
    assert order.current_step.holder == TRANSFER


def test_active_inputs_preserve_missing_dates_branches_and_steps(company):
    no_steps = company.state.add_portal_order(MERCHANT)
    no_registration = company.state.add_portal_order(MERCHANT)
    step = company.coordination.add_step(no_registration, "Transfer", holder=TRANSFER, at=NOW)
    orders = {order.company_order_number: order for order in active(company).orders}
    empty = orders[no_steps]
    assert empty.current_step is empty.first_registered_at is empty.last_step_at is None
    assert empty.current_branch_id is empty.delivery_branch_id is None
    transfer = orders[no_registration]
    assert transfer.current_step == step and transfer.first_registered_at is None
    assert transfer.current_branch_id is transfer.delivery_branch_id is None


@pytest.mark.parametrize(
    "statuses, included",
    [
        (["Delivered"], False),
        (["Returned"], False),
        (["Canceled"], False),
        (["Delivered", "Paid"], False),
        (["Returned", "Paid"], False),
        (["Canceled", "Paid"], False),
        (["Paid"], True),
        (["Paid", "Picked Up"], True),
        (["Request Cancel"], True),
        (["In Return"], True),
        # A recorded outcome ends clocks; the parcel going back does not reopen the order
        # (decision table outcomes; real-order replay, 2026-12-01).
        (["Canceled", "In Return"], False),
        (["Delivered & Return"], False),
        (["Cancel Confirmed"], False),
        (["Delivered & Return", "Paid", "In Return"], False),
        (["Request Cancel", "Cancel Confirmed", "In Warehouse"], False),
        (["Canceled", "Delayed"], True),
    ],
)
def test_active_status_is_a_labelled_simulator_assumption(company, statuses, included):
    number = company.state.add_portal_order(MERCHANT)
    for status in statuses:
        company.coordination.add_step(number, status, holder=TRANSFER)
    assert bool(active(company).orders) == included


@pytest.mark.parametrize(
    "steps, included",
    [
        # September shapes: custody is `Picked Up` with a detail.
        ([("Delivered & Return", None), ("Picked Up", "In Return")], False),
        ([("Cancel Confirmed", None), ("Picked Up", "In Warehouse Beirut")], False),
        # A new delivery attempt after a confirmed cancel reopens the order (2 in September).
        ([("Cancel Confirmed", None), ("Picked Up", "To Be Delivered")], True),
    ],
)
def test_a_recorded_outcome_ends_clocks_unless_a_new_attempt_reopens(company, steps, included):
    number = company.state.add_portal_order(MERCHANT)
    for status, detail in steps:
        company.coordination.add_step(number, status, holder=TRANSFER, detail=detail)
    assert bool(active(company).orders) == included


def test_other_merchant_is_absent_from_both_reads_even_if_malformed(company):
    number = company.state.add_portal_order(BETA)
    company.coordination.add_step(number, "Delayed", holder=DRIVER, reason="Private beta words")
    with sqlite3.connect(company.state.path) as con:
        con.execute("UPDATE order_steps SET payload='{}' WHERE number=?", (number,))
    assert delays(company).events == ()
    assert active(company).orders == ()


def test_visibility_barrier_does_not_lose_delay_to_a_later_cursor(company):
    hidden = scenario_c_order(company)
    visible = scenario_c_order(company)
    with sqlite3.connect(company.state.path) as con:
        con.execute(
            "UPDATE orders SET visible_at=? WHERE number=?",
            ((company.state.now() + timedelta(hours=1)).isoformat(), hidden),
        )
    assert delays(company).events == ()
    assert [o.company_order_number for o in active(company).orders] == [visible]
    company.state.advance(3601)
    assert [e.company_order_number for e in delays(company).events] == [hidden, visible]


@pytest.mark.parametrize("kind", ["delays", "active"])
def test_malformed_data_fails_without_returning_a_partial_list(company, kind):
    scenario_c_order(company)
    bad = scenario_c_order(company)
    with sqlite3.connect(company.state.path) as con:
        con.execute("UPDATE order_steps SET payload='{}' WHERE number=?", (bad,))
    result = delays(company) if kind == "delays" else active(company)
    assert result.status == "invalid_company_data"
    assert not (result.events if kind == "delays" else result.orders)


def test_delay_read_refuses_a_step_with_a_forged_sequence(company):
    number = scenario_c_order(company)
    with sqlite3.connect(company.state.path) as con:
        row = con.execute(
            "SELECT payload FROM order_steps WHERE number=? AND sequence=2", (number,)
        ).fetchone()
        payload = json.loads(row[0]) | {"sequence": 77}
        con.execute(
            "UPDATE order_steps SET payload=? WHERE number=? AND sequence=2",
            (json.dumps(payload), number),
        )
    assert delays(company).status == "invalid_company_data"


def test_revoked_access_stays_distinct_from_empty_reads(company):
    scenario_c_order(company)
    ctx = context(company)
    company.accounts.set_permissions("fixture-merchant-actor", (), True)
    assert delays(company, ctx).status == "access_denied"
    assert active(company, ctx).status == "access_denied"


@pytest.mark.parametrize(
    "scenario, expected",
    [("unavailable", "temporarily_unavailable"), ("invalid_data", "invalid_company_data")],
)
def test_failed_company_reads_remain_distinct(company, scenario, expected):
    selected = company.for_scenario(scenario)
    ctx = context(company)
    assert delays(selected, ctx).status == expected
    assert active(selected, ctx).status == expected


def test_new_reads_round_trip_over_http(company, simulator_url):
    scenario_c_order(company)
    client = SimulatorHTTPClient(simulator_url)
    ctx = context(company)
    assert delays(client, ctx).events == delays(company, ctx).events
    assert active(client, ctx).orders == active(company, ctx).orders
    for scenario, status in (
        ("unavailable", "temporarily_unavailable"),
        ("invalid_data", "invalid_company_data"),
    ):
        failed = SimulatorHTTPClient(simulator_url, scenario=scenario)
        assert delays(failed, ctx).status == status
        assert active(failed, ctx).status == status
    unavailable = SimulatorHTTPClient("http://127.0.0.1:9", timeout_seconds=0.5)
    assert delays(unavailable, ctx).status == "temporarily_unavailable"
    assert active(unavailable, ctx).status == "temporarily_unavailable"


@pytest.mark.parametrize("kind", ["delays", "active"])
def test_http_client_refuses_a_forged_merchant_or_fingerprint(company, monkeypatch, kind):
    scenario_c_order(company)
    ctx = context(company)
    result = delays(company, ctx) if kind == "delays" else active(company, ctx)
    client = SimulatorHTTPClient("http://127.0.0.1:9")

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _):
            return json.dumps({"simulated": True, "data": payload}).encode()

    class Opener:
        def open(self, *_, **__):
            return Response()

    monkeypatch.setattr("wasel_runtime.simulator.client.build_opener", lambda *_: Opener())
    for update in ({"merchant_id": BETA}, {"input_fingerprint": "0" * 64}):
        payload = result.model_dump(mode="json") | update
        received = delays(client, ctx) if kind == "delays" else active(client, ctx)
        assert received.status == "invalid_company_data"


def test_result_records_refuse_cross_merchant_duplicates_and_bad_outcomes(company):
    scenario_c_order(company)
    feed = delays(company)
    snapshot = active(company)
    for record, field in ((feed, "events"), (snapshot, "orders")):
        data = record.model_dump(mode="json")
        for update in (
            {field: data[field] * 2},
            {field: [data[field][0] | {"merchant_id": BETA}]},
            {"status": "temporarily_unavailable", "reason": "Unavailable"},
            {"status": "found", "reason": "Bad reason"},
        ):
            with pytest.raises(ValidationError):
                type(record).model_validate(data | update)
    wrong_step = feed.model_dump(mode="json")
    wrong_step["events"][0]["step"]["status"] = "Delivered"
    with pytest.raises(ValidationError):
        DelayEventsResult.model_validate(wrong_step)
    with pytest.raises(ValidationError):
        ActiveCoordinationOrdersResult.model_validate(
            snapshot.model_dump() | {"status": "access_denied", "orders": ()}
        )


def test_settings_staff_contacts_round_trip_to_policy_and_reject_duplicates(simulator_settings):
    settings = load_settings(Path("examples/simulator.toml"))
    policy = FilePolicy(settings).get_policy()
    contact = settings.branch_staff[0]
    assert policy.branch_staff_for(contact.branch_id) == contact.recipient
    assert policy.branch_staff_for("absent") is None and policy.branch_staff_for(None) is None
    assert policy.branch_manager_for(contact.branch_id) != contact.recipient
    for record in (simulator_settings, policy):
        with pytest.raises(ValidationError, match="duplicate branch staff"):
            type(record).model_validate(record.model_dump() | {"branch_staff": [contact, contact]})
    old = CompanyPolicy.model_validate(policy.model_dump(exclude={"branch_staff"}))
    assert old.branch_staff == ()
    old_settings = RuntimeSettings.model_validate(
        simulator_settings.model_dump(exclude={"branch_staff"})
    )
    assert old_settings.branch_staff == ()
