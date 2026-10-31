"""Synthetic orchestration evidence, never live reasoning/company acceptance."""

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from wasel_core.checking import OrderChecker
from wasel_core.domain import (
    CompanyOrderValidationResult,
    GeoResolution,
    OrderCheckRequest,
    OrderCheckResult,
)
from wasel_core.domain.records import utc_now
from wasel_core.geography import ToolLoopResolver
from wasel_core.geography.company_search import Area, CompanySearch
from wasel_runtime.order_checking import SuppliedSyntheticGeography, demonstrate, main
from wasel_runtime.simulator.client import SimulatorHTTPClient


@pytest.fixture
def check_request():
    return OrderCheckRequest.model_validate_json(
        Path("examples/order-checking/request.json").read_text(encoding="utf-8")
    )


def report(status="unresolved"):
    return GeoResolution.model_validate_json(
        Path(f"examples/order-checking/{status}.json").read_text(encoding="utf-8")
    )


def changed(request, **updates):
    return OrderCheckRequest.model_validate(request.model_dump() | updates)


def checked(request, company, geography=None):
    return asyncio.run(
        OrderChecker(SuppliedSyntheticGeography(geography or report()), company).check_order(
            request
        )
    )


@pytest.mark.parametrize("geography", ["resolved", "unresolved", "failed"])
@pytest.mark.parametrize(
    "scenario,status,blocks",
    [
        ("normal", "completed", False),
        ("partial_validation", "incomplete", True),
        ("validation_error", "completed", True),
        ("unavailable", "temporarily_unavailable", True),
        ("invalid_data", "invalid_company_data", True),
    ],
)
def test_existing_http_company_adapter_and_partial_geography(
    simulator_url, check_request, geography, scenario, status, blocks
):
    before = check_request.model_dump_json()
    result = checked(
        check_request, SimulatorHTTPClient(simulator_url, scenario=scenario), report(geography)
    )
    assert result.matches_request(check_request)
    assert result.company_validation.status == status
    assert result.blocks_submission is blocks
    assert result.needs_operations_review is (geography != "resolved")
    assert result.geo_resolution == report(geography)
    assert check_request.model_dump_json() == before
    assert OrderCheckResult.model_validate_json(result.model_dump_json()) == result
    if status == "incomplete":
        assert result.company_validation.issues
        assert result.company_validation.unavailable_checks[0].required


class NeverCompany:
    async def validate_order(self, request):
        raise AssertionError("company-owned checks must not be repeated")


@pytest.mark.parametrize("channel", ["portal", "warehouse_entry"])
def test_company_owned_channels_skip_validation(check_request, channel):
    request = changed(
        check_request,
        order=check_request.order.model_dump()
        | {
            "source_channel": channel,
            "entry_mode": "data_entry",
            "created_by": "fixture-staff-actor",
        },
        account_context=check_request.account_context.model_dump()
        | {"entry_mode": "data_entry", "actor_id": "fixture-staff-actor"},
    )
    result = checked(request, NeverCompany())
    assert result.request.company_checks_owner == "company"
    assert result.company_validation is None
    assert not result.blocks_submission and result.needs_operations_review
    assert result.matches_request(request)


@pytest.mark.parametrize("required,blocks", [(False, False), (True, True)])
def test_warning_optional_and_required_checks(check_request, required, blocks):
    class Company:
        async def validate_order(self, request):
            assert request.geo_resolution == report()
            return CompanyOrderValidationResult(
                draft_id=request.order.draft_id,
                input_fingerprint=request.fingerprint(),
                evaluated_at=utc_now(),
                status="incomplete",
                issues=(
                    {"code": "warning", "message": "Synthetic warning", "severity": "warning"},
                ),
                unavailable_checks=(
                    {"code": "missing", "message": "Synthetic", "required": required},
                ),
            )

    result = checked(check_request, Company())
    assert result.blocks_submission is blocks
    assert result.company_validation.issues[0].severity == "warning"


