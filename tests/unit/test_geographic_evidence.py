"""Synthetic evidence contract checks; no live provider, resolver or LLM."""

import asyncio
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from wasel_core.domain import (
    GeoEvidenceFinding,
    GeoEvidenceRequest,
    GeoEvidenceResult,
    GeoEvidenceStatus,
)
from wasel_core.ports import GeographicEvidenceProviderPort

RETRIEVED_AT = datetime(2026, 10, 26, 12, tzinfo=UTC)


@pytest.fixture
def geo_request():
    return GeoEvidenceRequest(
        query="  منطقة أ، example landmark  ", country_context="LB", result_limit=2
    )


def finding(reference="source:place-a", **changes):
    return GeoEvidenceFinding.model_validate(
        {"reference": reference, "label": "Example landmark A", "country_code": "LB", **changes}
    )


def report(geo_request, **changes):
    return GeoEvidenceResult.model_validate(
        {
            "provider": "synthetic-source",
            "input_fingerprint": geo_request.fingerprint(),
            "retrieved_at": RETRIEVED_AT,
            "status": "completed",
            "findings": (finding(),),
            **changes,
        }
    )


def test_two_sources_require_separate_requests_without_losing_text(geo_request):
    link_request = GeoEvidenceRequest(
        map_link="https://maps.example/pin?place=original", country_context="LB", result_limit=2
    )
    assert geo_request.query == "  منطقة أ، example landmark  "
    assert str(link_request.map_link) == "https://maps.example/pin?place=original"
    assert geo_request.fingerprint() != link_request.fingerprint()
    assert report(geo_request).matches_request(geo_request)
    assert not report(geo_request).matches_request(link_request)


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"query": "address", "map_link": "https://maps.example/pin"},
        {"query": " "},
        {"query": ""},
        {"map_link": "not-a-link"},
        {"map_link": "file:///private/place"},
        {"query": "address", "country_context": "lb"},
        {"query": "address", "result_limit": 0},
        {"query": "address", "result_limit": -1},
        {"query": "address", "result_limit": True},
        {"query": "address", "result_limit": "2"},
        {"query": "address", "result_limit": 1.5},
        {"query": "address", "customer_name": "unrelated"},
        {"query": "address", "credentials": "forbidden-field"},
    ],
)
def test_reject_invalid_or_overshared_request(values):
    with pytest.raises(ValidationError):
        GeoEvidenceRequest.model_validate({"country_context": "LB", "result_limit": 2, **values})


@pytest.mark.parametrize("omitted", ["country_context", "result_limit"])
def test_scope_and_limit_are_explicit(omitted):
    values = {"query": "address", "country_context": None, "result_limit": 2}
    del values[omitted]
    with pytest.raises(ValidationError):
        GeoEvidenceRequest.model_validate(values)


@pytest.mark.parametrize(
    "changes",
    [
        {"query": "different address"},
        {"query": "منطقة أ، example landmark"},
        {"country_context": "FR"},
        {"country_context": None},
        {"result_limit": 3},
    ],
)
def test_full_stored_inputs_are_bound(geo_request, changes):
    changed = GeoEvidenceRequest.model_validate({**geo_request.model_dump(), **changes})
    assert not report(geo_request).matches_request(changed)
    restored = GeoEvidenceRequest.model_validate_json(geo_request.model_dump_json())
    assert report(geo_request).matches_request(restored)


def test_multiple_matches_expose_ambiguity_without_final_routing(geo_request):
    result = report(
        geo_request, findings=(finding(), finding("source:place-b", label="Other branch"))
    )
    assert result.matches_request(geo_request)
    assert len(result.findings) == 2
    assert "branch_id" not in type(result).model_fields
    assert "draft_id" not in type(result).model_fields
    assert result.findings[0].reference == "source:place-a"
    over_limit = report(geo_request, findings=(*result.findings, finding("source:place-c")))
    assert not over_limit.matches_request(geo_request)


@pytest.mark.parametrize("country", ["FR", None])
@pytest.mark.parametrize("status", ["completed", "incomplete"])
def test_known_country_rejects_foreign_and_unverified_findings(geo_request, country, status):
    result = report(
        geo_request,
        findings=(finding(country_code=country),),
        status=status,
        reason="A second lookup failed" if status == "incomplete" else None,
    )
    assert not result.matches_request(geo_request)


