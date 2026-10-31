from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from wasel_core.domain import CanonicalOrderDraft


@pytest.fixture
def order_data():
    return {
        "merchant_id": "00127",
        "created_by": "merchant-account-127",
        "entry_mode": "merchant",
        "source_channel": "whatsapp",
        "customer_name": "  Maya  حسن  ",
        "customer_phone": "+96170123456",
        "original_address": "Hamra, near pharmacy, building A, floor 2",
        "order_price": "20.1234500",
        "currency": "USD",
    }


def test_complete_order_preserves_price_address_and_name_spacing(order_data):
    draft = CanonicalOrderDraft.model_validate(order_data)
    assert draft.customer_name == "Maya  حسن"
    assert draft.merchant_id == "00127"
    assert str(draft.order_price) == "20.1234500"
    assert draft.original_address == order_data["original_address"]
    assert draft.parcel_count == 1
    assert draft.created_at.tzinfo == UTC
    assert draft.updated_at >= draft.created_at
    assert draft.draft_id != CanonicalOrderDraft.model_validate(order_data).draft_id


@pytest.mark.parametrize("service", ["normal", "bulky_heavy", "unknown"])
def test_explicit_parcel_service_roundtrip_without_manufactured_weight(order_data, service):
    draft = CanonicalOrderDraft.model_validate(order_data | {"parcel_service": service})
    restored = CanonicalOrderDraft.model_validate_json(draft.model_dump_json())
    assert restored.parcel_service == service and restored.weight_kg is None
    assert restored.model_dump(mode="json")["parcel_service"] == service


@pytest.mark.parametrize("service", ["1X", "bulky", "over 10 kg", True, 10])
def test_unrecognized_parcel_service_rejected(order_data, service):
    with pytest.raises(ValidationError):
        CanonicalOrderDraft.model_validate(order_data | {"parcel_service": service})


