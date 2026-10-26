"""Synthetic contract examples; no company identity or permission is verified."""

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from wasel_core.domain import (
    AccountContext,
    AccountContextRequest,
    AccountContextResult,
    AccountOrderDefaults,
    CanonicalOrderDraft,
    MerchantChoice,
)
from wasel_core.domain.enums import AccountContextStatus, SourceChannel
from wasel_core.ports import AccountContextPort

CHECKED_AT = datetime(2026, 10, 23, 10, tzinfo=UTC)


def context_for(merchant_id="001", *, staff=False, currency="USD"):
    return AccountContext(
        actor_id="staff-example" if staff else "merchant-account-example",
        merchant_id=merchant_id,
        merchant_name=f"Example shop {merchant_id}",
        entry_mode="data_entry" if staff else "merchant",
        defaults=AccountOrderDefaults(
            currency=currency,
            currency_source="merchant",
            phone_region="LB",
            phone_region_source="company",
            delivery_country="LB",
            delivery_country_source="company",
        ),
        checked_at=CHECKED_AT,
    )


class SyntheticAccounts:
    """Tiny in-memory example of a future adapter; no network or retry behavior."""

    def __init__(self, accounts, *, failures=None):
        self.accounts = accounts
        self.failures = failures or {}

    async def resolve_account_context(self, request):
        if request.actor_reference in self.failures:
            return AccountContextResult(
                status=self.failures[request.actor_reference],
                reason="Synthetic lookup failure",
            )
        if request.actor_reference not in self.accounts:
            return AccountContextResult(
                status="unrecognized_sender", reason="No synthetic company account"
            )
        permitted = self.accounts[request.actor_reference]
        if request.merchant_id is not None:
            permitted = tuple(c for c in permitted if c.merchant_id == request.merchant_id)
        if not permitted:
            return AccountContextResult(status="access_denied", reason="No permitted merchant")
        if len(permitted) == 1:
            return AccountContextResult(status="ready", context=permitted[0])
        return AccountContextResult(
            status="merchant_selection_required",
            merchants=tuple(
                MerchantChoice(merchant_id=c.merchant_id, display_name=c.merchant_name)
                for c in permitted
            ),
        )


def resolve(port: AccountContextPort, *, actor="sender-example", merchant=None, channel="whatsapp"):
    return asyncio.run(
        port.resolve_account_context(
            AccountContextRequest(
                actor_reference=actor, source_channel=channel, merchant_id=merchant
            )
        )
    )


def test_whatsapp_single_merchant_is_selected_automatically():
    context = context_for()
    result = resolve(SyntheticAccounts({"sender-example": (context,)}))
    assert result.status == "ready"
    assert result.context == context
    assert result.context.merchant_id == "001"
    assert result.merchants == ()


def test_staff_selects_from_authorized_merchants_and_uses_selected_defaults():
    first = context_for(staff=True)
    second = context_for("002", staff=True, currency="LBP")
    adapter = SyntheticAccounts({"sender-example": (first, second)})
    result = resolve(adapter)
    assert result.status == "merchant_selection_required"
    assert result.context is None
    assert [(c.merchant_id, c.display_name) for c in result.merchants] == [
        ("001", first.merchant_name),
        ("002", second.merchant_name),
    ]
    selected = resolve(adapter, merchant="002")
    assert selected.context == second
    assert selected.context.actor_id == "staff-example"
    assert selected.context.entry_mode == "data_entry"
    assert selected.context.defaults.currency == "LBP"


def test_explicit_unauthorized_identifier_does_not_fall_back_to_only_permitted_merchant():
    adapter = SyntheticAccounts({"sender-example": (context_for(staff=True),)})
    result = resolve(adapter, merchant="002")
    assert result.status == "access_denied"
    assert result.context is None
    assert result.merchants == ()


def test_access_is_checked_again_after_menu_selection():
    adapter = SyntheticAccounts(
        {"sender-example": (context_for(staff=True), context_for("002", staff=True))}
    )
    assert resolve(adapter).status == "merchant_selection_required"
    adapter.accounts["sender-example"] = (context_for(staff=True),)
    assert resolve(adapter, merchant="002").status == "access_denied"


@pytest.mark.parametrize("channel", ["portal", "warehouse_entry"])
def test_company_selected_website_merchant_is_used_without_another_selection(channel):
    adapter = SyntheticAccounts(
        {"company-actor-reference": (context_for(staff=True), context_for("002", staff=True))}
    )
    result = resolve(adapter, actor="company-actor-reference", merchant="002", channel=channel)
    assert result.status == "ready"
    assert result.context.merchant_id == "002"
    assert result.merchants == ()


