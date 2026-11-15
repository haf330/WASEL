"""Exact-source audit gates using existing structured fixtures, not NLP tests."""

import pytest
from test_single_order_intake import apply, approve, proposed, ready  # noqa: F401
from test_single_order_intake import flow as intake_flow

from wasel_core.checking import ReviewRefused
from wasel_core.intake.semantic import AUDIT_FIELDS, AuditReport, ReviewUnavailable

flow = intake_flow


def report(request, field=None):
    return AuditReport.model_validate(
        {
            "input_fingerprint": request["input_fingerprint"],
            "fields": [
                {
                    "field": name,
                    "verdict": "contradicted" if name == field else "supported",
                    "source": "trusted_context",
                    "evidence": [],
                    "explanation": "Scripted reference verdict, not model reasoning",
                }
                for name in AUDIT_FIELDS
            ],
            "omissions": [],
        }
    )


def test_audit_precedes_checking_and_send(flow):
    async def audit(request):
        assert flow.company.calls == 0
        assert not flow.messaging.messages
        assert request["conversation"][0]["id"] == "fixture"
        assert request["change_history"]
        return report(request)

    flow.semantic_reviewer = audit
    ready(flow)
    assert flow.snapshot()["semantic_review"]["status"] == "passed"
    assert flow.review().summary


def test_later_approval_and_ack_are_reviewed_without_order_churn(flow):
    calls = []

    async def audit(request):
        calls.append(request["input_fingerprint"])
        return report(request)

    flow.semantic_reviewer = audit
    ready(flow)
    before = flow.intake.snapshot()
    approve(flow)
    evidence = flow.confirmation_evidence()
    apply(flow, text="perfect")
    assert len(calls) == 3 and len(set(calls)) == 3
    assert flow.intake.revision == before["revision"]
    assert flow.intake.snapshot()["check_request"] == before["check_request"]
    assert flow.confirmation_evidence() == evidence


def test_semantic_finding_blocks_summary_and_confirmation(flow):
    async def audit(request):
        return report(request, "order_price")

    flow.semantic_reviewer = audit
    ready(flow)
    assert flow.company.calls == 0
    assert not flow.review()
    assert flow.snapshot()["status"] == "needs_details"
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()


def test_only_one_repair_and_recheck_then_hold(flow):
    audits, repairs = [], []

    async def audit(request):
        audits.append(request)
        return report(request, "fragile")

    async def repair(request, result):
        repairs.append(result)
        return proposed(flow)

    flow.semantic_reviewer, flow.repair = audit, repair
    ready(flow)
    assert len(audits) == 2 and len(repairs) == 1
    assert flow.semantic_hold and not flow.review()


def test_successful_repair_allows_summary_but_not_same_turn_approval(flow):
    # A later evidenced price was omitted by the first proposal. The semantic
    # repair must cite that actual new source rather than invent a fixture price.
    flow.raw["order"]["order_price"] = "19"
    old = ready(flow)
    audits = []

    async def audit(request):
        audits.append(request)
        return report(request, "order_price" if len(audits) == 1 else None)

    async def repair(request, result):
        return proposed(flow, changes=[("order_price", "12.30", "correction")])

    flow.semantic_reviewer, flow.repair = audit, repair
    apply(flow, "12.30", decision="approve", reference=str(old.summary.message_reference))
    assert len(audits) == 2
    assert flow.intake.details["order_price"] == "12.30"
    assert flow.review().summary and not flow.review().confirmation


def test_outage_continues_only_without_existing_findings(flow):
    async def audit(request):
        raise ReviewUnavailable()

    flow.semantic_reviewer = audit
    ready(flow)
    assert flow.review().summary
    assert flow.snapshot()["semantic_review"]["status"] == "unavailable"
    approve(flow)
    assert flow.confirmation_evidence()
    assert flow.semantic_audits[-1]["summary_fingerprint"] == flow.review().summary.fingerprint()


def test_outage_after_finding_does_not_clear_hold(flow):
    calls = []

    async def audit(request):
        calls.append(request)
        if len(calls) > 1:
            raise ReviewUnavailable()
        return report(request, "fragile")

    async def repair(request, result):
        return proposed(flow)

    flow.semantic_reviewer, flow.repair = audit, repair
    ready(flow)
    assert flow.semantic_hold and not flow.review()
    apply(flow)
    assert flow.semantic_hold and not flow.review()


@pytest.mark.parametrize("damage", ["fingerprint", "missing", "duplicate", "evidence"])
def test_invalid_audit_does_not_finalize(flow, damage):
    async def audit(request):
        result = report(request)
        if damage == "fingerprint":
            result.input_fingerprint = "old"
        elif damage == "missing":
            result.fields.pop()
        elif damage == "duplicate":
            result.fields[-1] = result.fields[0]
        else:
            result.fields[0].source = "merchant"
            result.fields[0].evidence = []
        return result

    flow.semantic_reviewer = audit
    with pytest.raises(ValueError):
        ready(flow)
    assert not flow.review()
    assert flow.intake.interpretation_pending


def test_new_turn_invalidates_inflight_audit(flow):
    async def audit(request):
        flow.begin_turn("later", "perfect")
        return report(request)

    flow.semantic_reviewer = audit
    with pytest.raises(ValueError, match="input changed"):
        ready(flow)
    assert not flow.review()


def test_local_guard_failure_is_not_outage_permission(flow):
    async def audit(request):
        raise ValueError("Full context exceeds limit")

    flow.semantic_reviewer = audit
    with pytest.raises(ValueError, match="context"):
        ready(flow)
    assert flow.intake.interpretation_pending and not flow.review()


def test_missing_backend_cannot_silently_skip_review(flow):
    flow.semantic_reviewer = None
    with pytest.raises(ValueError, match="not configured"):
        ready(flow)
    assert not flow.review()


def test_later_pass_without_resolution_cannot_erase_finding(flow):
    calls = []

    async def audit(request):
        calls.append(request)
        return report(request, "fragile" if len(calls) == 1 else None)

    flow.semantic_reviewer = audit
    ready(flow)
    apply(flow, text="perfect")
    assert flow.semantic_hold and not flow.review()
    assert calls[-1]["latest_semantic_review"]
    assert calls[-1]["outstanding_findings"] == ["fragile"]


def test_review_request_sends_changes_not_state_copies_and_only_the_latest_review(flow):
    """Owner, 2026-11-16: manage the reviewer's context; never cut the merchant's words."""
    calls = []

    async def audit(request):
        calls.append(request)
        return report(request, "fragile" if len(calls) == 1 else None)

    flow.semantic_reviewer = audit
    ready(flow)
    apply(flow, text="perfect")
    request = calls[-1]
    assert "tool_history" not in request and "semantic_history" not in request
    for revision in request["change_history"]:
        assert "state" not in revision
        assert all({"field", "before", "after", "evidence"} <= set(c) for c in revision["changes"])
    assert request["latest_semantic_review"]["input_fingerprint"] == calls[-2]["input_fingerprint"]
    assert request["earlier_semantic_reviews"] == len(calls) - 2
    merchant = [m["text"] for m in request["conversation"] if m["role"] == "merchant"]
    assert merchant[-1] == "perfect"
