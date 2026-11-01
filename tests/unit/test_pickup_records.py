from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.domain.accounts import AccountContext, AccountOrderDefaults
from wasel_core.domain.messaging import MessageRecipient, MessageSendResult, TextMessage
from wasel_core.domain.pickup import (
    AwaitingPickupOrder,
    AwaitingPickupOrdersResult,
    MerchantNote,
    MerchantPickupProfile,
    MerchantPickupProfileResult,
    PickupReadRequest,
    PickupRequest,
)
from wasel_core.domain.policy import BranchRecipient, CompanyPolicy

NOW = datetime(2026, 11, 1, 9, tzinfo=UTC)
RECIPIENT = MessageRecipient(channel="whatsapp", recipient_reference="synthetic:manager")
PROFILE = MerchantPickupProfile(
    merchant_id="m1",
    pickup_address="Invented street",
    pickup_branch_id="b1",
    observed_at=NOW,
    source_reference="synthetic",
)
ORDER = AwaitingPickupOrder(
    company_order_number="SIM-1", original_status="awaiting_pickup", observed_at=NOW
)


def read_request():
    return PickupReadRequest(
        account_context=AccountContext(
            actor_id="a1",
            merchant_id="m1",
            merchant_name="Shop",
            entry_mode="merchant",
            defaults=AccountOrderDefaults(),
            checked_at=NOW,
        )
    )


def base(**values):
    return (
        dict(pickup_reference=uuid4(), merchant_id="m1", requested_by="a1", created_at=NOW) | values
    )


def claimed():
    message = TextMessage(message_reference=uuid4(), recipient=RECIPIENT, text="notice")
    return PickupRequest(
        **base(state="claimed", profile=PROFILE, orders=(ORDER,), recipient=RECIPIENT),
        confirmation="yes",
        message=message,
    )


def result_for(message, status, **values):
    return MessageSendResult(
        message_reference=message.message_reference,
        input_fingerprint=message.fingerprint(),
        status=status,
        recorded_at=NOW,
        **values,
    )


def test_read_results_bind_request_and_separate_failures():
    request = read_request()
    fields = dict(merchant_id="m1", input_fingerprint=request.fingerprint(), evaluated_at=NOW)
    found = MerchantPickupProfileResult(**fields, status="found", profile=PROFILE)
    assert found.matches_request(request)
    empty = AwaitingPickupOrdersResult(**fields, status="found")
    assert empty.orders == () and empty.matches_request(request)
    with pytest.raises(ValidationError, match="pickup profile"):
        MerchantPickupProfileResult(**fields, status="found")
    with pytest.raises(ValidationError, match="requested merchant"):
        MerchantPickupProfileResult(
            **fields | {"merchant_id": "m2"}, status="found", profile=PROFILE
        )
    with pytest.raises(ValidationError, match="reason without observations"):
        AwaitingPickupOrdersResult(**fields, status="access_denied", orders=(ORDER,), reason="x")
    with pytest.raises(ValidationError, match="distinct"):
        AwaitingPickupOrdersResult(**fields, status="found", orders=(ORDER, ORDER))


def test_held_and_claimed_request_rules():
    held = PickupRequest(**base(state="held", hold_reason="no_recipient", detail="none"))
    assert held.message is None
    with pytest.raises(ValidationError, match="hold reason"):
        PickupRequest(**base(state="held"))
    with pytest.raises(ValidationError, match="profile, orders and recipient"):
        PickupRequest(**base(state="claimed", profile=PROFILE, recipient=RECIPIENT))
    request = claimed()
    with pytest.raises(ValidationError, match="merchant's confirmation"):
        PickupRequest.model_validate(request.model_dump() | {"confirmation": None})
    note = MerchantNote(kind="extra_packages", text="2 more boxes")
    with pytest.raises(ValidationError, match="no merchant confirmation or notes"):
        PickupRequest(
            **base(state="held", hold_reason="no_recipient", detail="none"), notes=(note,)
        )
    with pytest.raises(ValidationError, match="max_length|at most 300"):
        MerchantNote(kind="other", text="x" * 301)
    other = MessageRecipient(channel="whatsapp", recipient_reference="synthetic:other")
    with pytest.raises(ValidationError, match="chosen recipient"):
        PickupRequest.model_validate(request.model_dump() | {"recipient": other.model_dump()})


def test_outcome_must_match_claimed_message_and_state():
    request = claimed()
    accepted = result_for(request.message, "accepted", provider_reference="p1")
    sent = PickupRequest.model_validate(
        request.model_dump() | {"state": "sent", "send_result": accepted.model_dump()}
    )
    assert sent.state == "sent"
    with pytest.raises(ValidationError, match="agree"):
        PickupRequest.model_validate(
            request.model_dump() | {"state": "failed", "send_result": accepted.model_dump()}
        )
    stranger = TextMessage(message_reference=uuid4(), recipient=RECIPIENT, text="other")
    with pytest.raises(ValidationError, match="match the claimed"):
        PickupRequest.model_validate(
            request.model_dump()
            | {
                "state": "sent",
                "send_result": result_for(
                    stranger, "accepted", provider_reference="p"
                ).model_dump(),
            }
        )
    unknown = PickupRequest.model_validate(
        request.model_dump() | {"state": "unknown", "detail": "send raised"}
    )
    assert unknown.send_result is None


def test_policy_routes_branch_then_fallback_and_rejects_duplicates():
    fallback = MessageRecipient(channel="whatsapp", recipient_reference="synthetic:cs")
    policy = CompanyPolicy(
        company_reference="c",
        source_reference="s",
        simulated=True,
        defaults=AccountOrderDefaults(),
        pickup_recipients=(BranchRecipient(branch_id="b1", recipient=RECIPIENT),),
        pickup_fallback_recipient=fallback,
    )
    assert policy.pickup_recipient_for("b1") == RECIPIENT
    assert policy.pickup_recipient_for("b2") == fallback
    assert (
        policy.model_copy(update={"pickup_fallback_recipient": None}).pickup_recipient_for("b2")
        is None
    )
    with pytest.raises(ValidationError, match="duplicate pickup branch"):
        CompanyPolicy.model_validate(
            policy.model_dump()
            | {"pickup_recipients": [{"branch_id": "b1", "recipient": RECIPIENT.model_dump()}] * 2}
        )


def test_request_rejects_foreign_profile():
    with pytest.raises(ValidationError, match="request merchant"):
        PickupRequest(
            **base(state="held", hold_reason="no_recipient", detail="x", merchant_id="other"),
            profile=PROFILE,
        )
