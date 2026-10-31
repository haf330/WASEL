from datetime import UTC, datetime
from uuid import uuid4

import pytest

from wasel_core.domain.accounts import AccountContext, AccountOrderDefaults
from wasel_core.domain.cases import OrderCaseFile, OrderConfirmation
from wasel_core.domain.creation import CompanyOrderCreationRequest
from wasel_core.domain.memory import SubmissionJournal
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.memory.database import SQLiteDatabase


@pytest.fixture(autouse=True)
def immediate_model_retries(monkeypatch):
    """Keep the retry path but skip real waiting; one test checks the configured pauses."""
    from wasel_runtime.geography.openrouter import OpenRouterModel

    monkeypatch.setattr(OpenRouterModel, "retry_delays", (0.0,))


@pytest.fixture
def sample_order():
    return CanonicalOrderDraft(
        merchant_id="fixture-merchant",
        created_by="fixture-merchant-actor",
        entry_mode="merchant",
        source_channel="whatsapp",
        customer_name="Fixture Customer",
        customer_phone="+12025550123",
        original_address="Fixture Area Alpha",
        order_price="12.30",
        currency="USD",
    )


@pytest.fixture
def sample_case(sample_order):
    return OrderCaseFile(order=sample_order, country_context="LB")


@pytest.fixture
def creation_request(sample_order):
    now = datetime.now(UTC)
    return CompanyOrderCreationRequest(
        order=sample_order,
        account_context=AccountContext(
            actor_id=sample_order.created_by,
            merchant_id=sample_order.merchant_id,
            merchant_name="Fixture Shop",
            entry_mode="merchant",
            defaults=AccountOrderDefaults(),
            checked_at=now,
        ),
        confirmation=OrderConfirmation(
            confirmed_by=sample_order.created_by,
            confirmed_at=now,
            order_fingerprint=OrderConfirmation.fingerprint_for(sample_order),
            evidence_reference="synthetic:confirmation",
        ),
        submission_reference=uuid4(),
        country_context="LB",
    )


@pytest.fixture
def submission_journal(creation_request):
    return SubmissionJournal(
        request=creation_request,
        adapter_reference="synthetic:v1",
        translated_parameters_json=creation_request.model_dump_json(),
        recorded_at=datetime.now(UTC),
    )


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "memory.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    return SQLiteDatabase(path, dataset="synthetic")


@pytest.fixture
def simulator_settings(tmp_path):
    from pathlib import Path

    from wasel_runtime.settings import RuntimeSettings, load_settings

    settings = load_settings(Path("examples/simulator.toml"))
    return RuntimeSettings.model_validate(
        settings.model_dump()
        | {
            "application_database": tmp_path / "application.sqlite3",
            "simulator_database": tmp_path / "company.sqlite3",
            "port": 0,
        }
    )


@pytest.fixture
def company(simulator_settings):
    from wasel_runtime.simulator.company import SimulatedCompany
    from wasel_runtime.simulator.state import SimulatorState

    SimulatorState.initialize(simulator_settings.simulator_database)
    return SimulatedCompany(simulator_settings)


@pytest.fixture
def simulator_url(company, simulator_settings):
    from threading import Thread

    from wasel_runtime.simulator.http import make_server

    server = make_server(simulator_settings)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