def test_weight_only_legacy_shape_and_confirmation_fingerprint_preserved(order_data):
    import hashlib
    import json

    from wasel_core.domain.cases import OrderConfirmation, _business_fields
    from wasel_core.domain.geo import GeoResolution
    from wasel_core.domain.order_checking import OrderCheckRequest

    draft = CanonicalOrderDraft.model_validate(order_data | {"weight_kg": "12.500"})
    assert draft.parcel_service is None and draft.weight_kg == Decimal("12.500")
    assert "parcel_service" not in draft.model_dump(mode="json")
    restored = CanonicalOrderDraft.model_validate_json(draft.model_dump_json())
    assert restored == draft
    old_payload = {
        "version": 1,
        "draft_id": str(draft.draft_id),
        "merchant_id": draft.merchant_id,
        "details": draft.model_dump(mode="json", include=_business_fields - {"parcel_service"}),
    }
    digest = hashlib.sha256(
        json.dumps(old_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert OrderConfirmation.fingerprint_for(draft) == digest
    old_geo = {
        "version": 1,
        "original_address": draft.original_address,
        "clarified_address": draft.clarified_address,
        "map_link": None,
        "country_code": "LB",
    }
    assert (
        GeoResolution.fingerprint_for(draft, country_code="LB")
        == hashlib.sha256(
            json.dumps(old_geo, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    # Nested serialization is what checking, validation and saved journals hash.
    from wasel_core.domain.accounts import AccountContext, AccountOrderDefaults

    request = OrderCheckRequest(
        order=draft,
        country_context="LB",
        account_context=AccountContext(
            actor_id=draft.created_by,
            merchant_id=draft.merchant_id,
            merchant_name="Fixture shop",
            entry_mode=draft.entry_mode,
            defaults=AccountOrderDefaults(),
            checked_at=draft.created_at,
        ),
    )
    assert "parcel_service" not in request.model_dump_json()
    assert (
        OrderCheckRequest.model_validate_json(request.model_dump_json()).fingerprint()
        == request.fingerprint()
    )


@pytest.mark.parametrize(
    "field",
    [
        "merchant_id",
        "created_by",
        "entry_mode",
        "source_channel",
        "customer_name",
        "customer_phone",
        "original_address",
        "order_price",
    ],
)
def test_required_fields_cannot_be_omitted(order_data, field):
    del order_data[field]
    with pytest.raises(ValidationError) as error:
        CanonicalOrderDraft.model_validate(order_data)
    assert (field,) in [issue["loc"] for issue in error.value.errors()]


@pytest.mark.parametrize(
    "changes",
    [
        {"order_price": "-1"},
        {"order_price": "NaN"},
        {"order_price": "Infinity"},
        {"order_price": 20.1},
        {"order_price": True},
        {"currency": "EUR"},
        {"parcel_count": 0},
        {"parcel_count": -1},
        {"parcel_count": 1.5},
        {"parcel_count": True},
        {"parcel_count": "2"},
        {"customer_name": "  "},
        {"customer_name": "١٢٣"},
        {"original_address": "  "},
        {"merchant_id": 127},
        {"created_by": " "},
        {"weight_kg": "0"},
        {"weight_kg": "-2"},
        {"weight_kg": "NaN"},
        {"fragile": "yes"},
        {"source_references": [" "]},
        {"map_link": "javascript:alert(1)"},
        {"clarified_address": " "},
    ],
)
def test_invalid_field_values_are_rejected(order_data, changes):
    with pytest.raises(ValidationError):
        CanonicalOrderDraft.model_validate(order_data | changes)


def test_zero_price_does_not_require_currency(order_data):
    draft = CanonicalOrderDraft.model_validate(order_data | {"order_price": "0", "currency": None})
    assert draft.order_price == 0
    assert draft.currency is None


def test_nonzero_price_requires_known_currency(order_data):
    order_data.pop("currency")
    with pytest.raises(ValidationError, match="requires explicit or known default currency"):
        CanonicalOrderDraft.model_validate(order_data)
    draft = CanonicalOrderDraft.model_validate(order_data, context={"default_currency": "LBP"})
    assert draft.currency == "LBP"
    explicit = CanonicalOrderDraft.model_validate(
        order_data | {"currency": "USD"}, context={"default_currency": "LBP"}
    )
    assert explicit.currency == "USD"


@pytest.mark.parametrize(
    ("phone", "context", "expected"),
    [
        ("70 123 456", {"phone_region": "LB"}, "+96170123456"),
        ("00961 70 123 456", {}, "+96170123456"),
        ("+44 (20) 8366-1177", {}, "+442083661177"),
        ("020 8366 1177", {"phone_region": "GB"}, "+442083661177"),
    ],
)
def test_phone_normalization_is_country_aware(order_data, phone, context, expected):
    draft = CanonicalOrderDraft.model_validate(
        order_data | {"customer_phone": phone}, context=context
    )
    assert draft.customer_phone == expected


@pytest.mark.parametrize("phone", ["123", "not a phone", "+96170123456 or +442083661177"])
def test_valid_alternative_does_not_rescue_invalid_primary(order_data, phone):
    with pytest.raises(ValidationError) as error:
        CanonicalOrderDraft.model_validate(
            order_data
            | {
                "customer_phone": phone,
                "alternative_phone": "+442083661177",
            }
        )
    assert ("customer_phone",) in [issue["loc"] for issue in error.value.errors()]


def test_national_phone_requires_country_context(order_data):
    with pytest.raises(ValidationError, match="known phone_region"):
        CanonicalOrderDraft.model_validate(order_data | {"customer_phone": "70123456"})


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
@pytest.mark.parametrize(
    "phone",
    ["254712345678", "8801712345678", "212612345678", "447400123456", "251911234567"],
)
def test_bare_foreign_phone_normalizes_without_changing_input(order_data, field, phone):
    raw = order_data | {field: phone}
    draft = CanonicalOrderDraft.model_validate(raw, context={"phone_region": "LB"})
    assert getattr(draft, field) == "+" + phone
    assert raw[field] == phone
    assert CanonicalOrderDraft.model_validate(draft.model_dump()) == draft


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
@pytest.mark.parametrize("phone", ["442083661177", "447400123456"])
def test_bare_foreign_phone_rejects_distinct_valid_interpretations(order_data, field, phone):
    # DE national interpretation and explicit +44 are both valid, different numbers.
    with pytest.raises(ValidationError, match="ambiguous.*explicit international prefix"):
        CanonicalOrderDraft.model_validate(
            order_data | {field: phone}, context={"phone_region": "DE"}
        )


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
@pytest.mark.parametrize("prefix", ["+", "00"])
def test_bare_foreign_phone_explicit_prefix_disambiguates(order_data, field, prefix):
    draft = CanonicalOrderDraft.model_validate(
        order_data | {field: prefix + "447400123456"}, context={"phone_region": "DE"}
    )
    assert getattr(draft, field) == "+447400123456"


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
@pytest.mark.parametrize(
    "phone,region,expected",
    [
        ("70 123 456", "LB", "+96170123456"),
        ("01 234 567", "LB", "+9611234567"),
        ("96170123456", "LB", "+96170123456"),
        ("2125550123", "US", "+12125550123"),
        ("4930123456", "DE", "+4930123456"),
        ("020 8366 1177", "GB", "+442083661177"),
    ],
)
def test_bare_foreign_phone_preserves_national_and_identical_interpretations(
    order_data, field, phone, region, expected
):
    draft = CanonicalOrderDraft.model_validate(
        order_data | {field: phone}, context={"phone_region": region}
    )
    assert getattr(draft, field) == expected


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
@pytest.mark.parametrize(
    "phone", ["2540712345678", "4402083661177", "999712345678", "2547123", "2547123456789999"]
)
def test_bare_foreign_phone_does_not_repair_or_accept_invalid_digits(order_data, field, phone):
    with pytest.raises(ValidationError):
        CanonicalOrderDraft.model_validate(
            order_data | {field: phone}, context={"phone_region": "LB"}
        )


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
def test_bare_foreign_phone_still_requires_known_supported_region(order_data, field):
    raw = order_data | {field: "254712345678"}
    with pytest.raises(ValidationError, match="known phone_region"):
        CanonicalOrderDraft.model_validate(raw)
    with pytest.raises(ValidationError, match="supported uppercase country code"):
        CanonicalOrderDraft.model_validate(raw, context={"phone_region": "ZZ"})


def test_multiple_field_errors_are_returned_together(order_data):
    with pytest.raises(ValidationError) as error:
        CanonicalOrderDraft.model_validate(
            order_data
            | {
                "customer_name": " ",
                "order_price": "-1",
                "parcel_count": 0,
            }
        )
    assert {issue["loc"] for issue in error.value.errors()} >= {
        ("customer_name",),
        ("order_price",),
        ("parcel_count",),
    }


def test_staff_entry_and_optional_details_round_trip(order_data):
    draft = CanonicalOrderDraft.model_validate(
        order_data
        | {
            "created_by": "staff-42",
            "entry_mode": "data_entry",
            "source_channel": "warehouse_entry",
            "parcel_count": 2,
            "parcel_description": "Two boxes",
            "weight_kg": "2.75",
            "fragile": True,
            "preferred_delivery_date": "2026-11-01",
            "preferred_time_window": "after 2 pm",
            "map_link": "https://maps.example/location",
            "source_references": ["request-42", "message-13"],
            "alternative_phone": "+442083661177",
            "clarified_address": "Hamra, building A, floor 2",
        }
    )
    restored = CanonicalOrderDraft.model_validate_json(draft.model_dump_json())
    assert restored == draft
    assert restored.parcel_count == 2
    assert restored.weight_kg == Decimal("2.75")


def test_timestamps_require_timezones_and_normalize_to_utc(order_data):
    start = datetime(2026, 10, 22, 12, tzinfo=timezone(timedelta(hours=3)))
    draft = CanonicalOrderDraft.model_validate(
        order_data
        | {
            "created_at": start,
            "updated_at": start,
        }
    )
    assert draft.created_at == datetime(2026, 10, 22, 9, tzinfo=UTC)
    assert draft.created_at.tzinfo == UTC
    with pytest.raises(ValidationError):
        CanonicalOrderDraft.model_validate(order_data | {"created_at": start.replace(tzinfo=None)})
    with pytest.raises(ValidationError, match="cannot precede"):
        CanonicalOrderDraft.model_validate(
            order_data
            | {
                "created_at": start,
                "updated_at": start - timedelta(seconds=1),
            }
        )


def test_snapshot_cannot_be_mutated_without_validation(order_data):
    draft = CanonicalOrderDraft.model_validate(order_data)
    with pytest.raises(ValidationError, match="frozen"):
        draft.order_price = Decimal("-1")


@pytest.mark.parametrize("field", ["company_order_id", "confirmed", "delivery_charge", "batch_id"])
def test_draft_does_not_accept_submission_or_receipt_state(order_data, field):
    with pytest.raises(ValidationError, match="Extra inputs"):
        CanonicalOrderDraft.model_validate(order_data | {field: "unexpected"})
