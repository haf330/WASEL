"""Connected invented-data intake/check/review transitions, not NLP accuracy."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer, ReviewRefused
from wasel_core.domain.accounts import AccountContext, AccountOrderDefaults
from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.records import utc_now
from wasel_core.domain.validation import CompanyOrderValidationResult
from wasel_core.intake.review import SingleOrderConversation
from wasel_core.intake.semantic import ReviewUnavailable
from wasel_core.intake.state import FIELDS, Evidence, Intake, Proposal
from wasel_core.memory.database import MemoryConflict, MemoryNotFound
from wasel_core.memory.transient_reviews import TransientOrderReviews


def run(task):
    return asyncio.run(task)


class Geography:
    async def resolve_geography(self, request):
        return GeoResolution(
            draft_id=request.order.draft_id,
            status="unresolved",
            input_fingerprint=GeoResolution.fingerprint_for(
                request.order, country_code=request.country_context
            ),
            reasons=("missing_mapping",),
            evaluated_at=utc_now(),
        )


class Company:
    def __init__(self):
        self.calls = 0
        self.blocking = False
        self.fail = False

    async def validate_order(self, request):
        self.calls += 1
        if self.fail:
            raise RuntimeError("test interruption")
        return CompanyOrderValidationResult(
            draft_id=request.order.draft_id,
            input_fingerprint=request.fingerprint(),
            evaluated_at=utc_now(),
            status="completed",
            issues=(
                {
                    "code": "supplied",
                    "message": "Invented company error",
                    "severity": "error",
                    "fields": ("order_price",),
                },
            )
            if self.blocking
            else (),
        )


@pytest.fixture
def flow():
    raw = json.loads(Path("examples/order-checking/request.json").read_text())
    intake = Intake(AccountContext.model_validate(raw["account_context"]))
    company = Company()
    messaging = RecordingMessagingAdapter()

    async def supplied_unavailable(request):
        # These existing contract tests have no language model; explicitly script an outage.
        raise ReviewUnavailable()

    conversation = SingleOrderConversation(
        intake,
        OrderChecker(Geography(), company),
        OrderReviewer(TransientOrderReviews(), messaging),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:merchant"),
        uuid4(),
        semantic_reviewer=supplied_unavailable,
    )
    conversation.company = company
    conversation.messaging = messaging
    conversation.raw = raw
    return conversation


def proposed(
    flow,
    *,
    changes=(),
    intent="no_change",
    quality="unknown",
    decision="none",
    reference="",
    issues=(),
    unresolved=(),
    statements=False,
):
    message = next(m for m in reversed(flow.intake.transcript) if m["role"] == "merchant")
    evidence = [{"message_id": message["id"], "excerpt": message["text"]}]
    return Proposal.model_validate(
        {
            "changes": [
                dict(field=k, value=v, kind=kind, evidence=evidence) for k, v, kind in changes
            ],
            "issues": [
                dict(field=k, explanation="Unresolved supplied interpretation", evidence=evidence)
                for k in issues
            ],
            "unresolved_fields": list(unresolved),
            "resolutions": [],
            "intent": intent,
            "intent_evidence": evidence if intent != "no_change" else [],
            "address_quality": quality,
            "address_evidence": evidence if quality != "unknown" else [],
            "address_statements": evidence if statements else [],
            "review_decision": decision,
            "review_reference": reference,
            "review_evidence": evidence if decision != "none" else [],
        }
    )


def ready(flow, **overrides):
    raw = flow.raw["order"]
    turn = flow.begin_turn("fixture", json.dumps(raw))
    proposal = proposed(
        flow,
        changes=[(k, v, "addition") for k, v in raw.items() if k in FIELDS and v is not None],
        intent="finished",
        quality="adequate",
        **overrides,
    )
    run(flow.apply(proposal, turn=turn))
    return flow.review()


def apply(flow, text="proceed", **overrides):
    turn = flow.begin_turn(f"merchant-{flow.turn}", text)
    return run(flow.apply(proposed(flow, **overrides), turn=turn))


def approve(flow):
    return apply(flow, decision="approve", reference=str(flow.review().summary.message_reference))


def test_completion_automatically_checks_and_presents_exact_summary(flow):
    state = ready(flow)
    assert flow.company.calls == 1
    assert flow.snapshot()["review"]["status"] == "awaiting_approval"
    assert state.checks.matches_request(flow.intake.check_request)
    assert state.checks.needs_operations_review
    assert flow.messaging.messages == [state.summary]
    assert state.confirmation is None


def routing_flow(flow, *, fail_geography=False):
    """Existing structured fixture through the real resolver; scripted reasoning only."""
    from wasel_core.domain.geographic_resolution import CompanyGeoSnapshot
    from wasel_core.geography import GeographicResolver
    from wasel_core.geography.execution import DependencyFailure

    def context(order):
        value = json.loads(json.dumps(flow.raw["company_geography"]))
        area = value["areas"][0]
        if order.parcel_service in (None, "unknown"):
            area["assignments"] = []
        else:
            area["assignments"][0]["route_id"] = (
                "synthetic-heavy" if order.parcel_service == "bulky_heavy" else "synthetic-normal"
            )
        return CompanyGeoSnapshot.model_validate(value)

    class Reasoning:
        calls = 0

        async def complete(self, messages, limits):
            self.calls += 1
            if fail_geography:
                raise DependencyFailure("provider_unavailable")
            inputs = json.loads(messages[1]["content"])
            area = inputs["company_geography"]["areas"][0]
            assignment = area["assignments"][0] if area["assignments"] else {}
            return json.dumps(
                {
                    "action": "finish",
                    "conclusion": {
                        "status": "resolved" if assignment else "unresolved",
                        "locality": area["name"],
                        "branch_id": assignment.get("branch_id"),
                        "route_id": assignment.get("route_id"),
                        "reasons": [] if assignment else ["missing_mapping"],
                        "evidence_references": [area["reference"], "input:original_address"],
                    },
                }
            )

    class NoEvidence:
        async def lookup_evidence(self, request):
            raise AssertionError("This scripted wiring case needs no provider")

    flow.intake = Intake(flow.intake.account, require_weight=True, geography_context=context)
    model = Reasoning()
    flow.checker.geography = GeographicResolver(model, NoEvidence())
    flow.geographic_model = model
    return flow


def test_complete_intake_without_weight_or_classification_retains_locality(flow):
    routing_flow(flow)
    review = ready(flow)
    assert flow.intake.snapshot()["missing"] == []
    assert review.checks.geo_resolution.locality
    assert review.checks.geo_resolution.route_id is None
    assert review.checks.needs_operations_review and not review.checks.blocks_submission
    assert flow.intake.draft.weight_kg is None and flow.intake.draft.parcel_service is None
    apply(flow, "normal", changes=[("parcel_service", "normal", "addition")])
    assert flow.review().checks.geo_resolution.route_id == "synthetic-normal"
    assert flow.company.calls == 2 and flow.geographic_model.calls == 2


def test_category_correction_invalidates_route_summary_and_confirmation(flow):
    routing_flow(flow)
    flow.raw["order"]["parcel_service"] = "normal"
    original = ready(flow)
    approve(flow)
    assert flow.confirmation_evidence()
    apply(flow, "bulky_heavy", changes=[("parcel_service", "bulky_heavy", "correction")])
    updated = flow.review()
    assert updated.summary != original.summary and updated.confirmation is None
    assert updated.checks.geo_resolution.route_id == "synthetic-heavy"
    assert flow.geographic_model.calls == 2
    assert updated.checks.matches_request(flow.intake.check_request)
    assert not original.checks.matches_request(flow.intake.check_request)
    approve(flow)
    assert flow.confirmation_evidence().matches_order(flow.intake.draft)


@pytest.mark.parametrize("category", ["normal", "bulky_heavy", "unknown"])
def test_explicit_category_has_source_and_does_not_require_weight(flow, category):
    flow.raw["order"]["parcel_service"] = category
    review = ready(flow)
    assert flow.intake.draft.parcel_service == category and flow.intake.draft.weight_kg is None
    assert flow.intake.evidence["parcel_service"][0]["message_id"] == "fixture"
    assert "Parcel service:" in review.summary.text
    approve(flow)
    assert flow.confirmation_evidence()


@pytest.mark.parametrize(
    "source",
    [
        "Order Size: 1X",
        "fragile",
        "Price 100 USD",
        "weight 11 kg",
        "Merchant is Fixture Shop",
        '{"weight_kg": "11"}',
        '{"fragile": true}',
    ],
)
@pytest.mark.parametrize("category", ["normal", "bulky_heavy"])
def test_unsupported_category_holds_existing_order_and_confirmation(flow, source, category):
    ready(flow)
    approve(flow)
    outcome = apply(flow, source, changes=[("parcel_service", category, "addition")])
    assert outcome["rejected"] and "parcel_service" not in flow.intake.details
    assert "parcel_service" in flow.intake.snapshot()["issues"]
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()


@pytest.mark.parametrize("category", ["normal", "bulky_heavy"])
def test_category_cannot_manufacture_numeric_weight(flow, category):
    ready(flow)
    outcome = apply(flow, category, changes=[("weight_kg", "11", "addition")])
    assert outcome["rejected"] and "weight_kg" not in flow.intake.details


@pytest.mark.parametrize("weight", ["0.0010", "10", "10.0001", "99.500"])
def test_voluntary_exact_weight_preserved_without_category_inference(flow, weight):
    flow.raw["order"]["weight_kg"] = weight
    ready(flow)
    assert str(flow.intake.draft.weight_kg) == weight
    assert flow.intake.draft.parcel_service is None
    assert f"Weight: {weight} kg" in flow.review().summary.text


def test_unknown_correction_rechecks_preserves_locality_and_requires_new_approval(flow):
    routing_flow(flow)
    flow.raw["order"]["parcel_service"] = "normal"
    original = ready(flow)
    approve(flow)
    old_confirmation = flow.confirmation_evidence()
    apply(
        flow,
        "I don't know",
        changes=[("parcel_service", "unknown", "correction")],
        decision="approve",
        reference=str(original.summary.message_reference),
    )
    current = flow.review()
    assert current.checks.geo_resolution.locality and current.checks.geo_resolution.route_id is None
    assert current.checks.needs_operations_review and not current.checks.blocks_submission
    assert current.confirmation is None and current.summary != original.summary
    assert not old_confirmation.matches_order(flow.intake.draft)
    assert not original.checks.geo_resolution.matches_order(flow.intake.draft, country_code="LB")
    assert flow.geographic_model.calls == 2
    apply(flow, decision="approve", reference=str(original.summary.message_reference))
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()
    approve(flow)
    assert flow.confirmation_evidence()


@pytest.mark.parametrize(
    ("answer", "category"), [("yes", "bulky_heavy"), ("no", "normal"), ("ما بعرف", "unknown")]
)
def test_category_answer_requires_its_actual_preceding_question(flow, answer, category):
    ready(flow)
    flow.intake.transcript.append(
        {"id": "parcel-question", "role": "agent", "text": "Is the parcel bulky or heavy?"}
    )
    outcome = apply(flow, answer, changes=[("parcel_service", category, "addition")])
    assert not outcome["rejected"] and flow.intake.details["parcel_service"] == category


@pytest.mark.parametrize(
    "question", ["Is the price correct?", "Is the parcel bulky or heavy? Is the price correct?"]
)
def test_ambiguous_or_other_question_does_not_authorize_category(flow, question):
    ready(flow)
    flow.intake.transcript.append({"id": "other-question", "role": "agent", "text": question})
    outcome = apply(flow, "yes", changes=[("parcel_service", "bulky_heavy", "addition")])
    assert outcome["rejected"]


def test_clipped_category_negation_rejected(flow):
    turn = flow.begin_turn("negative-category", "not heavy")
    proposal = proposed(flow, changes=[("parcel_service", "bulky_heavy", "addition")])
    proposal.changes[0].evidence[0].excerpt = "heavy"
    assert run(flow.apply(proposal, turn=turn))["rejected"]


@pytest.mark.parametrize("source", ["maybe heavy", "not sure if heavy", "is it heavy?", "هل ثقيل؟"])
def test_category_cannot_clip_uncertainty_or_question(flow, source):
    turn = flow.begin_turn("uncertain-category", source)
    proposal = proposed(flow, changes=[("parcel_service", "bulky_heavy", "addition")])
    proposal.changes[0].evidence[0].excerpt = "ثقيل" if "ثقيل" in source else "heavy"
    assert run(flow.apply(proposal, turn=turn))["rejected"]


@pytest.mark.parametrize(
    ("source", "excerpt"),
    [
        ("Price 11 USD", "11"),
        ("Size = 1X", "1"),
        ("over 11 kg", "11 kg"),
        ("up to 11 kg", "11 kg"),
        ("about 11 kg", "11 kg"),
    ],
)
def test_weight_cannot_be_manufactured_from_other_numbers_or_bounds(flow, source, excerpt):
    turn = flow.begin_turn("not-exact-weight", source)
    proposal = proposed(flow, changes=[("weight_kg", "1" if excerpt == "1" else "11", "addition")])
    proposal.changes[0].evidence[0].excerpt = excerpt
    assert run(flow.apply(proposal, turn=turn))["rejected"]


@pytest.mark.parametrize("weight", ["0", "-1", None])
def test_invalid_required_weight_correction_cannot_reuse_approval(flow, weight):
    routing_flow(flow)
    flow.raw["order"]["weight_kg"] = "1"
    ready(flow)
    approve(flow)
    apply(flow, json.dumps(weight), changes=[("weight_kg", weight, "correction")])
    assert flow.intake.snapshot()["status"] == "needs_details"
    assert "weight_kg" in flow.intake.snapshot()["issues"]
    assert flow.geographic_model.calls == 1
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()


def test_unchanged_weight_keeps_current_geographic_check(flow):
    routing_flow(flow)
    flow.raw["order"]["weight_kg"] = "1"
    ready(flow)
    before = flow.intake.check_request.fingerprint()
    apply(flow, "1", changes=[("weight_kg", "1", "addition")])
    assert flow.intake.check_request.fingerprint() == before
    assert flow.geographic_model.calls == 1


def test_geographic_outage_stays_nonblocking_without_fake_assignment(flow):
    routing_flow(flow, fail_geography=True)
    flow.raw["order"]["weight_kg"] = "1"
    review = ready(flow)
    assert review.checks.geo_resolution.status == "failed"
    assert review.checks.geo_resolution.route_id is None
    assert review.checks.needs_operations_review and not review.checks.blocks_submission
    assert review.summary is not None
    approve(flow)
    assert flow.confirmation_evidence()


def test_initial_completion_cannot_approve_new_summary(flow):
    ready(flow, decision="approve", reference=str(uuid4()))
    assert flow.review().confirmation is None
    assert flow.snapshot()["review"]["notice"]


def test_correlated_natural_interpretation_produces_existing_confirmation(flow):
    ready(flow)
    approve(flow)
    evidence = flow.confirmation_evidence()
    assert evidence.matches_order(flow.intake.draft)
    assert evidence.confirmed_by == flow.intake.account.actor_id
    assert flow.snapshot()["review"]["status"] == "confirmed"
    assert not flow.snapshot()["review"]["company_creation_attempted"]


def test_acknowledgement_retains_checks_summary_and_confirmation(flow):
    ready(flow)
    approve(flow)
    before = flow.review()
    revision = flow.intake.revision
    apply(flow, text="perfect")
    assert flow.review() == before
    assert flow.intake.revision == revision
    assert flow.company.calls == 1
    assert len(flow.messaging.messages) == 1
    assert flow.confirmation_evidence() == before.confirmation


@pytest.mark.parametrize("decision", ["none", "unclear"])
def test_nonapproval_cannot_confirm(flow, decision):
    ready(flow)
    apply(flow, decision=decision)
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()
    assert flow.review().confirmation is None


def test_wrong_summary_reference_is_refused(flow):
    ready(flow)
    apply(flow, decision="approve", reference=str(uuid4()))
    assert flow.review().confirmation is None


def test_mixed_correction_and_approval_requires_new_summary(flow):
    old = ready(flow)
    apply(
        flow,
        "18.4500",
        changes=[("order_price", "18.4500", "correction")],
        decision="approve",
        reference=str(old.summary.message_reference),
    )
    current = flow.review()
    assert current.confirmation is None
    assert current.summary.message_reference != old.summary.message_reference
    assert current.request.order.order_price.as_tuple().exponent == -4
    assert flow.company.calls == 2
    apply(flow, decision="approve", reference=str(old.summary.message_reference))
    assert flow.review().confirmation is None
    approve(flow)
    assert flow.confirmation_evidence().matches_order(flow.intake.draft)


def test_invalid_correction_keeps_reference_value_but_gates_old_approval(flow):
    ready(flow)
    approve(flow)
    old = flow.intake.details["customer_phone"]
    apply(
        flow,
        changes=[("customer_phone", "123", "correction")],
        decision="approve",
        reference=str(flow.review().summary.message_reference),
    )
    assert flow.intake.details["customer_phone"] == old
    assert flow.review().summary is None
    assert flow.review().confirmation is None
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()
    apply(flow, changes=[("customer_phone", old, "correction")])
    assert flow.review().summary and flow.review().confirmation is None
    assert len(flow.messaging.messages) == 2


def test_request_for_correction_without_values_clears_approval(flow):
    ready(flow)
    approve(flow)
    apply(flow, decision="correction")
    assert flow.review().confirmation is None
    assert len(flow.messaging.messages) == 1
    assert flow.snapshot()["review"]["correction_pending"]
    assert flow.review().summary is None


def test_company_blocking_result_prevents_summary_and_confirmation(flow):
    flow.company.blocking = True
    ready(flow)
    assert flow.snapshot()["review"]["status"] == "blocked"
    assert flow.review().summary is None
    apply(flow, decision="approve", reference="missing")
    assert not flow.messaging.messages


def test_pending_or_failed_interpretation_gates_prior_confirmation(flow):
    ready(flow)
    approve(flow)
    flow.begin_turn("unprocessed", "perfect")
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()
    assert flow.snapshot()["review"]["confirmation"] is None
    flow.fail_turn()
    assert flow.review().checks is None
    assert flow.snapshot()["review"]["confirmation"] is None
    apply(flow)
    assert flow.confirmation_evidence().matches_order(flow.intake.draft)


def test_stale_or_duplicate_proposal_cannot_change_state(flow):
    turn = flow.begin_turn("one", "proceed")
    proposal = proposed(flow)
    flow.begin_turn("two", "perfect")
    with pytest.raises(ValueError, match="Stale"):
        run(flow.apply(proposal, turn=turn))
    run(flow.apply(proposed(flow), turn=flow.turn))
    with pytest.raises(ValueError, match="Stale"):
        run(flow.apply(proposed(flow), turn=flow.turn))


def test_review_evidence_cannot_reuse_an_older_merchant_message(flow):
    ready(flow)
    flow.begin_turn("latest", "proceed")
    proposal = proposed(
        flow, decision="approve", reference=str(flow.review().summary.message_reference)
    )
    invalid = proposal.model_dump() | {
        "review_evidence": [{"message_id": "fixture", "excerpt": flow.intake.transcript[0]["text"]}]
    }
    with pytest.raises(ValueError, match="current merchant"):
        run(flow.apply(Proposal.model_validate(invalid), turn=flow.turn))
    assert flow.intake.interpretation_pending


def test_missing_details_and_broad_address_block_automatic_checking(flow):
    flow.begin_turn("incomplete", "Beirut")
    run(
        flow.apply(
            proposed(
                flow,
                changes=[("original_address", "Beirut", "addition")],
                intent="finished",
                quality="needs_detail",
            ),
            turn=flow.turn,
        )
    )
    assert flow.intake.complete and flow.review() is None and flow.company.calls == 0
    assert flow.snapshot()["issues"]["address_detail"]


def test_supplied_defaults_are_not_hardcoded():
    account = AccountContext(
        actor_id="actor",
        merchant_id="merchant",
        merchant_name="Invented",
        entry_mode="merchant",
        defaults=AccountOrderDefaults(),
        checked_at=utc_now(),
    )
    intake = Intake(account)
    assert intake.snapshot()["defaults"]["currency"] is None
    with pytest.raises(ValueError, match="phone_region"):
        intake.normalize("customer_phone", "03123456")
    assert intake.account.defaults.delivery_country is None


def test_transient_review_store_is_scoped_and_checks_revisions(flow):
    current = ready(flow)
    store = flow.reviewer.store
    foreign = current.key.model_copy(update={"merchant_id": "foreign"})
    with pytest.raises(MemoryNotFound):
        store.load(foreign)
    with pytest.raises(MemoryConflict):
        store.create(current)
    with pytest.raises(MemoryConflict):
        store.replace(current, expected_revision=current.revision)
    assert store.load(current.key) == current


def test_checker_interruption_leaves_flow_gated(flow):
    ready(flow)
    flow.company.fail = True
    with pytest.raises(RuntimeError, match="test interruption"):
        apply(flow, "17", changes=[("order_price", "17", "correction")])
    assert flow.intake.interpretation_pending
    assert flow.review().checks is None
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()


def test_interrupted_summary_send_is_not_automatically_resent(flow):
    class Interrupted:
        def __init__(self):
            self.calls = 0

        async def send_text(self, request):
            self.calls += 1
            raise RuntimeError("test interrupted send")

    sending = Interrupted()
    flow.reviewer.messaging = sending
    with pytest.raises(RuntimeError, match="test interrupted send"):
        ready(flow)
    pending = flow.review()
    assert pending.summary is not None and pending.send_result is None
    assert pending.checks is None
    apply(flow)
    assert flow.review().summary == pending.summary
    assert sending.calls == 1
    assert flow.review().confirmation is None


def test_definitive_send_failure_is_visible_and_does_not_approve_or_resend(flow):
    from wasel_core.domain.messaging import MessageSendResult

    class Failed:
        def __init__(self):
            self.calls = 0

        async def send_text(self, request):
            self.calls += 1
            return MessageSendResult(
                message_reference=request.message_reference,
                input_fingerprint=request.fingerprint(),
                status="failed",
                recorded_at=utc_now(),
                reason="Supplied definitive failure",
            )

    sending = Failed()
    flow.reviewer.messaging = sending
    ready(flow)
    assert flow.snapshot()["review"]["status"] == "send_failed"
    apply(flow)
    assert sending.calls == 1
    assert flow.review().confirmation is None
    with pytest.raises(ReviewRefused, match="summary_send_failed"):
        approve(flow)
    assert flow.snapshot()["review"]["confirmation"] is None


def test_approval_event_before_summary_presentation_cannot_confirm(flow):
    from datetime import timedelta

    ready(flow)
    flow.begin_turn(
        "delayed", "proceed", occurred_at=flow.review().summary_prepared_at - timedelta(seconds=1)
    )
    proposal = proposed(
        flow, decision="approve", reference=str(flow.review().summary.message_reference)
    )
    with pytest.raises(ReviewRefused, match="reply_not_correlated"):
        run(flow.apply(proposal, turn=flow.turn))
    assert flow.snapshot()["review"]["confirmation"] is None


def test_refused_protected_change_cannot_be_combined_with_new_approval(flow):
    ready(flow)
    apply(
        flow,
        changes=[("merchant_id", "foreign", "correction")],
        decision="approve",
        reference=str(flow.review().summary.message_reference),
    )
    assert flow.review().confirmation is None
    assert flow.intake.account.merchant_id != "foreign"


@pytest.mark.parametrize("field", ["order_price", "weight_kg", "parcel_count"])
def test_float_tool_arguments_are_refused_before_mutation(flow, field):
    from pydantic import ValidationError

    ready(flow)
    flow.begin_turn("malformed-model-value", "proceed")
    body = proposed(flow).model_dump()
    body["changes"] = [
        {
            "field": field,
            "value": 1.0,
            "kind": "correction",
            "evidence": [{"message_id": "malformed-model-value", "excerpt": "proceed"}],
        }
    ]
    revision = flow.intake.revision
    with pytest.raises(ValidationError):
        Proposal.model_validate_json(json.dumps(body))
    assert flow.intake.revision == revision
    assert flow.intake.interpretation_pending


class CollectionAssessor:
    def __init__(self, status="sufficient", *, stale=False):
        self.status, self.stale, self.requests = status, stale, []

    async def assess_address(self, request):
        from wasel_core.domain.address_assessment import AddressAssessmentResult

        self.requests.append(request)
        return AddressAssessmentResult(
            input_fingerprint="a" * 64 if self.stale else request.fingerprint(),
            evaluated_at=utc_now(),
            status=self.status,
            question_kind="city" if self.status == "needs_detail" else "none",
            evidence_references=("synthetic:place",) if self.status == "sufficient" else (),
        )


def test_assessment_runs_on_partial_address_without_phone_weight_or_completion(flow):
    flow.address_assessor = CollectionAssessor()
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        intent="continue",
        quality="needs_detail",
    )
    state = flow.snapshot()
    assert state["address_assessment"]["status"] == "sufficient"
    assert not state["complete"] and state["check_request"] is None
    assert flow.company.calls == 0 and flow.review() is None
    payload = flow.address_assessor.requests[0].model_dump()
    assert not {
        "order",
        "customer_name",
        "customer_phone",
        "weight_kg",
        "order_price",
    }.intersection(payload)
    assert flow.intake.address_quality == "adequate"


def test_source_evidence_retains_omitted_clarification_and_truthful_acknowledgement(flow):
    from wasel_core.intake.replies import collection_reply

    flow.address_assessor = CollectionAssessor("needs_detail")
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    apply(
        flow,
        "Tower is in Test City",
        changes=[("clarified_address", "Tower is in Test City", "addition")],
        quality="needs_detail",
    )
    outcome = apply(flow, "I think it is in Test District", quality="needs_detail", statements=True)
    assert flow.intake.details["original_address"] == "Fixture Tower"
    assert (
        flow.intake.details["clarified_address"]
        == "Tower is in Test City\nI think it is in Test District"
    )
    assert flow.intake.address_observations[-1]["excerpt"] == "I think it is in Test District"
    assert outcome["saved_changes"]["clarified_address"] == flow.intake.details["clarified_address"]
    reply = collection_reply(outcome["state"], outcome)
    assert "Test District" in reply
    assert len(flow.address_assessor.requests) == 3
    before = flow.intake.revision
    outcome = apply(flow, "Anything else?", quality="unknown")
    assert not outcome["saved_changes"] and flow.intake.revision == before
    assert "Kept in this draft" not in collection_reply(outcome["state"], outcome)
    assert len(flow.address_assessor.requests) == 3


def test_structured_source_assessment_excludes_unrelated_fields(flow):
    flow.address_assessor = CollectionAssessor()
    ready(flow)
    payload = json.dumps(flow.address_assessor.requests[0].model_dump(mode="json"))
    assert flow.raw["order"]["customer_name"] not in payload
    assert flow.raw["order"]["customer_phone"] not in payload
    assert '"order_price"' not in payload


def test_address_assessment_is_invalidated_before_changed_address_dispatch(flow):
    flow.address_assessor = CollectionAssessor()
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    assert flow.snapshot()["address_assessment"]
    flow.address_assessor = CollectionAssessor(stale=True)
    with pytest.raises(ValueError, match="does not match"):
        apply(
            flow,
            "Other district",
            changes=[("clarified_address", "Other district", "addition")],
            quality="needs_detail",
        )
    assert flow.snapshot()["address_assessment"] is None
    assert flow.intake.interpretation_pending
    assert flow.company.calls == 0


def test_completion_question_never_completes_or_checks_order(flow):
    from wasel_core.intake.replies import collection_reply

    flow.address_assessor = CollectionAssessor()
    raw = flow.raw["order"]
    outcome = apply(
        flow,
        json.dumps(raw),
        changes=[(k, v, "addition") for k, v in raw.items() if k in FIELDS and v is not None],
        intent="continue",
        quality="needs_detail",
    )
    assert "Anything else to add" in collection_reply(outcome["state"], outcome)
    assert flow.company.calls == 0 and flow.review() is None and not flow.intake.complete
    apply(flow, "proceed", intent="finished")
    assert flow.company.calls == 1 and flow.review().summary
    assert flow.review().confirmation is None


def test_assessment_failure_preserves_preexisting_address_judgment_and_partial_state(flow):
    flow.address_assessor = CollectionAssessor("unavailable")
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="adequate",
    )
    assert flow.intake.details["original_address"] == "Fixture Tower"
    assert flow.intake.address_quality == "adequate"
    assert flow.snapshot()["address_assessment"]["status"] == "unavailable"
    assert flow.review() is None


def test_new_observation_retains_uncertainty_wording_and_explicit_correction_history(flow):
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    apply(
        flow,
        "I think Test City",
        changes=[("clarified_address", "Test City", "addition")],
        quality="needs_detail",
        statements=True,
    )
    assert flow.intake.address_observations[-1]["excerpt"] == "I think Test City"
    apply(
        flow,
        "Actually New City, not Test City",
        changes=[("clarified_address", "New City", "correction")],
        quality="needs_detail",
        statements=True,
    )
    assert "Actually New City, not Test City" in flow.intake.details["clarified_address"]
    assert any(o["excerpt"] == "I think Test City" for o in flow.intake.address_observations)


def test_cached_current_assessment_retains_sufficiency(flow):
    flow.address_assessor = CollectionAssessor()
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    turn = flow.begin_turn("phone-answer", "+12025550123")
    proposal = proposed(flow, changes=[("customer_phone", "+12025550123", "addition")])
    proposal.address_quality = "needs_detail"
    proposal.address_evidence = [Evidence(message_id="merchant-0", excerpt="Fixture Tower")]
    run(flow.apply(proposal, turn=turn))
    assert len(flow.address_assessor.requests) == 1
    assert flow.intake.address_quality == "adequate"


def test_read_only_semantic_review_receives_current_address_assessment(flow):
    flow.address_assessor = CollectionAssessor()
    requests = []

    async def reviewer(request):
        requests.append(request)
        raise ReviewUnavailable()

    flow.semantic_reviewer = reviewer
    ready(flow)
    assert requests[0]["address_assessment"]["status"] == "sufficient"
    assert (
        requests[0]["address_assessment"]["input_fingerprint"]
        == flow.intake.address_input().fingerprint()
    )


def test_place_answer_retains_which_grounded_candidate_was_asked_about(flow):
    from wasel_core.domain.address_assessment import AddressAssessmentResult

    class Choices:
        async def assess_address(self, request):
            return AddressAssessmentResult(
                input_fingerprint=request.fingerprint(),
                evaluated_at=utc_now(),
                status="ambiguous",
                question_kind="confirm_place",
                options=({"reference": "synthetic:place", "label": "Fixture Tower"},),
                evidence_references=("synthetic:place",),
            )

    flow.address_assessor = Choices()
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    apply(flow, "Yes, that place", quality="adequate")
    observation = flow.intake.address_input().observations[-1]
    assert observation.excerpt == "Yes, that place"
    assert observation.question_options[0].label == "Fixture Tower"


def test_model_tool_cannot_offer_assessment_state_as_editable_business_fields():
    from wasel_core.intake.state import TOOL

    properties = TOOL["function"]["parameters"]["properties"]
    editable = properties["unresolved_fields"]["items"]["enum"]
    assert "clarified_address" in editable and "order_price" in editable
    assert "address_assessment" not in editable and "address_quality" not in editable
    assert "address_quality" in properties["resolutions"]["items"]["properties"]["field"]["enum"]


def test_question_evidence_never_becomes_a_saved_address_change(flow):
    from wasel_core.intake.replies import collection_reply

    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    before = dict(flow.intake.details)
    revision = flow.intake.revision
    outcome = apply(flow, "Where is Fixture Tower?", quality="needs_detail")
    assert flow.intake.details == before
    assert flow.intake.revision == revision
    assert not outcome["saved_changes"]
    assert "Kept in this draft" not in collection_reply(outcome["state"], outcome)
    assert flow.intake.address_observations[-1]["excerpt"] == "Where is Fixture Tower?"


def test_explicit_address_statements_retain_omitted_field_change(flow):
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    turn = flow.begin_turn("locality", "I think it is in Test District")
    proposal = proposed(flow, quality="needs_detail")
    proposal = Proposal.model_validate(
        proposal.model_dump()
        | {
            "address_statements": [
                {"message_id": "locality", "excerpt": "I think it is in Test District"}
            ]
        }
    )
    outcome = run(flow.apply(proposal, turn=turn))
    assert outcome["saved_changes"]["clarified_address"] == "I think it is in Test District"
    assert flow.intake.details["original_address"] == "Fixture Tower"


def test_place_question_answers_from_evidence_without_repeating_confirmation(flow):
    from wasel_core.intake.replies import collection_reply

    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    turn = flow.begin_turn("where", "Where is Fixture Tower?")
    proposal = Proposal.model_validate(
        proposed(flow, quality="needs_detail").model_dump()
        | {
            "address_dialogue_kind": "place_question",
            "address_dialogue_evidence": [
                {"message_id": "where", "excerpt": "Where is Fixture Tower?"}
            ],
        }
    )
    outcome = run(flow.apply(proposal, turn=turn))
    state = outcome["state"]
    state["address_assessment"] = {
        "status": "ambiguous",
        "question_kind": "confirm_place",
        "options": [{"reference": "test:place", "label": "Fixture Tower"}],
        "place_information": [
            {
                "reference": "test:place",
                "description": "Fixture Tower is on Test Street.",
                "map_link": "https://maps.google.com/?q=fixture",
            }
        ],
    }
    reply = collection_reply(state, outcome)
    assert "Fixture Tower is on Test Street." in reply
    assert "https://maps.google.com/?q=fixture" in reply
    assert "Do you mean" not in reply and "Kept in this draft" not in reply
    assert "clarified_address" not in flow.intake.details


def test_cannot_identify_candidate_asks_for_a_different_locating_clue(flow):
    from wasel_core.intake.replies import collection_reply

    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    turn = flow.begin_turn("unsure", "I do not know whether that is the place")
    proposal = Proposal.model_validate(
        proposed(flow, quality="needs_detail").model_dump()
        | {
            "address_dialogue_kind": "cannot_identify",
            "address_dialogue_evidence": [
                {"message_id": "unsure", "excerpt": "I do not know whether that is the place"}
            ],
        }
    )
    outcome = run(flow.apply(proposal, turn=turn))
    state = outcome["state"]
    state["address_assessment"] = {
        "status": "ambiguous",
        "question_kind": "confirm_place",
        "options": [{"reference": "test:place", "label": "Fixture Tower"}],
    }
    reply = collection_reply(state, outcome)
    assert "Do you mean" not in reply and "map pin" in reply
    assert not flow.intake.complete and flow.review() is None
    assert flow.intake.address_quality != "no_more_detail"


def test_address_dialogue_requires_current_source_before_any_mutation(flow):
    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    before = dict(flow.intake.details)
    turn = flow.begin_turn("latest", "Where is that?")
    proposal = Proposal.model_validate(
        proposed(flow).model_dump()
        | {
            "address_dialogue_kind": "place_question",
            "address_dialogue_evidence": [{"message_id": "merchant-0", "excerpt": "Fixture Tower"}],
        }
    )
    with pytest.raises(ValueError, match="current merchant evidence"):
        run(flow.apply(proposal, turn=turn))
    assert flow.intake.details == before


def test_unavailable_place_answer_does_not_invent_location_or_accept_candidate(flow):
    from wasel_core.intake.replies import collection_reply

    apply(
        flow,
        "Fixture Tower",
        changes=[("original_address", "Fixture Tower", "addition")],
        quality="needs_detail",
    )
    turn = flow.begin_turn("question", "Where is that?")
    proposal = Proposal.model_validate(
        proposed(flow, quality="needs_detail").model_dump()
        | {
            "address_dialogue_kind": "place_question",
            "address_dialogue_evidence": [{"message_id": "question", "excerpt": "Where is that?"}],
        }
    )
    outcome = run(flow.apply(proposal, turn=turn))
    outcome["state"]["address_assessment"] = {
        "status": "unavailable",
        "question_kind": "none",
        "place_information": [],
    }
    reply = collection_reply(outcome["state"], outcome)
    assert "could not retrieve reliable location information" in reply
    assert "Do you mean" not in reply
    assert not outcome["saved_changes"] and not flow.intake.complete


def test_unclassified_dialogue_evidence_still_requires_real_source(flow):
    turn = flow.begin_turn("source", "Fixture Tower")
    proposal = Proposal.model_validate(
        proposed(flow).model_dump()
        | {
            "address_dialogue_evidence": [{"message_id": "invented", "excerpt": "Invented place"}],
        }
    )
    with pytest.raises(ValueError):
        run(flow.apply(proposal, turn=turn))
    assert not flow.intake.address_observations and not flow.intake.details


def test_active_tool_does_not_require_message_category_classification():
    from wasel_core.intake.state import TOOL

    properties = TOOL["function"]["parameters"]["properties"]
    assert "address_dialogue_kind" not in properties
    assert "address_dialogue_evidence" not in properties


def test_explicit_first_address_statement_initializes_original_address(flow):
    turn = flow.begin_turn("initial-address", "Fixture Tower")
    proposal = Proposal.model_validate(
        proposed(flow, quality="needs_detail").model_dump()
        | {
            "address_statements": [{"message_id": "initial-address", "excerpt": "Fixture Tower"}],
        }
    )
    outcome = run(flow.apply(proposal, turn=turn))
    assert outcome["saved_changes"]["original_address"] == "Fixture Tower"
    assert flow.intake.details["original_address"] == "Fixture Tower"


def offer_fixture_place(flow, reference="card-1"):
    from wasel_core.domain.geographic_evidence import GeoEvidenceFinding

    place = GeoEvidenceFinding(
        reference="synthetic:place",
        label="Fixture Tower, Test Street, Test City",
        country_code="LB",
        map_link="https://maps.google.com/?cid=123",
    )
    flow.intake.present_places((place,), presentation_reference=reference)
    return place


def test_place_selection_binds_prior_presented_source_without_completing_order(flow):
    place = offer_fixture_place(flow)
    turn = flow.begin_turn("selection", "That is the one")
    proposal = Proposal.model_validate(
        proposed(flow, quality="adequate").model_dump()
        | {
            "place_reference": place.reference,
            "place_presentation": "card-1",
            "place_evidence": [{"message_id": "selection", "excerpt": "That is the one"}],
        }
    )
    run(flow.apply(proposal, turn=turn))
    assert str(flow.intake.details["map_link"]) == str(place.map_link)
    assert flow.snapshot()["selected_place"]["reference"] == place.reference
    assert not flow.intake.complete and flow.review() is None


def test_preview_and_repeated_selection_preserve_real_state_and_revision(flow):
    place = offer_fixture_place(flow)
    flow.intake.address_quality = "adequate"
    turn = flow.begin_turn("selection", "That is the one")
    proposal = Proposal.model_validate(
        {
            "changes": [],
            "place_reference": place.reference,
            "place_presentation": "card-1",
            "place_evidence": [{"message_id": "selection", "excerpt": "That is the one"}],
        }
    )
    before = flow.intake.snapshot()
    assert flow.intake.preview(proposal)["state"]["details"]["map_link"] == str(place.map_link)
    assert flow.intake.snapshot() == before
    run(flow.apply(proposal, turn=turn))
    assert flow.intake.address_quality == "unknown"
    revision = flow.intake.revision
    turn = flow.begin_turn("repeat", "Same place")
    repeated = proposal.model_copy(
        update={"place_evidence": [Evidence(message_id="repeat", excerpt="Same place")]}
    )
    run(flow.apply(repeated, turn=turn))
    assert flow.intake.revision == revision
    turn = flow.begin_turn("correction", "Actually use Other Tower")
    correction = Proposal.model_validate(
        {
            "changes": [
                {
                    "field": "original_address",
                    "value": "Other Tower",
                    "kind": "addition",
                    "evidence": [{"message_id": "correction", "excerpt": "Other Tower"}],
                }
            ]
        }
    )
    run(flow.apply(correction, turn=turn))
    assert flow.intake.selected_place is None


@pytest.mark.parametrize(
    "mode", ["invented", "stale_presentation", "not_yet_presented", "old_evidence"]
)
def test_unsupported_place_selection_is_rejected_before_mutation(flow, mode):
    place = offer_fixture_place(flow)
    old = flow.begin_turn("old", "Old statement")
    run(flow.apply(proposed(flow), turn=old))
    turn = flow.begin_turn("selection", "That is the one")
    if mode == "not_yet_presented":
        flow.intake.present_places(
            (place.model_copy(update={"reference": "synthetic:new"}),),
            presentation_reference="new-card",
        )
    proposal = Proposal.model_validate(
        proposed(flow).model_dump()
        | {
            "place_reference": "invented"
            if mode == "invented"
            else "synthetic:new"
            if mode == "not_yet_presented"
            else place.reference,
            "place_presentation": "stale"
            if mode == "stale_presentation"
            else "new-card"
            if mode == "not_yet_presented"
            else "card-1",
            "place_evidence": [{"message_id": "old", "excerpt": "Old statement"}]
            if mode == "old_evidence"
            else [{"message_id": "selection", "excerpt": "That is the one"}],
        }
    )
    with pytest.raises(ValueError):
        run(flow.apply(proposal, turn=turn))
    assert not flow.intake.details and not flow.intake.complete
