"""Real synthetic checker/messaging/SQLite composition; no language or delivery proof."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer, ReviewRefused
from wasel_core.domain import (
    CompanyOrderCreationRequest,
    Conversation,
    GeoResolution,
    MessageRecipient,
    MessageSendResult,
    OrderCheckRequest,
    OrderReview,
    ReviewKey,
    SummaryReply,
)
from wasel_core.domain.order_summary import order_summary
from wasel_core.domain.records import utc_now
from wasel_core.memory.database import (
    InvalidMemory,
    MemoryConflict,
    MemoryNotFound,
    SQLiteDatabase,
    UnknownCommit,
)
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_runtime.order_checking import SuppliedSyntheticGeography
from wasel_runtime.order_review import demonstrate, main, synthetic_reply
from wasel_runtime.settings import load_settings
from wasel_runtime.simulator.client import SimulatorHTTPClient


def run(awaitable):
    return asyncio.run(awaitable)


def request():
    return OrderCheckRequest.model_validate_json(
        Path("examples/order-checking/request.json").read_text(encoding="utf-8")
    )


def geography(status="unresolved"):
    return GeoResolution.model_validate_json(
        Path(f"examples/order-checking/{status}.json").read_text(encoding="utf-8")
    )


@pytest.fixture
def review_setup(database, company):
    checker = OrderChecker(SuppliedSyntheticGeography(geography()), company)
    messaging = RecordingMessagingAdapter()
    reviewer = OrderReviewer(SQLiteOrderReviews(database), messaging)
    req = request()
    state = reviewer.start(
        req,
        run(checker.check_order(req)),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:merchant"),
        uuid4(),
    )
    return reviewer, state, checker, messaging


def sent(setup):
    reviewer, state, checker, messaging = setup
    return reviewer, run(reviewer.send_summary(state.key)), checker, messaging


def confirmed(setup):
    reviewer, state, checker, messaging = sent(setup)
    return reviewer, reviewer.apply_reply(state.key, synthetic_reply(state)), checker, messaging


def test_correlated_approval_without_read_receipt_is_creation_compatible(review_setup):
    reviewer, state, _, messaging = confirmed(review_setup)
    assert state.send_result.status == "accepted"  # The adapter sent nothing externally.
    evidence = reviewer.confirmation_evidence(state.key)
    assert evidence.matches_order(state.request.order)
    creation = CompanyOrderCreationRequest(
        order=state.request.order,
        account_context=state.request.account_context,
        confirmation=evidence,
        submission_reference=uuid4(),
        country_context=state.request.country_context,
        geo_resolution=state.checks.geo_resolution,
    )
    assert creation.confirmation == evidence  # Construct only; no creation call.
    assert len(messaging.messages) == 1
    assert OrderReview.model_validate_json(state.model_dump_json()) == state
    assert not state.checks.blocks_submission and state.checks.needs_operations_review


def test_full_optional_summary_exact_money_and_no_routing(review_setup):
    reviewer, state, checker, _ = review_setup
    req = OrderCheckRequest.model_validate(
        state.request.model_dump()
        | {
            "order": state.request.order.model_dump()
            | {
                "customer_name": "ميرا  Hassan",
                "alternative_phone": "+12025550124",
                "clarified_address": "Clarified destination, floor 2",
                "map_link": "https://example.org/map",
                "order_price": "1234567890123456789.123400",
                "parcel_count": 2,
                "parcel_description": "Two invented boxes",
                "weight_kg": "1.2500",
                "fragile": False,
                "preferred_delivery_date": "2026-11-03",
                "preferred_time_window": "After 15:00",
            }
        }
    )
    run(reviewer.recheck(state.key, checker, request=req))
    state = run(reviewer.send_summary(state.key))
    text = state.summary.text
    for value in (
        "ميرا  Hassan",
        "+12025550124",
        "Clarified destination, floor 2",
        "Synthetic Area Alpha, building A",
        "https://example.org/map",
        "1234567890123456789.123400 USD",
        "Parcels: 2",
        "Two invented boxes",
        "1.2500 kg",
        "Fragile: No",
        "2026-11-03",
        "After 15:00",
    ):
        assert value in text
    assert "excluding delivery charge" in text
    for internal in (
        "synthetic-route",
        "synthetic-branch",
        "synthetic-v1",
        str(state.key.draft_id),
    ):
        assert internal not in text


@pytest.mark.parametrize(
    "currency,price", [(None, "0.00"), ("LBP", "100000.000"), ("USD", "1.2300")]
)
def test_summary_preserves_price_and_zero_currency_rules(currency, price):
    req = request()
    req = OrderCheckRequest.model_validate(
        req.model_dump()
        | {"order": req.order.model_dump() | {"currency": currency, "order_price": price}}
    )
    text = order_summary(req)
    assert price in text
    assert (currency or "currency not specified") in text


def test_send_acceptance_and_delivery_are_not_confirmation(review_setup):
    reviewer, state, _, _ = sent(review_setup)
    with pytest.raises(ReviewRefused, match="confirmation_required"):
        reviewer.confirmation_evidence(state.key)
    # Even a matching delivered report cannot produce approval by itself.
    delivered = MessageSendResult.model_validate(
        state.send_result.model_dump() | {"status": "delivered"}
    )
    reviewer._save(state, send_result=delivered)
    with pytest.raises(ReviewRefused, match="confirmation_required"):
        reviewer.confirmation_evidence(state.key)


@pytest.mark.parametrize(
    "field",
    [
        "message_reference",
        "message_fingerprint",
        "recipient",
        "conversation_id",
        "actor_id",
        "occurred_at",
    ],
)
def test_reply_must_match_exact_summary_actor_and_context(review_setup, field):
    reviewer, state, _, _ = sent(review_setup)
    changes = {
        "message_reference": uuid4(),
        "message_fingerprint": "0" * 64,
        "recipient": MessageRecipient(channel="whatsapp", recipient_reference="other"),
        "conversation_id": uuid4(),
        "actor_id": "other-actor",
        "occurred_at": state.summary_prepared_at - timedelta(seconds=1),
    }
    reply = SummaryReply.model_validate(
        synthetic_reply(state).model_dump() | {field: changes[field]}
    )
    with pytest.raises(ReviewRefused, match="reply_not_correlated"):
        reviewer.apply_reply(state.key, reply)
    assert reviewer.store.load(state.key).confirmation is None


def test_approval_before_summary_is_refused(review_setup):
    reviewer, state, _, _ = review_setup
    reply = SummaryReply(
        message_reference=uuid4(),
        message_fingerprint="0" * 64,
        recipient=state.recipient,
        conversation_id=state.conversation_id,
        actor_id=state.request.account_context.actor_id,
        occurred_at=utc_now(),
        evidence_reference="synthetic:early",
        decision="confirm",
    )
    with pytest.raises(ReviewRefused, match="reply_not_correlated"):
        reviewer.apply_reply(state.key, reply)


@pytest.mark.parametrize(
    "scenario", ["partial_validation", "validation_error", "unavailable", "invalid_data"]
)
@pytest.mark.parametrize("geo_status", ["resolved", "unresolved", "failed"])
def test_company_blocks_summary_and_confirmation_over_existing_http(
    database, simulator_url, scenario, geo_status
):
    req = request()
    checker = OrderChecker(
        SuppliedSyntheticGeography(geography(geo_status)),
        SimulatorHTTPClient(simulator_url, scenario=scenario),
    )
    messages = RecordingMessagingAdapter()
    reviewer = OrderReviewer(SQLiteOrderReviews(database), messages)
    state = reviewer.start(
        req,
        run(checker.check_order(req)),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:merchant"),
        uuid4(),
    )
    with pytest.raises(ReviewRefused, match="blocking_checks"):
        run(reviewer.send_summary(state.key))
    with pytest.raises(ReviewRefused, match="blocking_checks"):
        reviewer.confirmation_evidence(state.key)
    assert not messages.messages


def test_invalidation_survives_restart_and_cannot_be_cleared_by_start(review_setup, database):
    reviewer, state, checker, messaging = confirmed(review_setup)
    evidence = reviewer.confirmation_evidence(state.key)
    reviewer.invalidate_checks(state.key, "Synthetic external-policy change")
    reopened = OrderReviewer(
        SQLiteOrderReviews(SQLiteDatabase(database.path, dataset="synthetic")), messaging
    )
    invalid = reopened.store.load(state.key)
    assert invalid.checks is None and invalid.confirmation == evidence
    for action in (
        lambda: reopened.confirmation_evidence(state.key),
        lambda: reopened.apply_reply(state.key, state.reply),
        lambda: run(reopened.send_summary(state.key)),
    ):
        with pytest.raises(ReviewRefused, match="checks_invalidated"):
            action()
    with pytest.raises(MemoryConflict):
        reopened.start(state.request, state.checks, state.recipient, state.conversation_id)
    assert reopened.store.load(state.key).checks is None
    refreshed = run(reopened.recheck(state.key, checker))
    assert refreshed.confirmation_usable
    assert reopened.confirmation_evidence(state.key) == evidence
    assert len(messaging.messages) == 1


@pytest.mark.parametrize(
    "update",
    [
        {"customer_name": "Another customer"},
        {"customer_phone": "+12025550124"},
        {"alternative_phone": "+12025550125"},
        {"original_address": "Corrected address"},
        {"clarified_address": "Corrected destination"},
        {"map_link": "https://example.org/map"},
        {"order_price": "12.300"},
        {"currency": "LBP"},
        {"parcel_count": 2},
        {"parcel_description": "Corrected parcel"},
        {"weight_kg": "1.20"},
        {"fragile": True},
        {"preferred_delivery_date": "2026-11-01"},
        {"preferred_time_window": "Morning"},
    ],
)
def test_every_business_correction_requires_check_summary_and_new_approval(review_setup, update):
    reviewer, state, checker, messages = confirmed(review_setup)
    old_reply = state.reply
    req = OrderCheckRequest.model_validate(
        state.request.model_dump() | {"order": state.request.order.model_dump() | update}
    )
    corrected = run(reviewer.recheck(state.key, checker, request=req))
    assert corrected.checks is not None
    assert corrected.confirmation is None and corrected.summary is None
    with pytest.raises(ReviewRefused, match="confirmation_required"):
        reviewer.confirmation_evidence(state.key)
    corrected = run(reviewer.send_summary(state.key))
    assert corrected.summary.text == order_summary(req)
    assert corrected.summary.message_reference != old_reply.message_reference
    with pytest.raises(ReviewRefused, match="reply_not_correlated"):
        reviewer.apply_reply(state.key, old_reply)
    reviewer.apply_reply(state.key, synthetic_reply(corrected))
    assert reviewer.confirmation_evidence(state.key).matches_order(req.order)
    assert len(messages.messages) == 2


def test_correction_intent_never_approves_even_when_correlated(review_setup):
    reviewer, state, checker, _ = confirmed(review_setup)
    reply = SummaryReply.model_validate(
        synthetic_reply(state).model_dump() | {"decision": "correction_requested"}
    )
    corrected = reviewer.apply_reply(state.key, reply)
    assert corrected.confirmation is None and corrected.checks is None and corrected.summary is None
    run(reviewer.recheck(state.key, checker))
    with pytest.raises(ReviewRefused, match="confirmation_required"):
        reviewer.confirmation_evidence(state.key)


def test_geography_and_account_metadata_refresh_preserve_business_approval(review_setup):
    reviewer, state, checker, messages = confirmed(review_setup)
    evidence = reviewer.confirmation_evidence(state.key)
    req = OrderCheckRequest.model_validate(
        state.request.model_dump()
        | {
            "account_context": state.request.account_context.model_dump()
            | {"checked_at": utc_now()}
        }
    )
    checker.geography = SuppliedSyntheticGeography(geography("failed"))
    refreshed = run(reviewer.recheck(state.key, checker, request=req))
    assert refreshed.checks.needs_operations_review
    assert reviewer.confirmation_evidence(state.key) == evidence
    assert len(messages.messages) == 1


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
def test_failed_or_cancelled_rechecking_stays_durably_invalid(review_setup, failure):
    reviewer, state, checker, _ = confirmed(review_setup)

    async def fail(req):
        raise failure("Synthetic interruption")

    checker.check_order = fail
    with pytest.raises(failure):
        run(reviewer.recheck(state.key, checker))
    assert reviewer.store.load(state.key).checks is None
    with pytest.raises(ReviewRefused, match="checks_invalidated"):
        reviewer.confirmation_evidence(state.key)


def test_invalidation_during_checking_cannot_be_overwritten(review_setup):
    reviewer, state, checker, _ = confirmed(review_setup)
    original = checker.check_order

    async def concurrent(req):
        result = await original(req)
        reviewer.invalidate_checks(state.key, "New external change during checking")
        return result

    checker.check_order = concurrent
    with pytest.raises(MemoryConflict):
        run(reviewer.recheck(state.key, checker))
    assert (
        reviewer.store.load(state.key).invalidation_reason == "New external change during checking"
    )


@pytest.mark.parametrize("status", ["unknown", "failed", "mismatched", "interrupted"])
def test_uncertain_sends_never_resend_automatically_and_correlated_reply_can_settle_unknown(
    review_setup, status
):
    reviewer, state, _, _ = review_setup

    class Messaging:
        calls = 0

        async def send_text(self, message):
            self.calls += 1
            if status == "interrupted":
                raise asyncio.CancelledError()
            return MessageSendResult(
                message_reference=message.message_reference,
                input_fingerprint="0" * 64 if status == "mismatched" else message.fingerprint(),
                status="failed" if status == "failed" else "unknown",
                recorded_at=utc_now(),
                reason="Synthetic send outcome",
            )

    reviewer.messaging = Messaging()
    if status == "interrupted":
        with pytest.raises(asyncio.CancelledError):
            run(reviewer.send_summary(state.key))
        state = reviewer.store.load(state.key)
    else:
        state = run(reviewer.send_summary(state.key))
    if status != "failed":
        with pytest.raises(ReviewRefused, match="summary_already_prepared"):
            run(reviewer.send_summary(state.key))
    assert reviewer.messaging.calls == 1
    if status == "failed":
        with pytest.raises(ReviewRefused, match="summary_send_failed"):
            reviewer.apply_reply(state.key, synthetic_reply(state))
        retried = run(reviewer.send_summary(state.key))
        assert reviewer.messaging.calls == 2  # One explicit caller retry; no automatic retry.
        assert retried.summary.message_reference != state.summary.message_reference
    else:
        assert reviewer.apply_reply(state.key, synthetic_reply(state)).confirmation_usable


def test_identical_reply_is_idempotent_and_different_approval_cannot_replace_evidence(review_setup):
    reviewer, state, _, _ = confirmed(review_setup)
    assert reviewer.apply_reply(state.key, state.reply) == state
    with pytest.raises(ReviewRefused, match="already_confirmed"):
        reviewer.apply_reply(state.key, synthetic_reply(state))


@pytest.mark.parametrize("channel", ["portal", "warehouse_entry"])
def test_company_owned_confirmation_is_excluded(review_setup, channel):
    reviewer, state, checker, _ = review_setup
    req = OrderCheckRequest.model_validate(
        state.request.model_dump()
        | {"order": state.request.order.model_dump() | {"source_channel": channel}}
    )
    with pytest.raises(ValidationError, match="WhatsApp-only"):
        reviewer.start(req, run(checker.check_order(req)), state.recipient, uuid4())


def test_mismatched_checks_and_tampered_summary_are_rejected(review_setup):
    reviewer, state, checker, _ = sent(review_setup)
    req = OrderCheckRequest.model_validate(state.request.model_dump() | {"country_context": None})
    with pytest.raises(ValidationError, match="match all current inputs"):
        reviewer.start(req, state.checks, state.recipient, uuid4())
    with pytest.raises(ValidationError, match="summary must match"):
        OrderReview.model_validate(
            state.model_dump() | {"summary": state.summary.model_dump() | {"text": "Only price"}}
        )


def test_scope_corruption_and_competing_revisions_fail_safely(review_setup, database):
    reviewer, state, _, _ = review_setup
    with pytest.raises(MemoryNotFound):
        reviewer.store.load(ReviewKey(merchant_id="foreign", draft_id=state.key.draft_id))
    reviewer.invalidate_checks(state.key, "Changed")
    with pytest.raises(MemoryConflict):
        reviewer._save(state, checks=None, invalidation_reason="Stale write")
    with database.transaction(write=True) as con:
        con.execute("UPDATE order_reviews SET payload='{}'")
    with pytest.raises(InvalidMemory):
        reviewer.confirmation_evidence(state.key)


def test_explicit_v2_upgrade_preserves_existing_records_and_adds_review_state(tmp_path):
    path = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=2)
    conversation = Conversation(
        merchant_id="fixture-merchant",
        actor_reference="fixture-merchant-actor",
        channel="whatsapp",
        operation="synthetic-create",
    )
    with sqlite3.connect(path) as con:
        con.execute(
            "INSERT INTO conversations VALUES (?,?,?,?,?,?)",
            (
                str(conversation.conversation_id),
                conversation.merchant_id,
                conversation.actor_reference,
                conversation.channel.value,
                None,
                conversation.model_dump_json(),
            ),
        )
    with pytest.raises(InvalidMemory, match="upgrade"):
        SQLiteDatabase(path, dataset="synthetic")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    database = SQLiteDatabase(path, dataset="synthetic")
    with database.transaction() as con:
        assert con.execute("SELECT COUNT(*) FROM order_reviews").fetchone()[0] == 0
        payload = con.execute("SELECT payload FROM conversations").fetchone()[0]
        assert Conversation.model_validate_json(payload) == conversation


def test_review_and_audit_are_atomic(review_setup, monkeypatch):
    reviewer, state, _, _ = review_setup

    def fail(*args):
        raise RuntimeError("Synthetic audit failure")

    monkeypatch.setattr("wasel_core.memory.order_reviews.insert_audit", fail)
    with pytest.raises(RuntimeError):
        reviewer.invalidate_checks(state.key, "Should roll back")
    assert reviewer.store.load(state.key) == state


def test_lost_invalidation_acknowledgment_remains_gated_after_restart(
    review_setup, database, monkeypatch
):
    reviewer, state, _, messaging = confirmed(review_setup)
    original = sqlite3.connect

    class LostAcknowledgment(sqlite3.Connection):
        def commit(self):
            super().commit()
            raise sqlite3.OperationalError("Synthetic lost acknowledgment")

    def connect(*args, **kwargs):
        return original(*args, **kwargs, factory=LostAcknowledgment)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect)
        with pytest.raises(UnknownCommit):
            reviewer.invalidate_checks(state.key, "Synthetic external change")
    reopened = OrderReviewer(
        SQLiteOrderReviews(SQLiteDatabase(database.path, dataset="synthetic")), messaging
    )
    with pytest.raises(ReviewRefused, match="checks_invalidated"):
        reopened.confirmation_evidence(state.key)


def test_two_writers_cannot_overwrite_a_review_revision(review_setup):
    reviewer, state, _, _ = review_setup
    replacement = OrderReview.model_validate(
        state.model_dump()
        | {
            "revision": state.revision + 1,
            "checks": None,
            "invalidation_reason": "Synthetic invalidation",
        }
    )

    def write():
        try:
            reviewer.store.replace(replacement, expected_revision=state.revision)
            return "saved"
        except MemoryConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: write(), range(2)))
    assert sorted(results) == ["conflict", "saved"]


def test_invalidation_during_send_cannot_be_overwritten(review_setup):
    reviewer, state, _, _ = review_setup

    class Messaging:
        async def send_text(self, message):
            reviewer.invalidate_checks(state.key, "External change during send")
            return MessageSendResult(
                message_reference=message.message_reference,
                input_fingerprint=message.fingerprint(),
                status="accepted",
                provider_reference="synthetic:send",
                recorded_at=utc_now(),
            )

    reviewer.messaging = Messaging()
    with pytest.raises(MemoryConflict):
        run(reviewer.send_summary(state.key))
    stored = reviewer.store.load(state.key)
    assert stored.checks is None and stored.summary is not None
    assert stored.send_result is None


def test_blocking_recheck_retains_approval_but_never_exposes_usable_evidence(review_setup, company):
    reviewer, state, checker, _ = confirmed(review_setup)
    company.accounts.set_permissions("fixture-merchant-actor", (), False)
    refreshed = run(reviewer.recheck(state.key, checker))
    assert refreshed.confirmation == state.confirmation
    assert not refreshed.confirmation_usable
    with pytest.raises(ReviewRefused, match="blocking_checks"):
        reviewer.confirmation_evidence(state.key)


@pytest.mark.parametrize("changed_field", ["actor", "merchant", "draft"])
def test_review_cannot_change_owning_identity(review_setup, changed_field):
    reviewer, state, checker, _ = review_setup
    updates = state.request.model_dump()
    if changed_field == "actor":
        updates["order"]["created_by"] = "fixture-staff-actor"
        updates["account_context"]["actor_id"] = "fixture-staff-actor"
    elif changed_field == "merchant":
        updates["order"]["merchant_id"] = "other-merchant"
        updates["account_context"]["merchant_id"] = "other-merchant"
    else:
        updates["order"]["draft_id"] = uuid4()
    req = OrderCheckRequest.model_validate(updates)
    with pytest.raises(ReviewRefused, match="review_identity_changed"):
        run(reviewer.recheck(state.key, checker, request=req))
    assert reviewer.store.load(state.key) == state


def test_staff_confirms_as_staff_under_selected_merchant(database, company):
    req = request()
    req = OrderCheckRequest.model_validate(
        req.model_dump()
        | {
            "order": req.order.model_dump()
            | {"entry_mode": "data_entry", "created_by": "fixture-staff-actor"},
            "account_context": req.account_context.model_dump()
            | {"entry_mode": "data_entry", "actor_id": "fixture-staff-actor"},
        }
    )
    checker = OrderChecker(SuppliedSyntheticGeography(geography()), company)
    reviewer = OrderReviewer(SQLiteOrderReviews(database), RecordingMessagingAdapter())
    state = reviewer.start(
        req,
        run(checker.check_order(req)),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:staff"),
        uuid4(),
    )
    state = run(reviewer.send_summary(state.key))
    state = reviewer.apply_reply(state.key, synthetic_reply(state))
    assert state.confirmation.confirmed_by == "fixture-staff-actor"
    assert state.request.order.merchant_id == "fixture-merchant"


@pytest.mark.parametrize("scenario", [None, "partial_validation"])
def test_runnable_demo_uses_http_and_persistent_review(scenario):
    output = demonstrate(
        request(),
        geography(),
        load_settings(Path("examples/simulator.toml")),
        scenario=scenario,
        correct_price="18.4500",
    )
    assert output["simulated"]
    if scenario:
        assert output["confirmation"] is None and not output["messages"]
    else:
        assert output["restart_gate"] == "checks_invalidated"
        assert output["unchanged_approval_preserved"]
        assert len(output["messages"]) == 2 and "18.4500 USD" in output["messages"][1]
        assert output["confirmation_usable"] and not output["company_creation_attempted"]


def test_demo_cli_json_and_invalid_input(capsys, tmp_path):
    arguments = [
        "--settings",
        "examples/simulator.toml",
        "--request",
        "examples/order-checking/request.json",
        "--geography-report",
        "examples/order-checking/unresolved.json",
    ]
    assert main(arguments) == 0
    assert json.loads(capsys.readouterr().out)["confirmation_usable"]
    arguments[3] = str(tmp_path / "absent.json")
    assert main(arguments) == 2
    assert "error" in json.loads(capsys.readouterr().out)