def test_no_permitted_merchant_is_access_denied():
    assert resolve(SyntheticAccounts({"sender-example": ()})).status == "access_denied"


def test_unknown_sender_and_lookup_failures_are_distinct_results():
    adapter = SyntheticAccounts(
        {},
        failures={
            "outage": "temporarily_unavailable",
            "bad-data": "invalid_company_data",
        },
    )
    assert resolve(adapter).status == "unrecognized_sender"
    assert resolve(adapter, actor="outage").status == "temporarily_unavailable"
    assert resolve(adapter, actor="bad-data").status == "invalid_company_data"


@pytest.mark.parametrize("channel", ["portal", "warehouse_entry"])
def test_website_request_requires_company_selected_merchant(channel):
    with pytest.raises(ValidationError, match="company-selected merchant"):
        AccountContextRequest(actor_reference="actor", source_channel=channel)


@pytest.mark.parametrize(
    "changes",
    [
        {"actor_reference": " "},
        {"merchant_id": " "},
        {"merchant_id": 1},
        {"source_channel": "unknown"},
        {"credentials": "not-allowed"},
        {"company_id": "no-request-time-company-routing"},
    ],
)
def test_invalid_requests_and_unapproved_fields_are_rejected(changes):
    with pytest.raises(ValidationError):
        AccountContextRequest.model_validate(
            {"actor_reference": "sender", "source_channel": "whatsapp"} | changes
        )


@pytest.mark.parametrize("field", ["actor_reference", "source_channel"])
def test_request_needs_explicit_identity_reference_and_channel(field):
    data = {"actor_reference": "sender", "source_channel": "whatsapp"}
    del data[field]
    with pytest.raises(ValidationError):
        AccountContextRequest.model_validate(data)


def test_absent_defaults_are_explicitly_unknown_without_hardcoded_fallbacks():
    defaults = AccountOrderDefaults()
    assert all(value is None for value in defaults.model_dump().values())
    context = AccountContext.model_validate(context_for().model_dump() | {"defaults": defaults})
    assert context.defaults.currency is None
    assert context.defaults.phone_region is None
    assert context.defaults.delivery_country is None


@pytest.mark.parametrize(
    ("field", "value"),
    [("currency", "USD"), ("phone_region", "LB"), ("delivery_country", "LB")],
)
def test_each_default_and_its_source_must_be_supplied_together(field, value):
    with pytest.raises(ValidationError, match="supplied together"):
        AccountOrderDefaults.model_validate({field: value})
    with pytest.raises(ValidationError, match="supplied together"):
        AccountOrderDefaults.model_validate({f"{field}_source": "merchant"})
    for source in ("merchant", "company"):
        defaults = AccountOrderDefaults.model_validate({field: value, f"{field}_source": source})
        assert getattr(defaults, f"{field}_source") == source


@pytest.mark.parametrize(
    "changes",
    [
        {"currency": "EUR", "currency_source": "company"},
        {"currency": "", "currency_source": "company"},
        {"currency": "USD", "currency_source": "staff"},
        {"phone_region": "ZZ", "phone_region_source": "company"},
        {"phone_region": "lb", "phone_region_source": "company"},
        {"delivery_country": "Lebanon", "delivery_country_source": "company"},
        {"delivery_country": "lb", "delivery_country_source": "company"},
        {"merchant_policies": {"maximum_price": 10}},
    ],
)
def test_invalid_defaults_do_not_silently_become_missing_or_company_fallbacks(changes):
    with pytest.raises(ValidationError):
        AccountOrderDefaults.model_validate(changes)


def test_context_maps_to_existing_order_contract_and_explicit_currency_wins():
    context = context_for(staff=True)
    data = {
        "merchant_id": context.merchant_id,
        "created_by": context.actor_id,
        "entry_mode": context.entry_mode,
        "source_channel": SourceChannel.WHATSAPP,
        "customer_name": "Synthetic Customer",
        "customer_phone": "70 123 456",
        "original_address": "Example address",
        "order_price": "20",
    }
    validation_context = {
        "phone_region": context.defaults.phone_region,
        "default_currency": context.defaults.currency,
    }
    order = CanonicalOrderDraft.model_validate(data, context=validation_context)
    assert order.created_by == "staff-example"
    assert order.merchant_id == "001"
    assert order.customer_phone == "+96170123456"
    assert order.currency == "USD"
    explicit = CanonicalOrderDraft.model_validate(
        data | {"currency": "LBP"}, context=validation_context
    )
    assert explicit.currency == "LBP"
    assert context.defaults.currency == "USD"


