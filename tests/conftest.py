from datetime import UTC, datetime
from uuid import uuid4

import pytest

from wasel_core.domain.accounts import AccountContext, AccountOrderDefaults
from wasel_core.domain.cases import OrderCaseFile, OrderConfirmation
from wasel_core.domain.creation import CompanyOrderCreationRequest
from wasel_core.domain.memory import SubmissionJournal
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.memory.database import SQLiteDatabase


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