def test_current_simulated_denial_blocks_without_company_findings(company, check_request):
    company.accounts.set_permissions("fixture-merchant-actor", (), False)
    result = checked(check_request, company)
    assert result.company_validation.status == "access_denied"
    assert not result.company_validation.issues
    assert result.blocks_submission
    assert result.geo_resolution == report()


def test_reliable_company_findings_survive_technical_failure(check_request):
    class Company:
        async def validate_order(self, request):
            return CompanyOrderValidationResult(
                draft_id=request.order.draft_id,
                input_fingerprint=request.fingerprint(),
                evaluated_at=utc_now(),
                status="temporarily_unavailable",
                reason="Synthetic interruption after one completed check",
                issues=({"code": "known", "message": "Synthetic error", "severity": "error"},),
            )

    result = checked(check_request, Company())
    assert result.company_validation.issues[0].code == "known"
    assert result.blocks_submission and result.geo_resolution == report()


@pytest.mark.parametrize(
    "update",
    [
        {"country_context": None},
        {"company_geography": None},
        {"account_context": "change_name"},
        {"order": "change_price"},
        {"company_geography": "change_definition"},
    ],
)
def test_full_binding_invalidates_changed_inputs(check_request, company, update):
    result = checked(check_request, company)
    if update.get("account_context") == "change_name":
        update = {
            "account_context": check_request.account_context.model_dump()
            | {"merchant_name": "Other"}
        }
    elif update.get("order") == "change_price":
        update = {"order": check_request.order.model_dump() | {"order_price": "12.300"}}
    elif update.get("company_geography") == "change_definition":
        update = {
            "company_geography": check_request.company_geography.model_dump()
            | {"scope_description": "Changed scope"}
        }
    other = changed(check_request, **update)
    assert not result.matches_request(other)
    if "company_geography" in update:
        # Old geographic binding alone cannot bind definitions, but the aggregate does.
        assert result.geo_resolution.matches_order(other.order, country_code=other.country_context)


@pytest.mark.parametrize(
    "invalid", [None, {"status": "resolved"}, "wrong_order", "bad_assignment", "bad_snapshot"]
)
def test_unusable_geography_is_replaced_not_consumed(check_request, company, invalid):
    if invalid == "wrong_order":
        invalid = report().model_copy(update={"input_fingerprint": "0" * 64})
    elif invalid == "bad_assignment":
        invalid = report().model_copy(update={"route_id": "invented"})
    elif invalid == "bad_snapshot":
        invalid = report().model_copy(update={"status": "resolved"})
    result = asyncio.run(
        OrderChecker(SuppliedSyntheticGeography(invalid), company).check_order(check_request)
    )
    assert result.geo_resolution.status == "failed"
    assert result.geo_resolution.reasons == ("lookup_error",)
    assert result.geo_resolution.locality is None and result.geo_resolution.branch_id is None
    assert result.company_validation.status == "completed"
    assert not result.blocks_submission and result.needs_operations_review
    assert result.matches_request(check_request)


@pytest.mark.parametrize("invalid", [None, {}, "wrong_fingerprint", "invalid_snapshot"])
def test_unusable_company_result_preserves_geography(check_request, invalid):
    class Company:
        async def validate_order(self, request):
            if invalid in ("wrong_fingerprint", "invalid_snapshot"):
                result = CompanyOrderValidationResult(
                    draft_id=request.order.draft_id,
                    input_fingerprint="0" * 64,
                    evaluated_at=utc_now(),
                    status="completed",
                )
                return (
                    result
                    if invalid == "wrong_fingerprint"
                    else result.model_copy(update={"status": "nonsense"})
                )
            return invalid

    result = checked(check_request, Company())
    assert result.company_validation.status == "invalid_company_data"
    assert not result.company_validation.issues
    assert result.blocks_submission and result.geo_resolution == report()


