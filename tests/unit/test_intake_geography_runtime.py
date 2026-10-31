"""Actual local wiring with controlled HTTP; never live provider evidence."""

import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from wasel_core.domain.geographic_resolution import GeoResolutionRequest
from wasel_core.geography.execution import LimitReached
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.intake_geography import IntakeGeography, IntakeGeographySettings


@pytest.fixture
def runtime_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-placeholder")
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "synthetic-placeholder")
    reference = {
        "version": "test-v1",
        "status": "owner_curated_test_reference",
        "source_sha256": "a" * 64,
        "source_sheet": "Test source",
        "coverage_complete": False,
        "policy": {},
        "counts": {"retained_areas": 1, "retained_assignments": 1},
        "assignments": [
            {
                "reference": "test:row:2",
                "area": "Fixture Area Alpha",
                "area_context": "Test group",
                "service": "normal",
                "branch_id": "B-test",
                "branch_name": "Test branch",
                "route_id": "R-test",
                "route_name": "Test route",
                "source_row": 2,
            }
        ],
    }
    (tmp_path / "reference.json").write_text(json.dumps(reference))
    (tmp_path / "geography.toml").write_text("""
usage_ledger = "usage.sqlite3"
diagnostics_file = "diagnostics.jsonl"
total_usage_usd = "1"
google_request_upper_usd = "0.017"
provider_terms_checked = true
pricing_checked_at = "2026-10-29T00:00:00Z"
[[candidates]]
model = "test-model"
provider = "test-provider"
response_provider = "Test Provider"
input_usd_per_million = "0.01"
output_usd_per_million = "0.01"
max_output_tokens = 100
""")
    (tmp_path / "routing.toml").write_text("""
routing_data = "reference.json"
geography_settings = "geography.toml"
geographic_candidate = 0
company_reference_processing_approved = true
approval_source = "Synthetic test configuration only"
[policy]
dual_service_group = "Test group"
bulky_above_kg = "10"
""")
    UsageLedger.initialize(tmp_path / "usage.sqlite3", Decimal("1"))
    return IntakeGeographySettings.load(tmp_path / "routing.toml")


def request_for(runtime, sample_order, weight="1"):
    order = sample_order.model_copy(update={"weight_kg": Decimal(weight)})
    return GeoResolutionRequest(
        order=order, country_context="LB", company_geography=runtime.reference.snapshot_for(order)
    )


def test_actual_composition_retains_binding_and_safe_diagnostics(runtime_settings, sample_order):
    calls = []
    guards = []
    diagnostics = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(
            200,
            json={
                "model": "test-model",
                "provider": "Test Provider",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "action": "finish",
                                    "conclusion": {
                                        "status": "resolved",
                                        "locality": "Fixture Area Alpha",
                                        "branch_id": "B-test",
                                        "route_id": "R-test",
                                        "evidence_references": [
                                            "input:original_address",
                                            "test:row:2",
                                        ],
                                    },
                                }
                            )
                        }
                    }
                ],
                "usage": {"cost": "0.00001"},
            },
        )

    runtime = IntakeGeography(runtime_settings, transport=httpx.MockTransport(handler))
    request = request_for(runtime, sample_order)
    result = asyncio.run(
        runtime.resolve(
            request, before_model=lambda: guards.append("start"), diagnostics=diagnostics.append
        )
    )
    assert request.accepts_result(result) and result.status == "resolved"
    assert len(calls) == len(guards) == 1
    assert diagnostics[0]["reference_version"] == runtime.reference.version
    assert runtime.ledger.reserved_usd > 0
    recorded = runtime.geography_settings.diagnostics_file.read_text()
    assert sample_order.customer_phone not in recorded
    assert sample_order.original_address not in recorded
    assert calls[0]["provider"]["allow_fallbacks"] is False
    assert calls[0]["provider"]["zdr"] is True


def test_parent_call_limit_prevents_dispatch_and_charge(runtime_settings, sample_order):
    def no_dispatch(request):
        raise AssertionError("No HTTP call allowed after the parent limit")

    def limit():
        raise LimitReached("conversation_model_call_limit")

    runtime = IntakeGeography(runtime_settings, transport=httpx.MockTransport(no_dispatch))
    result = asyncio.run(runtime.resolve(request_for(runtime, sample_order), before_model=limit))
    assert result.status == "failed" and result.needs_operations_review
    assert runtime.ledger.reserved_usd == 0


def test_stale_reference_context_is_rejected_before_network(runtime_settings, sample_order):
    runtime = IntakeGeography(runtime_settings)
    request = request_for(runtime, sample_order)
    request = request.model_copy(update={"company_geography": None})
    with pytest.raises(ValueError, match="Routing context"):
        asyncio.run(runtime.resolve(request))
    assert runtime.ledger.reserved_usd == 0


