import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from wasel_core.coordination.case_agent.act import details_view
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.cases import OrderConfirmation
from wasel_core.domain.coordination import CoordinationCase
from wasel_core.domain.logistics import CompanyOrderReadRequest, OrderDetails
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime.__main__ import main
from wasel_runtime.simulator.client import SimulatorHTTPClient

MERCHANT = "fixture-merchant"
NOW = datetime(2026, 11, 3, 12, tzinfo=UTC)
CURRENT = {
    "customer_name": "Invented Customer",
    "customer_phone": "03 111222",
    "address": "Invented street 5",
    "order_price": "50",
}


def context(company, sender="fixture-merchant-sender"):
    result = asyncio.run(
        company.resolve_account_context(
            AccountContextRequest(actor_reference=sender, source_channel="whatsapp")
        )
    )
    return result.context


def read(company, number, reader=None):
    request = CompanyOrderReadRequest(company_order_number=number, account_context=context(company))
    return asyncio.run((reader or company).read_order_details(request))


def test_current_and_first_submitted_values_can_differ(company):
    number = company.state.add_portal_order(MERCHANT)
    submitted = CURRENT | {"customer_phone": "03 112222"}
    company.coordination.set_order_details(number, CURRENT, submitted)
    result = read(company, number)
    assert result.status == "found"
    assert result.details.current.customer_phone == "03 111222"
    assert result.details.originally_submitted.customer_phone == "03 112222"
    assert result.details.source_reference == "simulator:order-details"


def test_portal_order_without_a_submission_has_it_empty(company):
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.set_order_details(number, CURRENT)
    assert read(company, number).details.originally_submitted is None


def test_order_created_through_wasel_uses_what_was_submitted(company, creation_request):
    number = asyncio.run(company.create_order(creation_request)).company_order_number
    details = read(company, number).details
    assert details.current == details.originally_submitted
    assert details.current.customer_name == "Fixture Customer"
    assert details.current.address == "Fixture Area Alpha"
    # Owner, 2026-11-25: the amount keeps its currency from what WASEL submitted.
    assert details.current.currency == str(creation_request.order.currency)


def test_handling_instructions_reach_the_order_read_as_submitted(company, creation_request):
    """Intake review finding 3 (2026-12-02): an exchange or no-opening instruction the merchant
    confirmed must reach the details the case agent reads."""
    note = "Exchange the old parcel. Do not allow opening."
    order = creation_request.order.model_copy(update={"special_instructions": note})
    confirmation = creation_request.confirmation.model_copy(
        update={"order_fingerprint": OrderConfirmation.fingerprint_for(order)}
    )
    request = creation_request.model_copy(update={"order": order, "confirmation": confirmation})
    number = asyncio.run(company.create_order(request)).company_order_number
    details = read(company, number).details
    assert details.current.special_instructions == note
    assert details.originally_submitted.special_instructions == note
    assert details_view(details)["now"]["special_instructions"] == note


def test_details_without_instructions_keep_their_earlier_record_and_fingerprint():
    details = OrderDetails.model_validate(CURRENT)
    assert "special_instructions" not in details.model_dump(mode="json")
    assert (
        details.fingerprint() == OrderDetails.model_validate_json(json.dumps(CURRENT)).fingerprint()
    )


def test_a_record_may_carry_a_currency_or_leave_it_out(company):
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.set_order_details(number, CURRENT | {"currency": "USD"}, CURRENT)
    details = read(company, number).details
    assert details.current.currency == "USD"
    assert details.originally_submitted.currency is None


def test_order_with_no_details_reads_as_no_information(company):
    assert read(company, company.state.add_portal_order(MERCHANT)).status == "no_information"
    assert read(company, "SIM-absent").status == "no_information"


def test_other_merchants_order_reads_like_a_missing_one(company):
    theirs = company.state.add_portal_order("fixture-merchant-beta")
    company.coordination.set_order_details(theirs, CURRENT)
    other, missing = read(company, theirs), read(company, "SIM-absent")
    assert other.status == missing.status == "no_information"
    assert other.reason == missing.reason and other.details is None


def test_revoked_access_is_denied(company):
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.set_order_details(number, CURRENT)
    request = CompanyOrderReadRequest(company_order_number=number, account_context=context(company))
    company.accounts.set_permissions("fixture-merchant-actor", (), True)
    result = asyncio.run(company.read_order_details(request))
    assert result.status == "access_denied" and result.details is None


def test_malformed_saved_details_read_as_invalid_company_data(company):
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.set_order_details(number, CURRENT)
    with sqlite3.connect(company.state.path) as con:
        con.execute("UPDATE order_details SET current='{\"customer_name\":1}'")
    assert read(company, number).status == "invalid_company_data"


def test_bad_details_are_refused_when_set(company):
    number = company.state.add_portal_order(MERCHANT)
    with pytest.raises(ValidationError):
        company.coordination.set_order_details(number, {"customer_name": "x"})
    with pytest.raises(ValueError, match="unknown synthetic order"):
        company.coordination.set_order_details("SIM-absent", CURRENT)
    with pytest.raises(ValidationError):
        OrderDetails(customer_name="x", customer_phone=" ", address="y")


def test_http_client_reads_and_failures(company, simulator_url):
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.set_order_details(number, CURRENT)
    client = SimulatorHTTPClient(simulator_url)
    assert read(company, number, client).details.current.customer_phone == "03 111222"
    for scenario, status in (
        ("unavailable", "temporarily_unavailable"),
        ("invalid_data", "invalid_company_data"),
    ):
        selected = SimulatorHTTPClient(simulator_url, scenario=scenario)
        assert read(company, number, selected).status == status
    closed = SimulatorHTTPClient("http://127.0.0.1:9", timeout_seconds=0.5)
    assert read(company, number, closed).status == "temporarily_unavailable"


def test_reset_clears_details(company):
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.set_order_details(number, CURRENT)
    company.state.reset()
    with company.state.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM order_details").fetchone()[0] == 0


def test_admin_command_sets_details(tmp_path, capsys):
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
    assert main(args + ["sim-portal-order", "--merchant", MERCHANT]) == 0
    number = json.loads(capsys.readouterr().out)["company_order_number"]
    fields = ["--number", number, "--name", "A", "--phone", "03 111222", "--address", "B"]
    assert main(args + ["sim-order-details", *fields, "--submitted-phone", "03 112222"]) == 0
    assert main(args + ["sim-order-details", "--number", "x", *fields[2:]]) == 1


def test_cases_for_order_are_scoped_and_include_closed_ones(database):
    store = SQLiteCoordinationStore(database)

    def case(merchant, reference, order="SIM-1"):
        return store.open_case(
            CoordinationCase(
                merchant_id=merchant,
                company_order_number=order,
                trigger="rejected_cancellation",
                trigger_reference=reference,
                opened_at=NOW,
            )
        )[0]

    first = case(MERCHANT, "a")
    store.close_case(MERCHANT, first.case_id, closed_by="m", reason="r", at=NOW)
    # M41 permits a later case after closure, not two open cases on this order.
    second = case(MERCHANT, "b")
    case("fixture-merchant-beta", "c")
    case(MERCHANT, "d", order="SIM-2")
    found = store.cases_for_order(MERCHANT, "SIM-1")
    assert [c.case_id for c in found] == [first.case_id, second.case_id]
    assert not found[0].is_open
    assert store.cases_for_order(MERCHANT, "SIM-absent") == ()