@pytest.mark.parametrize("port", ["geography", "company"])
@pytest.mark.parametrize("error", [RuntimeError, ValueError, asyncio.CancelledError])
def test_execution_errors_and_cancellation_propagate(check_request, port, error):
    calls = []

    class Dependency:
        async def resolve_geography(self, request):
            calls.append("geography")
            if port == "geography":
                raise error("test")
            return report()

        async def validate_order(self, request):
            calls.append("company")
            raise error("test")

    dependency = Dependency()
    with pytest.raises(error):
        asyncio.run(OrderChecker(dependency, dependency).check_order(check_request))
    assert calls == (["geography"] if port == "geography" else ["geography", "company"])


def test_missing_adapter_is_wiring_error_before_geographic_call(check_request):
    with pytest.raises(ValueError, match="requires a company-validation adapter"):
        asyncio.run(OrderChecker(None).check_order(check_request))


@pytest.mark.parametrize(
    "field,value", [("merchant_id", "other"), ("created_by", "other"), ("entry_mode", "data_entry")]
)
def test_inconsistent_context_rejected_before_ports(check_request, field, value):
    bad = check_request.model_copy(
        update={"order": check_request.order.model_copy(update={field: value})}
    )
    with pytest.raises(ValidationError):
        asyncio.run(OrderChecker(None, None).check_order(bad))


def test_no_snapshot_unknown_country_remain_explicit(check_request, company):
    request = changed(check_request, country_context=None, company_geography=None)
    geo = GeoResolution(
        draft_id=request.order.draft_id,
        input_fingerprint=GeoResolution.fingerprint_for(request.order, country_code=None),
        evaluated_at=utc_now(),
        status="unresolved",
        reasons=("missing_mapping",),
    )
    result = checked(request, company, geo)
    assert result.geo_resolution == geo and not result.blocks_submission


def test_result_rejects_missing_or_foreign_company_report(check_request, company):
    result = checked(check_request, company)
    with pytest.raises(ValidationError):
        OrderCheckResult(request=check_request, geo_resolution=report())
    with pytest.raises(ValidationError):
        OrderCheckResult.model_validate(
            result.model_dump() | {"request": changed(check_request, country_context=None)}
        )
    with pytest.raises(ValidationError):
        OrderCheckRequest.model_validate(check_request.model_dump() | {"extra": "forbidden"})


def test_tool_loop_resolver_composes_without_live_reasoning(check_request, simulator_url):
    area = check_request.company_geography.areas[0]
    turns = iter(
        [
            {"thought": "t", "action": "search_company", "query": "Synthetic Area Alpha"},
            {"thought": "t", "action": "finish", "status": "resolved", "area": area.name},
        ]
    )

    class ScriptedModel:
        async def complete(self, messages, context):
            return json.dumps(next(turns))

    async def no_google(query):
        raise AssertionError("scripted conclusion requires no Google search")

    resolver = ToolLoopResolver(
        ScriptedModel(),
        no_google,
        CompanySearch([Area(area.name, "Synthetic", "synthetic-route", "Demo", area.reference)]),
        lambda order, key: area,
    )
    result = asyncio.run(
        OrderChecker(resolver, SimulatorHTTPClient(simulator_url)).check_order(check_request)
    )
    assert result.matches_request(check_request)
    assert result.geo_resolution.route_id == "synthetic-route"
    assert not result.blocks_submission and not result.needs_operations_review


def test_runnable_demo_isolated_state_and_explicit_simulation(check_request, simulator_settings):
    output = demonstrate(check_request, report(), simulator_settings, scenario="partial_validation")
    assert output["simulated"] and output["matches_request"]
    assert output["blocks_submission"] and output["needs_operations_review"]
    assert not simulator_settings.simulator_database.exists()
    assert not simulator_settings.application_database.exists()


def test_actual_demo_command(capsys):
    assert (
        main(
            [
                "--request",
                "examples/order-checking/request.json",
                "--geography-report",
                "examples/order-checking/resolved.json",
                "--settings",
                "examples/simulator.toml",
            ]
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["simulated"] and not output["blocks_submission"]
    assert not output["needs_operations_review"]
