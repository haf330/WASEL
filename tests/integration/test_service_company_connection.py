"""SV53 company connection in the service (decisions CC4–CC5): coordination reads the pretend
Talabetak through the proposed contract; after five minutes of failed checks one WhatsApp
alert goes to the operations contacts, one note when it is back, nothing in between, and a
restart repeats nothing. Scripted models, invented data, no network."""

from types import SimpleNamespace

import pytest
from test_coordination_records import MERCHANT
from test_investigation_agent import Models
from test_service import Model
from test_service_coordination import company_in, script, staffed

from wasel_core.domain.messaging import MessageRecipient
from wasel_runtime.company_api.client import ContractCompany
from wasel_runtime.company_api.fake import PretendTalabetak, PretendTransport
from wasel_runtime.operations import Operations
from wasel_runtime.operations_page import render
from wasel_runtime.service import Service
from wasel_runtime.settings import CompanyConnectionSettings, ServiceSettings

OPS = MessageRecipient(channel="whatsapp", recipient_reference="synthetic:operations")
DRIVER = {"kind": "person", "reference": "driver-7", "display_name": "Invented Driver"}


@pytest.fixture
def world(tmp_path):
    settings, simulator = company_in(tmp_path / "service")
    options = ServiceSettings(
        coordination_merchants=(MERCHANT,),
        coordination_seconds=0.05,
        company_connection=CompanyConnectionSettings(
            base_url="http://pretend.test", events_seconds=0.001
        ),
    )
    settings = settings.model_copy(update={"service": options, "operations_recipients": (OPS,)})
    clock = simulator.state.now
    pretend = PretendTalabetak(clock=clock)
    pretend.add_contact("C-MER", MERCHANT, "merchant", "fixture-merchant-sender", MERCHANT)
    pretend.add_contact("C-DRV", "driver-7", "parcel_holder", "synthetic:driver-7", MERCHANT)
    w = SimpleNamespace(pretend=pretend, simulator=simulator, models=Models(), n=0)
    script(w.models)

    def build():
        w.service = Service(
            settings,
            endpoint=Model(),
            company=simulator,
            coordinator=lambda store, messaging, firm, policy, clock: w.models.factory(
                store, messaging, firm, staffed(policy), clock
            ),
            company_connection=ContractCompany(
                "http://pretend.test",
                "test-token",
                simulator,
                transport=PretendTransport(pretend),
                clock=clock,
                pause=_no_wait,
            ),
        )
        return w.service

    def delayed():
        w.n += 1
        number = f"ORD-TEST-{w.n}"
        pretend.add_order(
            number,
            MERCHANT,
            details={"customer_name": "C", "customer_phone": "03", "address": "A"},
            delivery_branch_id="delivery",
            merchant_contact_id="C-MER",
            holder_contacts=[{"holder_reference": "driver-7", "contact_id": "C-DRV"}],
        )
        pretend.add_step(number, "Out for Delivery", holder=DRIVER, branch_id="current")
        pretend.add_step(
            number,
            "Delayed",
            holder=DRIVER,
            reason="No Answer لم يرد",
            branch_id="current",
            event="order.delayed",
        )
        return number

    def check():
        w.service._events_due = 0.0
        w.service.coordinate_once()

    w.build, w.delayed = build, delayed
    w.later = lambda minutes: simulator.state.advance(int(minutes * 60))
    w.to_ops = lambda: [m.text for m in w.service.messaging.messages if m.recipient == OPS]
    w.check = check
    build()
    return w


async def _no_wait(seconds):
    return None


def test_the_service_reads_company_updates_through_the_connection(world):
    world.check()  # first connection: from now
    number = world.delayed()
    world.check()
    store = world.service.coordinator.store
    assert len(store.cases_for_order(MERCHANT, number)) == 1
    assert store.feed_cursor(MERCHANT) == "cursor-1"
    assert world.service.health()["company_connection"]["failing_since"] is None


def test_an_outage_alerts_once_after_five_minutes_and_once_when_back(world):
    world.check()
    world.pretend.faults.fail = [503] * 100
    world.check()
    assert world.to_ops() == []  # failing, but not yet for five minutes
    world.later(3)
    world.check()
    assert world.to_ops() == []
    world.later(3)
    world.check()
    (alert,) = world.to_ops()
    assert alert.startswith("WASEL cannot reach the company records since")
    world.later(10)
    world.check()  # still down: nothing more
    world.build()  # a restart remembers the alert was sent
    world.check()
    assert len(world.to_ops()) == 0  # the restarted service's channel saw no new alert
    world.pretend.faults.fail = []
    world.check()
    (back,) = world.to_ops()
    assert back.startswith("WASEL can reach the company records again")
    state = world.service.health()["company_connection"]
    assert state["failing_since"] is None and state["alerted_at"] is None


def test_a_short_outage_alerts_nobody(world):
    world.check()
    world.pretend.faults.fail = [503] * 6
    world.check()
    world.later(2)
    world.pretend.faults.fail = []
    world.check()
    assert world.to_ops() == []


def test_the_operations_page_shows_the_outage(world):
    world.check()
    world.pretend.faults.fail = [503] * 100
    world.check()
    view = Operations(world.service).view()
    assert view["company_connection"]["last_reason"] == "temporarily_unavailable"
    page = render(view, token="t")
    assert "Company records cannot be reached since" in page


def test_without_a_connection_the_service_reads_the_simulator_as_before(tmp_path):
    settings, simulator = company_in(tmp_path / "plain")
    settings = settings.model_copy(
        update={"service": ServiceSettings(coordination_merchants=(MERCHANT,))}
    )
    models = Models()
    script(models)
    service = Service(
        settings,
        endpoint=Model(),
        company=simulator,
        coordinator=lambda store, messaging, firm, policy, clock: models.factory(
            store, messaging, firm, staffed(policy), clock
        ),
    )
    assert service.company_connection is None and service.health()["company_connection"] is None
    service.coordinate_once()
    assert Operations(service).view()["company_connection"] is None


def test_a_missing_credential_stops_the_start(world, monkeypatch, tmp_path):
    settings, simulator = company_in(tmp_path / "nokey")
    options = ServiceSettings(
        coordination_merchants=(MERCHANT,),
        company_connection=CompanyConnectionSettings(base_url="http://pretend.test"),
    )
    monkeypatch.delenv("WASEL_COMPANY_TOKEN", raising=False)
    with pytest.raises(ValueError, match="missing_credentials"):
        Service(
            settings.model_copy(update={"service": options}),
            endpoint=Model(),
            company=simulator,
            coordinator=lambda store, messaging, firm, policy, clock: None,
        )


def test_alert_times_use_the_saved_failing_since(world):
    world.check()
    world.pretend.faults.fail = [503] * 100
    world.check()
    since = world.service.health()["company_connection"]["failing_since"]
    world.later(6)
    world.check()
    assert world.service.health()["company_connection"]["failing_since"] == since
    assert world.service.health()["company_connection"]["alerted_at"] > since
