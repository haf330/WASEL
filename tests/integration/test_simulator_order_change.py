"""Changing a sent order against the simulator (AM1-AM9, assumed rules; T003 open)."""

import asyncio
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.domain.accounts import AccountContext, AccountOrderDefaults
from wasel_core.domain.logistics import CompanyOrderReadRequest, ParcelHolder
from wasel_core.domain.order_change import (
    CompanyOrderChangeLookupRequest,
    CompanyOrderChangeRequest,
    OpenOrdersRequest,
    OrderChange,
)
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.state import SimulatorState

DRIVER = ParcelHolder(kind="person", reference="synthetic:driver", display_name="Driver")


def run(awaitable):
    return asyncio.run(awaitable)


def created(company, creation_request):
    return run(company.create_order(creation_request)).company_order_number


def change_request(creation_request, number, **values):
    context = creation_request.account_context
    return CompanyOrderChangeRequest(
        company_order_number=number,
        account_context=context,
        change=OrderChange(**values),
        change_reference=uuid4(),
        confirmed_by=context.actor_id,
        confirmed_at=datetime.now(UTC),
    )


def lookup(request):
    return CompanyOrderChangeLookupRequest(
        change_request=request, account_context=request.account_context
    )


def open_orders(company, context):
    result = run(company.list_open_orders(OpenOrdersRequest(account_context=context)))
    assert result.status == "found"
    return {order.company_order_number: order for order in result.orders}


def beta_context():
    return AccountContext(
        actor_id="fixture-merchant-beta-actor",
        merchant_id="fixture-merchant-beta",
        merchant_name="Fixture Beta Shop",
        entry_mode="merchant",
        defaults=AccountOrderDefaults(),
        checked_at=datetime.now(UTC),
    )


def test_change_while_new_order_updates_the_order(company, creation_request):
    number = created(company, creation_request)
    listed = open_orders(company, creation_request.account_context)[number]
    assert listed.original_status == "New Order"  # assumed: no steps yet counts as New Order
    assert listed.details.address == "Fixture Area Alpha"
    assert listed.details.order_price == Decimal("12.30") and listed.details.currency == "USD"
    assert listed.details.parcel_count == 1

    request = change_request(
        creation_request, number, address="Achrafieh, Sassine street", order_price=Decimal("30")
    )
    result = run(company.change_order(request))
    assert result.matches_request(request) and result.status == "changed"
    assert result.order.address == "Achrafieh, Sassine street"
    assert result.order.order_price == Decimal("30")
    assert result.order.customer_name == "Fixture Customer"  # unchanged details stay

    after = open_orders(company, creation_request.account_context)[number]
    assert after.details == result.order
    details = run(
        company.read_order_details(
            CompanyOrderReadRequest(
                company_order_number=number, account_context=creation_request.account_context
            )
        )
    ).details
    assert details.current.address == "Achrafieh, Sassine street"
    assert details.originally_submitted.address == "Fixture Area Alpha"
    assert run(company.lookup_change(lookup(request))).status == "applied"


def test_second_change_builds_on_the_first(company, creation_request):
    number = created(company, creation_request)
    run(company.change_order(change_request(creation_request, number, address="Hamra")))
    second = run(
        company.change_order(change_request(creation_request, number, customer_phone="03 123 456"))
    )
    assert second.order.address == "Hamra" and second.order.customer_phone == "03 123 456"
    details = run(
        company.read_order_details(
            CompanyOrderReadRequest(
                company_order_number=number, account_context=creation_request.account_context
            )
        )
    ).details
    assert details.originally_submitted.address == "Fixture Area Alpha"
    assert details.current.customer_phone == "03 123 456"


def test_repeat_applies_once_and_a_reused_reference_is_refused(company, creation_request):
    number = created(company, creation_request)
    request = change_request(creation_request, number, parcel_count=3)
    first = run(company.change_order(request))
    again = run(company.change_order(request))
    assert again == first
    with company.state.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM order_changes").fetchone()[0] == 1
    reused = CompanyOrderChangeRequest.model_validate(
        request.model_dump() | {"change": {"parcel_count": 2}}
    )
    refused = run(company.change_order(reused))
    assert refused.status == "rejected" and refused.rejection_kind == "invalid_input"
    assert refused.issues[0].code == "synthetic_reference_conflict"
    assert run(company.lookup_change(lookup(reused))).status == "inconclusive"


@pytest.mark.parametrize("status", ["In Warehouse", "Picked Up", "Delayed"])
def test_any_later_status_is_not_allowed(company, creation_request, status):
    number = created(company, creation_request)
    company.coordination.add_step(number, "New Order", holder=DRIVER)
    company.coordination.add_step(number, status, holder=DRIVER)
    request = change_request(creation_request, number, address="Hamra")
    result = run(company.change_order(request))
    assert result.status == "not_allowed" and result.original_status == status
    assert open_orders(company, creation_request.account_context)[number].details.address == (
        "Fixture Area Alpha"
    )
    assert run(company.lookup_change(lookup(request))).status == "not_applied"


def test_explicit_new_order_step_still_allows_a_change(company, creation_request):
    number = created(company, creation_request)
    company.coordination.add_step(number, "New Order", holder=DRIVER)
    result = run(company.change_order(change_request(creation_request, number, address="Hamra")))
    assert result.status == "changed"