@pytest.mark.parametrize(
    "field", ["actor_id", "merchant_id", "merchant_name", "entry_mode", "defaults", "checked_at"]
)
def test_ready_context_requires_all_minimum_fields(field):
    data = context_for().model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        AccountContext.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"actor_id": " "},
        {"merchant_id": 1},
        {"merchant_name": " "},
        {"entry_mode": "admin"},
        {"checked_at": datetime(2026, 10, 23)},
        {"credentials": "not-allowed"},
        {"permissions": ["create_order"]},
    ],
)
def test_context_rejects_bad_fields_credentials_and_local_permission_lists(changes):
    with pytest.raises(ValidationError):
        AccountContext.model_validate(context_for().model_dump() | changes)


def test_checked_time_is_supplied_and_normalized_to_utc():
    context = AccountContext.model_validate(
        context_for().model_dump() | {"checked_at": "2026-10-23T13:00:00+03:00"}
    )
    assert context.checked_at == CHECKED_AT
    assert context.checked_at.tzinfo == UTC


@pytest.mark.parametrize(
    "data",
    [
        {"status": "ready"},
        {"status": "ready", "reason": "unexpected"},
        {"status": "merchant_selection_required"},
        {"status": "merchant_selection_required", "reason": "unexpected"},
        {"status": "access_denied"},
        {"status": "temporarily_unavailable", "reason": " "},
        {"status": "invalid_company_data", "reason": {"raw": "response"}},
        {"status": "invented"},
    ],
)
def test_incomplete_or_invalid_results_are_rejected(data):
    with pytest.raises(ValidationError):
        AccountContextResult.model_validate(data)


@pytest.mark.parametrize(
    "status",
    ["unrecognized_sender", "access_denied", "temporarily_unavailable", "invalid_company_data"],
)
def test_failure_results_cannot_expose_context_or_merchant_choices(status):
    for details in (
        {"context": context_for()},
        {"merchants": [MerchantChoice(merchant_id="001", display_name="Example")]},
    ):
        with pytest.raises(ValidationError, match="failure requires"):
            AccountContextResult(status=status, reason="Safe example reason", **details)
    result = AccountContextResult(status=status, reason="Safe example reason")
    assert AccountContextResult.model_validate_json(result.model_dump_json()) == result


def test_selection_requires_distinct_identifiers_and_at_least_two_choices():
    first = MerchantChoice(merchant_id="001", display_name="Example shop")
    second = MerchantChoice(merchant_id="002", display_name="Example shop")
    for choices in ((), (first,), (first, first)):
        with pytest.raises(ValidationError):
            AccountContextResult(status="merchant_selection_required", merchants=choices)
    result = AccountContextResult(status="merchant_selection_required", merchants=(first, second))
    # Identical names are allowed; the future channel UI must distinguish choices.
    assert AccountContextResult.model_validate_json(result.model_dump_json()) == result
    for extra in ({"context": context_for()}, {"reason": "unexpected"}):
        with pytest.raises(ValidationError):
            AccountContextResult(
                status="merchant_selection_required", merchants=(first, second), **extra
            )


def test_ready_result_cannot_also_request_selection_or_claim_failure():
    for extra in (
        {"reason": "unexpected"},
        {"merchants": [MerchantChoice(merchant_id="001", display_name="Example")]},
    ):
        with pytest.raises(ValidationError, match="ready requires"):
            AccountContextResult(status="ready", context=context_for(), **extra)


def test_ready_results_and_nested_records_are_immutable_and_round_trip():
    result = AccountContextResult(status="ready", context=context_for())
    assert AccountContextResult.model_validate_json(result.model_dump_json()) == result
    with pytest.raises(ValidationError, match="frozen"):
        result.context.merchant_id = "another"
    with pytest.raises(ValidationError, match="frozen"):
        result.context.defaults.currency = "LBP"
    with pytest.raises(ValidationError, match="frozen"):
        result.status = AccountContextStatus.ACCESS_DENIED
    request = AccountContextRequest(actor_reference="sender", source_channel="whatsapp")
    assert AccountContextRequest.model_validate_json(request.model_dump_json()) == request
    with pytest.raises(ValidationError, match="frozen"):
        request.merchant_id = "another"


@pytest.mark.parametrize("field", ["raw_response", "credentials", "retry_count", "cached_until"])
def test_results_exclude_adapter_details_and_unapproved_cache_policy(field):
    with pytest.raises(ValidationError, match="Extra inputs"):
        AccountContextResult(status="ready", context=context_for(), **{field: "not-allowed"})
