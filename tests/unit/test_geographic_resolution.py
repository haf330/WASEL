"""Geographic operation contracts with synthetic facts; no resolver or LLM."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wasel_core.domain import (
    AccountContext,
    AccountOrderDefaults,
    CanonicalOrderDraft,
    CompanyGeoArea,
    CompanyGeoAssignment,
    CompanyGeoSnapshot,
    CompanyOrderCreationRequest,
    CompanyOrderLookupRequest,
    CompanyOrderValidationRequest,
    GeoResolution,
    GeoResolutionRequest,
    OrderCaseFile,
    OrderConfirmation,
)
from wasel_core.ports import GeographicResolutionPort

EVALUATED_AT = datetime(2026, 10, 26, 10, tzinfo=UTC)


@pytest.fixture
def geo_request():
    return GeoResolutionRequest(
        order=CanonicalOrderDraft(
            merchant_id="merchant-example",
            created_by="actor-example",
            entry_mode="merchant",
            source_channel="whatsapp",
            customer_name="Example Customer",
            customer_phone="+96170123456",
            original_address="  منطقة أ، building A, floor 2  ",
            clarified_address="Area A, building A, floor 2",
            map_link="https://maps.example/unavailable-pin",
            order_price="0",
        ),
        country_context="LB",
        company_geography=CompanyGeoSnapshot(
            source_references=("company-source-example",),
            scope_description="Synthetic applicable delivery areas for this example order",
            coverage_complete=False,
            mapping_version="example-revision-1",
            areas=(
                CompanyGeoArea(
                    reference="company-entry-a",
                    name="Company operational area A",
                    description="Synthetic coverage description; not a real company rule",
                    aliases=("Area A", "منطقة أ"),
                    assignments=(
                        CompanyGeoAssignment(branch_id="B1", route_id="R1", zone_id="Z1"),
                        CompanyGeoAssignment(branch_id="B2", route_id="R2", zone_id="Z2"),
                    ),
                ),
            ),
        ),
    )


def result_for(geo_request, **changes):
    return GeoResolution.model_validate(
        {
            "draft_id": geo_request.order.draft_id,
            "input_fingerprint": GeoResolution.fingerprint_for(
                geo_request.order, country_code=geo_request.country_context
            ),
            "status": "resolved",
            "evaluated_at": EVALUATED_AT,
            "locality": "Area A",  # Deliberately differs from company area name.
            "country_code": "LB",
            "branch_id": "B1",
            "route_id": "R1",
            "zone_id": "Z1",
            "mapping_version": "example-revision-1",
            "evidence_references": ("company-entry-a",),
        }
        | changes
    )


def test_round_trip_preserves_addresses_and_supported_semantic_name_difference(geo_request):
    before = geo_request.model_dump_json()
    restored = GeoResolutionRequest.model_validate_json(before)
    assert restored == geo_request
    assert geo_request.accepts_result(result_for(restored))
    assert restored.order.original_address == "  منطقة أ، building A, floor 2  "
    assert geo_request.model_dump_json() == before


@pytest.mark.parametrize("field", ["order", "country_context"])
def test_request_requires_complete_order_and_explicit_country(geo_request, field):
    data = geo_request.model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        GeoResolutionRequest.model_validate(data)


def test_incomplete_intake_is_not_silently_converted_into_a_complete_order(geo_request):
    data = geo_request.model_dump()
    del data["order"]["customer_phone"]
    with pytest.raises(ValidationError):
        GeoResolutionRequest.model_validate(data)


@pytest.mark.parametrize("field", ["source_references", "scope_description", "coverage_complete"])
def test_snapshot_requires_sources_scope_and_explicit_coverage(geo_request, field):
    data = geo_request.company_geography.model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        CompanyGeoSnapshot.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"source_references": []},
        {"source_references": [" "]},
        {"scope_description": " "},
        {"coverage_complete": "true"},
        {"coverage_complete": 1},
        {"mapping_version": " "},
    ],
)
def test_malformed_snapshot_is_rejected_without_silent_repair(geo_request, changes):
    with pytest.raises(ValidationError):
        CompanyGeoSnapshot.model_validate(geo_request.company_geography.model_dump() | changes)


@pytest.mark.parametrize("changes", [{}, {"branch_id": " "}, {"route_id": 1}])
def test_assignment_does_not_accept_empty_or_malformed_identifiers(changes):
    with pytest.raises(ValidationError):
        CompanyGeoAssignment.model_validate(changes)


@pytest.mark.parametrize("field", ["branch_id", "route_id", "zone_id"])
def test_assignment_can_preserve_one_authoritatively_supplied_identifier(field):
    assignment = CompanyGeoAssignment.model_validate({field: "example-id"})
    assert getattr(assignment, field) == "example-id"
    assert sum(value is not None for value in assignment.model_dump().values()) == 1


@pytest.mark.parametrize(
    "changes", [{"reference": " "}, {"name": " "}, {"description": " "}, {"aliases": [" "]}]
)
def test_malformed_area_definitions_are_rejected(geo_request, changes):
    with pytest.raises(ValidationError):
        CompanyGeoArea.model_validate(geo_request.company_geography.areas[0].model_dump() | changes)


def test_duplicate_names_are_allowed_but_definition_references_must_be_distinct(geo_request):
    area = geo_request.company_geography.areas[0]
    duplicate_name = CompanyGeoArea.model_validate(area.model_dump() | {"reference": "entry-b"})
    snapshot = CompanyGeoSnapshot.model_validate(
        geo_request.company_geography.model_dump() | {"areas": (area, duplicate_name)}
    )
    assert len(snapshot.areas) == 2
    with pytest.raises(ValidationError, match="references must be unique"):
        CompanyGeoSnapshot.model_validate(snapshot.model_dump() | {"areas": (area, area)})


@pytest.mark.parametrize("complete", [False, True])
def test_available_empty_snapshot_is_valid_and_has_no_invented_mappings(complete):
    snapshot = CompanyGeoSnapshot(
        source_references=("synthetic-source",),
        scope_description="Explicit example scope",
        coverage_complete=complete,
    )
    assert snapshot.areas == ()
    assert snapshot.mapping_version is None


def test_absent_mappings_preserve_locality_without_inventing_company_assignments(geo_request):
    without_mapping = GeoResolutionRequest(order=geo_request.order, country_context="LB")
    partial = result_for(
        without_mapping,
        status="unresolved",
        branch_id=None,
        route_id=None,
        zone_id=None,
        reasons=("missing_mapping",),
        mapping_version=None,
        evidence_references=(),
    )
    assert without_mapping.accepts_result(partial)
    assert partial.locality == "Area A"
    assert partial.needs_operations_review
    assert not without_mapping.accepts_result(result_for(without_mapping, mapping_version=None))
    assert without_mapping.order == geo_request.order


@pytest.mark.parametrize(
    "changes",
    [
        {"branch_id": "invented"},
        {"route_id": "invented"},
        {"zone_id": "invented"},
        {"branch_id": "B1", "route_id": "R2"},
        {"zone_id": "Z2"},
        {"evidence_references": ()},
        {"evidence_references": ("company-source-example",)},
        {"mapping_version": None},
        {"mapping_version": "another-version"},
        {"draft_id": uuid4()},
        {"input_fingerprint": "0" * 64},
    ],
)
def test_result_rejects_wrong_binding_invented_ids_mixed_combinations_or_missing_sources(
    geo_request, changes
):
    assert not geo_request.accepts_result(result_for(geo_request, **changes))


def test_branch_and_route_cannot_be_combined_across_two_referenced_area_entries(geo_request):
    first = geo_request.company_geography.areas[0].model_dump()
    first["assignments"] = [{"branch_id": "B1", "route_id": "R1"}]
    second = first | {
        "reference": "company-entry-b",
        "assignments": [{"branch_id": "B2", "route_id": "R2"}],
    }
    scoped = GeoResolutionRequest.model_validate(
        geo_request.model_dump()
        | {
            "company_geography": geo_request.company_geography.model_dump()
            | {"areas": [first, second]}
        }
    )
    mixed = result_for(
        scoped,
        branch_id="B1",
        route_id="R2",
        zone_id=None,
        evidence_references=("company-entry-a", "company-entry-b"),
    )
    assert not scoped.accepts_result(mixed)


def test_partial_assignment_is_not_a_wildcard_for_a_model_invented_route(geo_request):
    data = geo_request.model_dump()
    data["company_geography"]["areas"][0]["assignments"] = [{"branch_id": "B1"}]
    partial_mapping = GeoResolutionRequest.model_validate(data)
    assert not partial_mapping.accepts_result(result_for(partial_mapping, zone_id=None))
    supported = result_for(
        partial_mapping,
        status="unresolved",
        route_id=None,
        zone_id=None,
        reasons=("missing_mapping",),
    )
    assert partial_mapping.accepts_result(supported)


@pytest.mark.parametrize("complete", [False, True])
@pytest.mark.parametrize("has_source", [False, True])
def test_outside_coverage_requires_declared_complete_scope_and_coverage_source(
    geo_request, complete, has_source
):
    data = geo_request.model_dump()
    data["company_geography"]["coverage_complete"] = complete
    scoped = GeoResolutionRequest.model_validate(data)
    result = result_for(
        scoped,
        status="unresolved",
        branch_id=None,
        route_id=None,
        zone_id=None,
        reasons=("outside_coverage",),
        evidence_references=("company-source-example",) if has_source else (),
    )
    # Supplied claims only: this cannot prove actual exclusion or company truth.
    assert scoped.accepts_result(result) == (complete and has_source)


def test_unknown_country_can_have_derived_country_without_changing_fingerprint_context(geo_request):
    unknown = GeoResolutionRequest.model_validate(
        geo_request.model_dump() | {"country_context": None}
    )
    result = result_for(unknown)
    assert unknown.accepts_result(result)
    assert result.country_code == "LB"
    assert result.matches_order(unknown.order, country_code=None)
    assert not result.matches_order(unknown.order, country_code="LB")
    with pytest.raises(ValidationError):
        GeoResolutionRequest.model_validate(geo_request.model_dump() | {"country_context": "lb"})


def test_conflicting_known_country_cannot_be_reported_resolved(geo_request):
    assert not geo_request.accepts_result(result_for(geo_request, country_code="GB"))
    assert geo_request.accepts_result(
        result_for(
            geo_request,
            status="unresolved",
            country_code="GB",
            reasons=("conflicting_evidence",),
        )
    )


@pytest.mark.parametrize("status", ["unresolved", "failed"])
def test_uncertainty_and_technical_failure_preserve_supported_partial_information(
    geo_request, status
):
    result = result_for(
        geo_request,
        status=status,
        route_id=None,
        zone_id=None,
        reasons=("provider_unavailable" if status == "failed" else "ambiguous_destination",),
    )
    assert geo_request.accepts_result(result)
    assert result.locality == "Area A"
    assert result.needs_operations_review


def test_mapping_version_absence_is_preserved_not_fabricated(geo_request):
    data = geo_request.model_dump()
    data["company_geography"]["mapping_version"] = None
    unversioned = GeoResolutionRequest.model_validate(data)
    assert unversioned.accepts_result(result_for(unversioned, mapping_version=None))
    assert not unversioned.accepts_result(result_for(unversioned))


def test_consistency_check_is_not_full_snapshot_binding_or_freshness_proof(geo_request):
    data = geo_request.model_dump()
    data["company_geography"]["areas"][0]["description"] = "Changed company area definition"
    changed = GeoResolutionRequest.model_validate(data)
    assert changed.accepts_result(result_for(geo_request))
    # The caller must reevaluate changed definitions, even with unchanged version/IDs.


@pytest.mark.parametrize("channel", ["whatsapp", "portal", "warehouse_entry"])
def test_matching_result_fits_existing_case_validation_creation_and_lookup_contracts(
    geo_request, channel
):
    data = geo_request.model_dump()
    data["order"]["source_channel"] = channel
    geo_request = GeoResolutionRequest.model_validate(data)
    geo = result_for(geo_request)
    context = AccountContext(
        actor_id=geo_request.order.created_by,
        merchant_id=geo_request.order.merchant_id,
        merchant_name="Synthetic merchant",
        entry_mode=geo_request.order.entry_mode,
        defaults=AccountOrderDefaults(),
        checked_at=EVALUATED_AT,
    )
    confirmation = OrderConfirmation(
        confirmed_by=context.actor_id,
        confirmed_at=EVALUATED_AT,
        order_fingerprint=OrderConfirmation.fingerprint_for(geo_request.order),
        evidence_reference="synthetic-confirmation",
    )
    shared = {
        "order": geo_request.order,
        "country_context": geo_request.country_context,
        "geo_resolution": geo,
    }
    assert not OrderCaseFile(**shared).needs_operations_review
    assert CompanyOrderValidationRequest(**shared, account_context=context).geo_resolution == geo
    creation = CompanyOrderCreationRequest(
        **shared,
        account_context=context,
        confirmation=confirmation,
        submission_reference=uuid4(),
    )
    assert (
        CompanyOrderLookupRequest(
            creation_request=creation, account_context=context
        ).creation_request.geo_resolution
        == geo
    )


def test_request_and_nested_snapshot_are_immutable(geo_request):
    for record, field, value in (
        (geo_request, "country_context", None),
        (geo_request.company_geography, "coverage_complete", True),
        (geo_request.company_geography.areas[0], "name", "Changed"),
        (geo_request.company_geography.areas[0].assignments[0], "route_id", "Changed"),
    ):
        with pytest.raises(ValidationError, match="frozen"):
            setattr(record, field, value)


@pytest.mark.parametrize("field", ["confirmation", "account_context", "credentials", "candidates"])
def test_request_excludes_unnecessary_context_and_unapproved_fields(geo_request, field):
    with pytest.raises(ValidationError, match="Extra inputs"):
        GeoResolutionRequest.model_validate(geo_request.model_dump() | {field: "unexpected"})


def test_async_interface_returns_existing_result_and_can_accept_absent_map_link(geo_request):
    data = geo_request.model_dump()
    data["order"]["map_link"] = None
    without_link = GeoResolutionRequest.model_validate(data)

    class SuppliedResultOnly:
        """Test double demonstrating interface shape, not geographic reasoning."""

        async def resolve_geography(self, request):
            return result_for(request)

    operation: GeographicResolutionPort = SuppliedResultOnly()
    before = without_link.model_dump_json()
    result = asyncio.run(operation.resolve_geography(without_link))
    assert without_link.accepts_result(result)
    assert without_link.model_dump_json() == before