def test_unapproved_company_reference_does_not_start_runtime(runtime_settings):
    unapproved = runtime_settings.model_copy(
        update={"company_reference_processing_approved": False}
    )
    with pytest.raises(ValueError, match="not approved"):
        IntakeGeography(unapproved)


def test_partial_address_uses_original_parent_limit_without_complete_order(runtime_settings):
    from wasel_core.domain.address_assessment import AddressAssessmentRequest

    def no_dispatch(request):
        raise AssertionError("Parent limit must stop partial assessment dispatch")

    def limit():
        raise LimitReached("conversation_model_call_limit")

    runtime = IntakeGeography(runtime_settings, transport=httpx.MockTransport(no_dispatch))
    request = AddressAssessmentRequest(original_address="Fixture Tower", country_context="LB")
    result = asyncio.run(runtime.assess_address(request, before_model=limit))
    assert result.status == "unavailable" and result.matches_request(request)
    assert runtime.ledger.reserved_usd == 0


def test_read_only_lookup_has_no_reasoning_model_and_binds_result(runtime_settings, monkeypatch):
    from wasel_core.domain.geographic_evidence import GeoEvidenceRequest, GeoEvidenceResult
    from wasel_core.domain.records import utc_now
    from wasel_core.geography.execution import active_evaluation

    def no_network(request):
        raise AssertionError("This controlled provider must not dispatch any model request")

    async def evidence_only(self, request):
        context = active_evaluation.get()
        assert context.model_attempts == 0 and context.evidence_lookups == 1
        assert self.locating_information
        return GeoEvidenceResult(
            provider="synthetic",
            input_fingerprint=request.fingerprint(),
            retrieved_at=utc_now(),
            status="completed",
            findings=(),
        )

    monkeypatch.setattr(
        "wasel_runtime.intake_geography.GroundedGoogleEvidenceProvider.lookup_evidence",
        evidence_only,
    )
    runtime = IntakeGeography(runtime_settings, transport=httpx.MockTransport(no_network))
    request = GeoEvidenceRequest(query="Fixture Tower", country_context="LB", result_limit=2)
    diagnostics = []
    result = asyncio.run(runtime.lookup_evidence(request, diagnostics=diagnostics.append))
    assert result.matches_request(request)
    assert diagnostics[0]["model_attempts"] == 0
    assert runtime.ledger.reserved_usd == 0


def test_runtime_research_returns_the_real_reference_snapshot(
    runtime_settings, sample_order, monkeypatch
):
    from wasel_core.domain.geographic_evidence import GeoEvidenceFinding, GeoEvidenceResult
    from wasel_core.domain.records import utc_now
    from wasel_runtime.geography.grounding import GroundedGoogleEvidenceProvider
    from wasel_runtime.geography.openrouter import OpenRouterModel

    runtime = IntakeGeography(runtime_settings)
    order = sample_order.model_copy(
        update={"original_address": "Unrecognized landmark", "weight_kg": Decimal("1")}
    )
    request = GeoResolutionRequest(
        order=order, country_context="LB", company_geography=runtime.reference.snapshot_for(order)
    )
    assert not request.company_geography.areas
    turns = iter(
        [
            {
                "action": "clues",
                "clues": [
                    {
                        "text": "Unrecognized landmark",
                        "source": "original_address",
                        "kind": "landmark",
                    }
                ],
            },
            {"action": "lookup", "query": "Unrecognized landmark"},
            {
                "action": "finish",
                "conclusion": {
                    "status": "resolved",
                    "locality": "Fixture Area Alpha",
                    "branch_id": "B-test",
                    "route_id": "R-test",
                    "evidence_references": ["google:fixture", "test:row:2"],
                },
            },
        ]
    )

    async def model(self, messages, context):
        return json.dumps(next(turns))

    async def evidence(self, request):
        return GeoEvidenceResult(
            provider="test",
            input_fingerprint=request.fingerprint(),
            retrieved_at=utc_now(),
            status="completed",
            findings=(
                GeoEvidenceFinding(
                    reference="google:fixture", label="Fixture Area Alpha", country_code="LB"
                ),
            ),
        )

    monkeypatch.setattr(OpenRouterModel, "complete", model)
    monkeypatch.setattr(GroundedGoogleEvidenceProvider, "lookup_evidence", evidence)
    result, snapshot = asyncio.run(runtime.resolve_with_context(request))
    assert [area.reference for area in snapshot.areas] == ["test:row:2"]
    assert request.model_copy(update={"company_geography": snapshot}).accepts_result(result)
    assert not request.accepts_result(result)