def test_unknown_country_allows_supported_inference_without_default(geo_request):
    unknown = GeoEvidenceRequest(query=geo_request.query, country_context=None, result_limit=2)
    assert unknown.country_context is None
    assert report(unknown, findings=(finding(country_code="FR"),)).matches_request(unknown)
    assert report(unknown, findings=(finding(country_code=None),)).matches_request(unknown)


def test_completed_empty_is_distinct_from_failure(geo_request):
    empty = report(geo_request, findings=())
    assert empty.status == GeoEvidenceStatus.COMPLETED
    assert empty.matches_request(geo_request)
    assert not hasattr(empty, "outside_coverage")
    assert not hasattr(empty, "resolved")


@pytest.mark.parametrize(
    "status", ["unsupported_input", "temporarily_unavailable", "invalid_provider_data"]
)
def test_explicit_failures_match_without_fabricated_findings(geo_request, status):
    result = report(geo_request, status=status, findings=(), reason="Safe synthetic explanation")
    assert result.matches_request(geo_request)
    assert result.reason
    assert not result.findings


def test_partial_failure_keeps_reliable_evidence(geo_request):
    result = report(geo_request, status="incomplete", reason="Second source request timed out")
    assert result.matches_request(geo_request)
    assert result.findings == (finding(),)
    assert result.status != "completed"


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "completed", "reason": "failed"},
        {"status": "incomplete", "reason": "failed", "findings": ()},
        {"status": "incomplete"},
        {"status": "unsupported_input", "reason": "failed"},
        {"status": "temporarily_unavailable", "reason": "failed"},
        {"status": "invalid_provider_data", "reason": "failed"},
        {"status": "temporarily_unavailable", "findings": ()},
        {"status": "incomplete", "reason": " "},
        {"provider": " "},
        {"input_fingerprint": "bad-hash"},
        {"retrieved_at": datetime(2026, 10, 26)},
        {"raw_payload": {"unrelated": "data"}},
        {"findings": (finding(), finding())},
    ],
)
def test_reject_misleading_reports(geo_request, changes):
    with pytest.raises(ValidationError):
        report(geo_request, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"reference": " "},
        {"label": " "},
        {"country_code": "lb"},
        {"latitude": 34},
        {"longitude": 35},
        {"latitude": 91, "longitude": 35},
        {"latitude": 34, "longitude": -181},
        {"latitude": float("nan"), "longitude": 35},
        {"latitude": 34, "longitude": float("inf")},
        {"branch_id": "invented"},
        {"confidence": 0.99},
    ],
)
def test_reject_invalid_findings(changes):
    with pytest.raises(ValidationError):
        finding(**changes)


def test_optional_internal_coordinates_and_source_details_roundtrip(geo_request):
    observation = finding(
        latitude=34.0,
        longitude=35.0,
        address_text="  Original source wording  ",
        locality="Example area",
        map_link="https://maps.example/place-a",
    )
    result = report(geo_request, findings=(observation,))
    assert GeoEvidenceResult.model_validate_json(result.model_dump_json()) == result
    assert observation.address_text == "  Original source wording  "


def test_timestamp_is_normalized(geo_request):
    offset_time = RETRIEVED_AT.astimezone(timezone(timedelta(hours=3)))
    result = report(geo_request, retrieved_at=offset_time)
    assert result.retrieved_at == RETRIEVED_AT
    assert result.retrieved_at.tzinfo == UTC


def test_nested_records_are_immutable(geo_request):
    result = report(geo_request)
    for record, field, value in [
        (geo_request, "query", "replacement"),
        (result, "status", "incomplete"),
        (result.findings[0], "label", "replacement"),
    ]:
        with pytest.raises(ValidationError):
            setattr(record, field, value)
    assert isinstance(result.findings, tuple)


def test_async_interface_transports_evidence_only(geo_request):
    class SyntheticAdapter:
        async def lookup_evidence(self, evidence_request: GeoEvidenceRequest) -> GeoEvidenceResult:
            return report(evidence_request)

    provider: GeographicEvidenceProviderPort = SyntheticAdapter()
    result = asyncio.run(provider.lookup_evidence(geo_request))
    assert result.matches_request(geo_request)
