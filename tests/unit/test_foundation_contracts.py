import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.domain.exceptions import ExceptionCase
from wasel_core.domain.intake import BatchOrderInput
from wasel_core.domain.logistics import CompanyParcelCustodyResult, ParcelCustody, ParcelHolder
from wasel_core.domain.messaging import MessageSendResult, TextMessage
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_runtime.settings import FilePolicy, load_settings


def order(**changes):
    return CanonicalOrderDraft.model_validate(
        {
            "merchant_id": "fixture-merchant",
            "created_by": "fixture-merchant-actor",
            "entry_mode": "merchant",
            "source_channel": "whatsapp",
            "customer_name": "Fixture Customer",
            "customer_phone": "+12025550123",
            "original_address": "Fixture Area Alpha",
            "order_price": "12.30",
            "currency": "USD",
            **changes,
        }
    )


def test_batch_preserves_order_and_allows_equal_business_details():
    first, second = order(), order()
    batch = BatchOrderInput(orders=(first, second))
    assert batch.orders == (first, second)
    assert BatchOrderInput.model_validate_json(batch.model_dump_json()) == batch


@pytest.mark.parametrize(
    "changes",
    [
        {"merchant_id": "other"},
        {"created_by": "other"},
        {"source_channel": "portal"},
        {"entry_mode": "data_entry"},
    ],
)
def test_batch_rejects_cross_scope(changes):
    with pytest.raises(ValidationError):
        BatchOrderInput(orders=(order(), order(**changes)))


@pytest.mark.parametrize("size", [0, 11])
def test_batch_limits(size):
    with pytest.raises(ValidationError):
        BatchOrderInput(orders=tuple(order() for _ in range(size)))


def test_batch_rejects_duplicate_identity():
    one = order()
    with pytest.raises(ValidationError):
        BatchOrderInput(orders=(one, one))


def test_custody_unknown_and_multiple_parcels():
    now = datetime.now(UTC)
    unknown = ParcelCustody(
        holder=ParcelHolder(kind="unknown"),
        observed_at=now,
        source_reference="fixture:evidence",
        parcel_reference="p1",
    )
    result = CompanyParcelCustodyResult(
        company_order_number="fake-1",
        input_fingerprint="a" * 64,
        evaluated_at=now,
        status="found",
        observations=(unknown,),
    )
    assert result.observations[0].holder.reference is None
    with pytest.raises(ValidationError):
        CompanyParcelCustodyResult(**{**result.model_dump(), "observations": (unknown, unknown)})
    with pytest.raises(ValidationError):
        CompanyParcelCustodyResult(
            **{**result.model_dump(), "status": "access_denied", "reason": "denied"}
        )
    with pytest.raises(ValidationError):
        ParcelHolder(kind="unknown", reference="invented")


def test_exception_closure_and_separate_ids():
    now = datetime.now(UTC)
    data = dict(merchant_id="m", company_order_number="fake-1", problem="fixture", created_at=now)
    assert ExceptionCase(**data).exception_id != ExceptionCase(**data).exception_id
    with pytest.raises(ValidationError):
        ExceptionCase(**data, closed_by="actor")
    with pytest.raises(ValidationError):
        ExceptionCase(
            **data, closed_by="actor", closed_at=now - timedelta(seconds=1), closure_reason="fixed"
        )


def test_recorded_send_is_accepted_not_delivered():
    request = TextMessage(
        message_reference=uuid4(),
        recipient={"channel": "whatsapp", "recipient_reference": "fixture:recipient"},
        text="Synthetic message",
    )
    adapter = RecordingMessagingAdapter()
    result = asyncio.run(adapter.send_text(request))
    assert result.status == "accepted" and result.matches_request(request)
    assert adapter.messages == [request]
    with pytest.raises(ValidationError):
        MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status="delivered",
            recorded_at=datetime.now(UTC),
        )


def test_example_settings_snapshot():
    settings = load_settings(Path("examples/simulator.toml"))
    settings.require_simulator()
    policy = FilePolicy(settings).get_policy()
    assert policy.simulated and policy.defaults.currency == "USD"
    assert policy.interpret_status("unrecognized") == "unknown"
    assert settings.retention.cases_days is None


@pytest.mark.parametrize("addition", ["\nunknown_setting = 1\n", "\nreal_data_enabled = true\n"])
def test_settings_reject_unknown_and_real_data(tmp_path, addition):
    source = Path("examples/simulator.toml").read_text()
    source = source.replace("[defaults]", addition + "\n[defaults]")
    source = source.replace("real_data_enabled = false", "")
    for name in ("accounts", "scenarios", "geography"):
        (tmp_path / f"{name}.json").write_text(Path(f"examples/{name}.json").read_text())
    path = tmp_path / "settings.toml"
    path.write_text(source)
    with pytest.raises(ValidationError):
        load_settings(path)


def test_logistics_request_binding_and_utc():
    from wasel_core.domain.accounts import AccountContext, AccountOrderDefaults
    from wasel_core.domain.logistics import CompanyOrderReadRequest, CompanyOrderStatusResult

    now = datetime.now(UTC)
    context = AccountContext(
        actor_id="a",
        merchant_id="m",
        merchant_name="fixture",
        entry_mode="merchant",
        defaults=AccountOrderDefaults(),
        checked_at=now,
    )
    request = CompanyOrderReadRequest(company_order_number="fake-1", account_context=context)
    report = CompanyOrderStatusResult(
        company_order_number="fake-1",
        input_fingerprint=request.fingerprint(),
        evaluated_at=now,
        status="no_information",
        reason="none",
    )
    assert report.matches_request(request)
    changed = CompanyOrderReadRequest(company_order_number="fake-2", account_context=context)
    assert not report.matches_request(changed)
    with pytest.raises(ValidationError):
        CompanyOrderStatusResult(
            company_order_number="fake-1",
            input_fingerprint=request.fingerprint(),
            evaluated_at=now.replace(tzinfo=None),
            status="no_information",
            reason="none",
        )


def test_memory_records_reject_unattributed_raw_audit_content():
    from wasel_core.domain.memory import AuditEntry, Conversation

    with pytest.raises(ValidationError):
        AuditEntry(
            merchant_id="m",
            actor_reference="a",
            action="raw message text",
            subject_reference="ref",
            outcome="saved",
        )
    with pytest.raises(ValidationError):
        AuditEntry(
            merchant_id="m",
            actor_reference="a",
            action="saved",
            subject_reference="ref",
            outcome="ok",
            payload={"text": "must not be stored here"},
        )
    now = datetime.now(UTC)
    with pytest.raises(ValidationError):
        Conversation(
            merchant_id="m",
            actor_reference="a",
            channel="whatsapp",
            operation="intake",
            opened_at=now,
            closed_at=now - timedelta(seconds=1),
        )


def test_real_connection_has_no_fallback():
    settings = load_settings(Path("examples/simulator.toml"))
    from wasel_runtime.settings import RuntimeSettings

    real = RuntimeSettings.model_validate(settings.model_dump() | {"mode": "real"})
    with pytest.raises(ValueError, match="no simulator fallback"):
        real.require_simulator()
