"""Contract tests and an explicitly synthetic, non-durable storage double."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.domain import (
    CanonicalOrderDraft,
    GeoResolution,
    OrderCaseFile,
    OrderCaseKey,
    OrderCaseLoadResult,
    OrderCaseLoadStatus,
    OrderCaseReplacement,
    OrderCaseWriteResult,
    OrderCaseWriteStatus,
    OrderConfirmation,
    OrderSubmission,
    StoredOrderCase,
)
from wasel_core.ports import OrderCaseStoragePort

START = datetime(2026, 10, 26, 9, tzinfo=UTC)


@pytest.fixture
def case():
    order = CanonicalOrderDraft(
        merchant_id="merchant-a",
        created_by="actor-a",
        entry_mode="merchant",
        source_channel="whatsapp",
        customer_name="Example Customer",
        customer_phone="+96170123456",
        original_address="Example area, building A",
        map_link="https://maps.example/place-a",
        order_price="20.1234500",
        currency="USD",
        created_at=START,
        updated_at=START,
    )
    geo = GeoResolution(
        draft_id=order.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(order, country_code="LB"),
        status="unresolved",
        locality="Example area",
        reasons=("missing_mapping",),
        evaluated_at=START,
    )
    confirmation = OrderConfirmation(
        confirmed_by=order.created_by,
        confirmed_at=START,
        order_fingerprint=OrderConfirmation.fingerprint_for(order),
        evidence_reference="synthetic:confirmation",
    )
    submission = OrderSubmission(
        status="unknown",
        submission_reference=uuid4(),
        submitted_order=order,
        submitted_geo_resolution=geo,
        country_context="LB",
        recorded_at=START,
    )
    return OrderCaseFile(
        order=order,
        country_context="LB",
        geo_resolution=geo,
        confirmation=confirmation,
        submission=submission,
        created_at=START,
        updated_at=START,
    )


def changed_case(case, **changes):
    return OrderCaseFile.model_validate(case.model_dump() | changes)


def write_result(case, status="saved", *, request=None, **changes):
    return OrderCaseWriteResult(
        **(
            {
                "key": OrderCaseKey.for_case(case),
                "input_fingerprint": (
                    request.fingerprint()
                    if request
                    else OrderCaseWriteResult.fingerprint_for_create(case)
                ),
                "status": status,
                "stored": (
                    StoredOrderCase(
                        case=case, revision=request.expected_revision + 1 if request else 1
                    )
                    if status == "saved"
                    else None
                ),
                "reason": None if status == "saved" else "Synthetic storage outcome",
            }
            | changes
        )
    )


class SyntheticCaseStore:
    """Test double only: no durable I/O, real atomicity or production recovery."""

    def __init__(self):
        self.rows = {}
        self.unavailable = False
        self.lose_acknowledgment = False

    async def load_case(self, key):
        if self.unavailable:
            return OrderCaseLoadResult(
                key=key, status="temporarily_unavailable", reason="Synthetic unavailability"
            )
        raw = self.rows.get(key.draft_id)
        if raw is None:
            return OrderCaseLoadResult(key=key, status="not_found", reason="No scoped case")
        # Decode before inspection; invalid data is not silently treated as absent.
        try:
            stored = StoredOrderCase.model_validate_json(raw)
        except ValidationError:
            return OrderCaseLoadResult(
                key=key, status="invalid_stored_data", reason="Synthetic invalid stored record"
            )
        if stored.key != key:
            return OrderCaseLoadResult(key=key, status="not_found", reason="No scoped case")
        return OrderCaseLoadResult(key=key, status="found", stored=stored)

    async def create_case(self, case):
        case = OrderCaseFile.model_validate_json(case.model_dump_json())
        if self.unavailable:
            return write_result(case, "temporarily_unavailable")
        if case.draft_id in self.rows:
            return write_result(case, "already_exists")
        result = write_result(case)
        self.rows[case.draft_id] = result.stored.model_dump_json()
        return write_result(case, "unknown") if self.lose_acknowledgment else result

    async def replace_case(self, request):
        request = OrderCaseReplacement.model_validate_json(request.model_dump_json())
        loaded = await self.load_case(request.key)
        if loaded.status != "found":
            return write_result(request.case, loaded.status, request=request)
        if loaded.stored.revision != request.expected_revision:
            return write_result(request.case, "revision_conflict", request=request)
        result = write_result(request.case, request=request)
        self.rows[request.case.draft_id] = result.stored.model_dump_json()
        return (
            write_result(request.case, "unknown", request=request)
            if self.lose_acknowledgment
            else result
        )


def test_saved_snapshot_preserves_exact_values_and_original_request_context(case):
    stored = StoredOrderCase(case=case, revision=7)
    restored = StoredOrderCase.model_validate_json(stored.model_dump_json())
    assert restored.case.model_dump_json() == case.model_dump_json()
    assert str(restored.case.order.order_price) == "20.1234500"
    assert restored.case.confirmation.order_fingerprint == case.confirmation.order_fingerprint
    assert restored.case.submission.model_dump_json() == case.submission.model_dump_json()
    assert restored.key == OrderCaseKey.for_case(case)
    assert restored.case.needs_operations_review
    assert "revision" not in OrderCaseFile.model_fields


@pytest.mark.parametrize("revision", [0, -1, True, False, 1.0, "1", None])
@pytest.mark.parametrize("record", [StoredOrderCase, OrderCaseReplacement])
def test_revision_is_strict_positive_storage_metadata(case, revision, record):
    field = "revision" if record is StoredOrderCase else "expected_revision"
    with pytest.raises(ValidationError):
        record(case=case, **{field: revision})


@pytest.mark.parametrize("merchant", ["", " ", None])
def test_key_requires_usable_merchant_scope(case, merchant):
    with pytest.raises(ValidationError):
        OrderCaseKey(draft_id=case.draft_id, merchant_id=merchant)


@pytest.mark.parametrize("field", ["draft_id", "merchant_id"])
def test_key_requires_both_identity_and_scope(case, field):
    values = OrderCaseKey.for_case(case).model_dump()
    del values[field]
    with pytest.raises(ValidationError):
        OrderCaseKey(**values)


@pytest.mark.parametrize("status", list(OrderCaseLoadStatus))
def test_read_outcomes_roundtrip_and_match_scope(case, status):
    key = OrderCaseKey.for_case(case)
    result = OrderCaseLoadResult(
        key=key,
        status=status,
        stored=StoredOrderCase(case=case, revision=3) if status == "found" else None,
        reason=None if status == "found" else "Synthetic read outcome",
    )
    assert result.matches_key(key)
    assert not result.matches_key(OrderCaseKey(draft_id=uuid4(), merchant_id=key.merchant_id))
    assert not result.matches_key(OrderCaseKey(draft_id=key.draft_id, merchant_id="other"))
    assert OrderCaseLoadResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("status", list(OrderCaseWriteStatus))
def test_write_outcomes_roundtrip_and_reject_wrong_operation(case, status):
    result = write_result(case, status)
    assert OrderCaseWriteResult.model_validate_json(result.model_dump_json()) == result
    assert result.matches_create(case) == (status not in ("not_found", "revision_conflict"))
    replacement = OrderCaseReplacement(case=case, expected_revision=2)
    replacement_result = write_result(case, status, request=replacement)
    assert replacement_result.matches_replacement(replacement) == (status != "already_exists")
    assert not result.matches_replacement(replacement)
    assert not replacement_result.matches_create(case)


@pytest.mark.parametrize("kind", ["read", "write"])
@pytest.mark.parametrize("change", ["missing_payload", "reason_on_success", "wrong_scope"])
def test_success_requires_only_a_matching_scoped_snapshot(case, kind, change):
    values = {
        "key": OrderCaseKey.for_case(case),
        "status": "found" if kind == "read" else "saved",
        "stored": StoredOrderCase(case=case, revision=1),
    }
    record = OrderCaseLoadResult if kind == "read" else OrderCaseWriteResult
    if kind == "write":
        values["input_fingerprint"] = OrderCaseWriteResult.fingerprint_for_create(case)
    if change == "missing_payload":
        values["stored"] = None
    elif change == "reason_on_success":
        values["reason"] = "Unexpected reason"
    else:
        values["key"] = OrderCaseKey(draft_id=case.draft_id, merchant_id="other")
    with pytest.raises(ValidationError):
        record(**values)


@pytest.mark.parametrize("kind", ["read", "write"])
@pytest.mark.parametrize("change", ["missing_reason", "blank_reason", "exposed_case"])
def test_failure_has_safe_reason_field_without_case_or_revision(case, kind, change):
    values = {"key": OrderCaseKey.for_case(case), "status": "not_found", "reason": "Absent"}
    record = OrderCaseLoadResult if kind == "read" else OrderCaseWriteResult
    if kind == "write":
        values["input_fingerprint"] = "a" * 64
    if change == "missing_reason":
        del values["reason"]
    elif change == "blank_reason":
        values["reason"] = "  "
    else:
        values["stored"] = StoredOrderCase(case=case, revision=1)
    with pytest.raises(ValidationError):
        record(**values)


@pytest.mark.parametrize("status", ["saved", "unknown", "revision_conflict"])
def test_write_binding_includes_exact_case_and_expected_revision(case, status):
    request = OrderCaseReplacement(case=case, expected_revision=4)
    result = write_result(case, status, request=request)
    assert result.matches_replacement(request)
    assert not result.matches_replacement(OrderCaseReplacement(case=case, expected_revision=5))
    edited = changed_case(case, updated_at=START + timedelta(seconds=1))
    assert not result.matches_replacement(OrderCaseReplacement(case=edited, expected_revision=4))
    foreign_key = OrderCaseKey(draft_id=case.draft_id, merchant_id="other")
    mismatched = OrderCaseWriteResult.model_validate(
        result.model_dump()
        | {"key": foreign_key, "stored": None, "status": "unknown", "reason": "?"}
    )
    assert not mismatched.matches_replacement(request)


@pytest.mark.parametrize("operation", ["create", "replace"])
@pytest.mark.parametrize("bad_saved", ["wrong_revision", "changed_case"])
def test_copied_fingerprint_does_not_hide_inconsistent_saved_data(case, operation, bad_saved):
    request = (
        OrderCaseReplacement(case=case, expected_revision=4) if operation == "replace" else None
    )
    stored = StoredOrderCase(
        case=changed_case(case, updated_at=START + timedelta(seconds=1))
        if bad_saved == "changed_case"
        else case,
        revision=99 if bad_saved == "wrong_revision" else (5 if request else 1),
    )
    result = write_result(case, request=request, stored=stored)
    assert not (result.matches_replacement(request) if request else result.matches_create(case))


def test_json_roundtrip_keeps_write_fingerprints_and_decimal_representation(case):
    request = OrderCaseReplacement(case=case, expected_revision=1)
    restored = OrderCaseReplacement.model_validate_json(request.model_dump_json())
    assert restored.fingerprint() == request.fingerprint()
    plain = changed_case(case, confirmation=None, submission=None)
    changed_order = CanonicalOrderDraft.model_validate(
        plain.order.model_dump() | {"order_price": "20.123450"}
    )
    # Numerically equal decimals still have different exact stored representation.
    changed = changed_case(plain, order=changed_order)
    assert plain.order.order_price == changed.order.order_price
    assert OrderCaseWriteResult.fingerprint_for_create(
        changed
    ) != OrderCaseWriteResult.fingerprint_for_create(plain)


@pytest.mark.parametrize("fingerprint", ["", "x" * 64, "A" * 64, "a" * 63, None])
def test_write_requires_a_valid_full_input_fingerprint(case, fingerprint):
    with pytest.raises(ValidationError):
        write_result(case, input_fingerprint=fingerprint)


@pytest.mark.parametrize("field", ["history", "conversation", "credentials", "batch_id"])
def test_storage_does_not_expand_the_case_or_retain_unapproved_data(case, field):
    with pytest.raises(ValidationError):
        StoredOrderCase(case=case, revision=1, **{field: "excluded"})


def test_storage_requires_a_complete_valid_case(case):
    values = case.model_dump()
    del values["order"]["customer_phone"]
    with pytest.raises(ValidationError):
        StoredOrderCase(case=values, revision=1)
    values = case.model_dump()
    values["order"]["original_address"] = "Changed without updating geography/confirmation"
    with pytest.raises(ValidationError):
        OrderCaseReplacement(case=values, expected_revision=1)


def test_storage_and_nested_records_are_immutable(case):
    stored = StoredOrderCase(case=case, revision=1)
    for record, field, value in [
        (stored, "revision", 2),
        (stored.case, "company_order_number", "x"),
        (stored.case.order, "merchant_id", "other"),
    ]:
        with pytest.raises(ValidationError, match="frozen"):
            setattr(record, field, value)


def test_synthetic_store_create_read_replace_and_stale_writers(case):
    async def scenario():
        adapter: OrderCaseStoragePort = SyntheticCaseStore()
        created = await adapter.create_case(case)
        assert created.matches_create(case)
        duplicate = await adapter.create_case(case)
        assert duplicate.status == "already_exists" and duplicate.stored is None
        first_reader = await adapter.load_case(OrderCaseKey.for_case(case))
        second_reader = await adapter.load_case(OrderCaseKey.for_case(case))
        edited = changed_case(case, updated_at=START + timedelta(seconds=1))
        request = OrderCaseReplacement(case=edited, expected_revision=first_reader.stored.revision)
        saved = await adapter.replace_case(request)
        assert saved.matches_replacement(request) and saved.stored.revision == 2
        stale = await adapter.replace_case(
            OrderCaseReplacement(case=case, expected_revision=second_reader.stored.revision)
        )
        assert stale.status == "revision_conflict" and stale.stored is None
        loaded = await adapter.load_case(request.key)
        assert loaded.stored.case == edited and loaded.stored.revision == 2
        assert case.updated_at == START

    asyncio.run(scenario())


def test_synthetic_store_does_not_expose_or_overwrite_other_merchants(case):
    async def scenario():
        adapter = SyntheticCaseStore()
        await adapter.create_case(case)
        foreign_order = CanonicalOrderDraft.model_validate(
            case.order.model_dump() | {"merchant_id": "other"}
        )
        foreign_case = changed_case(case, order=foreign_order, confirmation=None, submission=None)
        foreign_key = OrderCaseKey.for_case(foreign_case)
        read = await adapter.load_case(foreign_key)
        assert read.status == "not_found" and read.stored is None
        result = await adapter.replace_case(
            OrderCaseReplacement(case=foreign_case, expected_revision=1)
        )
        assert result.status == "not_found" and result.stored is None
        result = await adapter.create_case(foreign_case)
        assert result.status == "already_exists" and result.stored is None
        assert (await adapter.load_case(OrderCaseKey.for_case(case))).stored.case == case

    asyncio.run(scenario())


@pytest.mark.parametrize("geography", ["missing", "unresolved", "failed"])
def test_synthetic_store_keeps_nonblocking_geography_and_website_cases(case, geography):
    async def scenario():
        website_order = CanonicalOrderDraft.model_validate(
            case.order.model_dump() | {"source_channel": "portal"}
        )
        geo = case.geo_resolution
        if geography == "missing":
            geo = None
        elif geography == "failed":
            geo = GeoResolution.model_validate(
                geo.model_dump() | {"status": "failed", "reasons": ["provider_unavailable"]}
            )
        website = changed_case(
            case,
            order=website_order,
            geo_resolution=geo,
            confirmation=None,
            submission=None,
            company_order_number="synthetic-web-42",
        )
        adapter = SyntheticCaseStore()
        await adapter.create_case(website)
        restored = (await adapter.load_case(OrderCaseKey.for_case(website))).stored.case
        assert restored == website and restored.needs_operations_review
        assert restored.submission is None and restored.confirmation is None

    asyncio.run(scenario())


def test_synthetic_failures_do_not_claim_missing_or_definite_write_failure(case):
    async def scenario():
        adapter = SyntheticCaseStore()
        key = OrderCaseKey.for_case(case)
        assert (
            await adapter.replace_case(OrderCaseReplacement(case=case, expected_revision=1))
        ).status == "not_found"
        adapter.rows[case.draft_id] = '{"invalid":true}'
        assert (await adapter.load_case(key)).status == "invalid_stored_data"
        assert (
            await adapter.replace_case(OrderCaseReplacement(case=case, expected_revision=1))
        ).status == "invalid_stored_data"
        adapter.rows.clear()
        adapter.unavailable = True
        assert (await adapter.create_case(case)).status == "temporarily_unavailable"
        assert not adapter.rows
        adapter.unavailable = False
        adapter.lose_acknowledgment = True
        result = await adapter.create_case(case)
        assert result.status == "unknown" and result.stored is None and result.matches_create(case)
        # Synthetic committed write despite lost acknowledgment; no retry or recovery runs.
        assert (await adapter.load_case(key)).stored.revision == 1
        result = await adapter.replace_case(OrderCaseReplacement(case=case, expected_revision=1))
        assert result.status == "unknown" and result.stored is None
        assert (await adapter.load_case(key)).stored.revision == 2

    asyncio.run(scenario())