def test_another_merchants_order_reveals_nothing(company, creation_request):
    number = created(company, creation_request)
    context = beta_context()
    request = CompanyOrderChangeRequest(
        company_order_number=number,
        account_context=context,
        change=OrderChange(address="Hamra"),
        change_reference=uuid4(),
        confirmed_by=context.actor_id,
        confirmed_at=datetime.now(UTC),
    )
    result = run(company.change_order(request))
    assert result.status == "rejected" and result.rejection_kind == "access_denied"
    assert not result.issues and result.order is None and result.original_status is None
    assert number not in open_orders(company, context)
    assert open_orders(company, creation_request.account_context)[number].details.address == (
        "Fixture Area Alpha"
    )


def test_current_permissions_are_checked(company, creation_request):
    number = created(company, creation_request)
    company.accounts.set_permissions("fixture-merchant-actor", (), False)
    request = change_request(creation_request, number, address="Hamra")
    assert run(company.change_order(request)).rejection_kind == "access_denied"
    assert run(company.lookup_change(lookup(request))).status == "access_denied"
    denied = run(
        company.list_open_orders(
            OpenOrdersRequest(account_context=creation_request.account_context)
        )
    )
    assert denied.status == "access_denied" and not denied.orders


@pytest.mark.parametrize(
    "scenario,status,found",
    [
        ("change_rejected", "rejected", "not_applied"),
        ("change_failed", "failed", "not_applied"),
        ("change_lost_reply", "unknown", "applied"),
        ("unavailable", "unknown", "inconclusive"),
    ],
)
def test_change_outcomes_and_lookup(company, creation_request, scenario, status, found):
    number = created(company, creation_request)
    request = change_request(creation_request, number, address="Hamra")
    result = run(company.for_scenario(scenario).change_order(request))
    assert result.matches_request(request) and result.status == status
    if status == "rejected":
        assert result.rejection_kind == "invalid_input" and result.issues
    assert run(company.lookup_change(lookup(request))).status == found
    address = open_orders(company, creation_request.account_context)[number].details.address
    assert address == ("Hamra" if found == "applied" else "Fixture Area Alpha")


def test_unavailable_company_reads_say_so(company, creation_request):
    created(company, creation_request)
    unavailable = company.for_scenario("unavailable")
    context = creation_request.account_context
    listed = run(unavailable.list_open_orders(OpenOrdersRequest(account_context=context)))
    assert listed.status == "temporarily_unavailable" and not listed.orders
    request = change_request(creation_request, "SIM-x", address="Hamra")
    assert run(unavailable.lookup_change(lookup(request))).status == "temporarily_unavailable"


def test_finished_orders_are_not_listed_and_portal_orders_have_no_details(
    company, creation_request
):
    number = created(company, creation_request)
    company.coordination.add_step(number, "New Order", holder=DRIVER)
    company.coordination.add_step(number, "Delivered", holder=DRIVER)
    portal = company.state.add_portal_order("fixture-merchant")
    listed = open_orders(company, creation_request.account_context)
    assert number not in listed
    assert listed[portal].details is None and listed[portal].original_status == "New Order"
    refused = run(company.change_order(change_request(creation_request, portal, address="Hamra")))
    assert refused.status == "rejected" and refused.rejection_kind == "invalid_input"


def test_change_records_reject_empty_or_impossible_values():
    with pytest.raises(ValidationError):
        OrderChange()
    with pytest.raises(ValidationError):
        OrderChange(parcel_count=0)  # at least one parcel stays (AM4)
    with pytest.raises(ValidationError):
        OrderChange(order_price=Decimal("-1"))


def test_change_must_be_confirmed_by_the_acting_account(creation_request):
    with pytest.raises(ValidationError):
        CompanyOrderChangeRequest(
            company_order_number="SIM-1",
            account_context=creation_request.account_context,
            change=OrderChange(address="Hamra"),
            change_reference=uuid4(),
            confirmed_by="someone-else",
            confirmed_at=datetime.now(UTC),
        )


def test_reset_clears_changes(company, creation_request):
    number = created(company, creation_request)
    run(company.change_order(change_request(creation_request, number, address="Hamra")))
    company.state.reset()
    with company.state.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM order_changes").fetchone()[0] == 0


def test_v4_simulator_upgrades_to_keep_changes(tmp_path):
    path = tmp_path / "company.sqlite3"
    SimulatorState.initialize(path)
    number = SimulatorState(path).add_portal_order("fixture-merchant")
    with sqlite3.connect(path) as con:
        con.execute("DROP TABLE order_changes")
        con.execute("PRAGMA user_version=4")
    SimulatorState(path)
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 5
        assert con.execute("SELECT COUNT(*) FROM order_changes").fetchone()[0] == 0
        assert con.execute("SELECT number FROM orders").fetchone() == (number,)


def test_http_client_carries_change_list_and_lookup(company, creation_request, simulator_url):
    number = created(company, creation_request)
    client = SimulatorHTTPClient(simulator_url)
    context = creation_request.account_context
    listed = run(client.list_open_orders(OpenOrdersRequest(account_context=context)))
    assert listed.status == "found" and listed.orders[0].company_order_number == number
    request = change_request(creation_request, number, customer_name="Ahmad")
    changed = run(client.change_order(request))
    assert changed.status == "changed" and changed.order.customer_name == "Ahmad"
    assert run(client.lookup_change(lookup(request))).status == "applied"


def test_http_lost_reply_is_unknown_then_found_by_lookup(company, creation_request, simulator_url):
    number = created(company, creation_request)
    request = change_request(creation_request, number, address="Hamra")
    lost = SimulatorHTTPClient(simulator_url, scenario="change_lost_reply")
    result = run(lost.change_order(request))
    assert result.status == "unknown" and result.matches_request(request)
    assert run(SimulatorHTTPClient(simulator_url).lookup_change(lookup(request))).status == (
        "applied"
    )
