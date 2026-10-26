import asyncio

import pytest

from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.creation import CompanyOrderCreationRequest
from wasel_core.domain.lookup import CompanyOrderLookupRequest
from wasel_core.domain.validation import CompanyOrderValidationRequest
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.company import SimulatedCompany


def lookup(request):
    return CompanyOrderLookupRequest(
        creation_request=request, account_context=request.account_context
    )


def validation(request):
    return CompanyOrderValidationRequest(
        order=request.order,
        account_context=request.account_context,
        country_context=request.country_context,
    )


def test_normal_roundtrip_uses_existing_contracts(company, creation_request):
    account = asyncio.run(
        company.resolve_account_context(
            AccountContextRequest(
                actor_reference="fixture-merchant-sender", source_channel="whatsapp"
            )
        )
    )
    assert account.status == "ready" and account.context.defaults.currency == "USD"
    checked = asyncio.run(company.validate_order(validation(creation_request)))
    assert checked.matches_request(validation(creation_request)) and not checked.blocks_submission
    created = asyncio.run(company.create_order(creation_request))
    found = asyncio.run(company.lookup_order(lookup(creation_request)))
    assert created.matches_request(creation_request) and created.submission.status == "accepted"
    assert created.company_order_number.startswith("SIM-")
    assert (
        found.matches_request(lookup(creation_request))
        and found.company_order_number == created.company_order_number
    )


def test_protected_repeat_and_changed_inputs(company, creation_request):
    first = asyncio.run(company.create_order(creation_request))
    second = asyncio.run(company.create_order(creation_request))
    assert second.company_order_number == first.company_order_number
    changed = CompanyOrderCreationRequest.model_validate(
        creation_request.model_dump()
        | {
            "account_context": creation_request.account_context.model_dump()
            | {"merchant_name": "changed"}
        }
    )
    rejected = asyncio.run(company.create_order(changed))
    assert rejected.submission.status == "rejected" and rejected.rejection_kind == "invalid_input"
    assert rejected.matches_request(changed)


def test_unprotected_duplicates_remain_inconclusive(company, creation_request):
    unprotected = company.for_scenario("unprotected")
    first = asyncio.run(unprotected.create_order(creation_request))
    second = asyncio.run(unprotected.create_order(creation_request))
    assert first.company_order_number != second.company_order_number
    assert asyncio.run(company.lookup_order(lookup(creation_request))).status == "inconclusive"


def test_delayed_visibility_uses_advanced_clock(company, creation_request):
    delayed = company.for_scenario("delayed_visibility")
    result = asyncio.run(delayed.create_order(creation_request))
    assert result.submission.status == "unknown"
    assert asyncio.run(company.lookup_order(lookup(creation_request))).status == "inconclusive"
    company.state.advance(60)
    assert asyncio.run(company.lookup_order(lookup(creation_request))).status == "found"


@pytest.mark.parametrize(
    "scenario,status", [("rejected", "rejected"), ("definite_failure", "failed")]
)
def test_final_fake_noncreation_has_explicit_evidence(company, creation_request, scenario, status):
    result = asyncio.run(company.for_scenario(scenario).create_order(creation_request))
    assert result.submission.status == status
    assert asyncio.run(company.lookup_order(lookup(creation_request))).status == "not_created"


def test_empty_lookup_does_not_prove_noncreation(company, creation_request):
    assert asyncio.run(company.lookup_order(lookup(creation_request))).status == "inconclusive"


def test_restart_and_reset_do_not_alias_numbers(company, creation_request, simulator_settings):
    first = asyncio.run(company.create_order(creation_request))
    reopened = SimulatedCompany(simulator_settings)
    assert (
        asyncio.run(reopened.lookup_order(lookup(creation_request))).company_order_number
        == first.company_order_number
    )
    reopened.state.reset()
    assert asyncio.run(reopened.lookup_order(lookup(creation_request))).status == "inconclusive"
    second = asyncio.run(reopened.create_order(creation_request))
    assert second.company_order_number != first.company_order_number


def test_current_permissions_override_old_ready_context(company, creation_request):
    assert company.accounts.allows(creation_request.account_context)
    company.accounts.set_permissions("fixture-merchant-actor", (), False)
    rejected = asyncio.run(company.create_order(creation_request))
    assert rejected.rejection_kind == "access_denied" and not rejected.issues
    denied = asyncio.run(company.lookup_order(lookup(creation_request)))
    assert denied.status == "access_denied" and denied.company_order_number is None
    restored = company.for_scenario(None)
    assert not restored.accounts.allows(creation_request.account_context)


@pytest.mark.parametrize(
    "scenario,status",
    [
        ("unavailable", "temporarily_unavailable"),
        ("invalid_data", "invalid_company_data"),
        ("partial_validation", "incomplete"),
    ],
)
def test_validation_failure_profiles(company, creation_request, scenario, status):
    report = asyncio.run(
        company.for_scenario(scenario).validate_order(validation(creation_request))
    )
    assert report.status == status and report.blocks_submission
    if status == "incomplete":
        assert report.issues and report.unavailable_checks[0].required


def test_http_roundtrip_and_real_lost_response(simulator_url, creation_request):
    client = SimulatorHTTPClient(simulator_url)
    account = asyncio.run(
        client.resolve_account_context(
            AccountContextRequest(
                actor_reference="fixture-staff-sender",
                source_channel="portal",
                merchant_id="fixture-merchant",
            )
        )
    )
    assert account.context.entry_mode == "data_entry"
    lost = SimulatorHTTPClient(simulator_url, scenario="lost_reply")
    result = asyncio.run(lost.create_order(creation_request))
    assert result.submission.status == "unknown" and result.matches_request(creation_request)
    found = asyncio.run(client.lookup_order(lookup(creation_request)))
    assert found.status == "found" and found.matches_request(lookup(creation_request))
    repeated = asyncio.run(client.create_order(creation_request))
    assert repeated.company_order_number == found.company_order_number
    assert asyncio.run(client.validate_order(validation(creation_request))).status == "completed"


def test_http_checks_current_permissions(simulator_url, company, creation_request):
    client = SimulatorHTTPClient(simulator_url)
    company.accounts.set_permissions("fixture-merchant-actor", (), False)
    result = asyncio.run(client.create_order(creation_request))
    assert result.rejection_kind == "access_denied"


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1",
        "http://example.com",
        "http://localhost",
        "http://user@127.0.0.1",
        "http://127.0.0.1/path",
    ],
)
def test_client_refuses_non_loopback_origins(url):
    with pytest.raises(ValueError):
        SimulatorHTTPClient(url)


def test_bad_response_never_creates_success(simulator_url, creation_request):
    bad = SimulatorHTTPClient(simulator_url, scenario="does-not-exist")
    assert asyncio.run(bad.create_order(creation_request)).submission.status == "unknown"
    assert asyncio.run(bad.lookup_order(lookup(creation_request))).status == "invalid_company_data"


def test_read_retries_are_bounded_and_writes_are_not_retried(monkeypatch, creation_request):
    from urllib.error import URLError

    client = SimulatorHTTPClient("http://127.0.0.1:1", read_retry_limit=2)
    calls = []

    def fail(*args):
        calls.append(args[0])
        raise URLError("synthetic transport failure")

    monkeypatch.setattr(client, "_call", fail)
    request = AccountContextRequest(actor_reference="fixture", source_channel="whatsapp")
    assert asyncio.run(client.resolve_account_context(request)).status == "temporarily_unavailable"
    assert len(calls) == 3
    calls.clear()
    assert asyncio.run(client.create_order(creation_request)).submission.status == "unknown"
    assert len(calls) == 1
    calls.clear()
    assert (
        asyncio.run(client.lookup_order(lookup(creation_request))).status
        == "temporarily_unavailable"
    )
    assert len(calls) == 1


def test_reset_cannot_touch_application_database(company, database, sample_case):
    from wasel_core.domain.case_storage import OrderCaseKey
    from wasel_core.memory.cases import SQLiteCaseStorage
    from wasel_runtime.simulator.state import SimulatorState

    store = SQLiteCaseStorage(database)
    asyncio.run(store.create_case(sample_case))
    from wasel_core.memory.database import InvalidMemory

    with pytest.raises(InvalidMemory) as error:
        SimulatorState(database.path).reset()
    assert "synthetic-company" in str(error.value)
    company.state.reset()
    assert asyncio.run(store.load_case(OrderCaseKey.for_case(sample_case))).status == "found"


def test_http_and_memory_foundations_work_together(simulator_url, database, creation_request):
    from datetime import UTC, datetime
    from uuid import uuid4

    from wasel_core.domain.case_storage import OrderCaseKey
    from wasel_core.domain.cases import OrderCaseFile
    from wasel_core.domain.memory import SubmissionAttempt, SubmissionJournal
    from wasel_core.memory.cases import SQLiteCaseStorage
    from wasel_core.memory.operations import SQLiteOperationMemory

    memory = SQLiteOperationMemory(database)
    journal = SubmissionJournal(
        request=creation_request,
        adapter_reference="synthetic:http:v1",
        translated_parameters_json=creation_request.model_dump_json(),
        recorded_at=datetime.now(UTC),
    )
    memory.save_journal(journal)
    attempt_id = uuid4()
    memory.append_attempt(
        SubmissionAttempt(
            attempt_id=attempt_id,
            submission_reference=creation_request.submission_reference,
            kind="dispatch_started",
            recorded_at=datetime.now(UTC),
        )
    )
    client = SimulatorHTTPClient(simulator_url)
    result = asyncio.run(client.create_order(creation_request))
    assert result.matches_request(creation_request)
    memory.append_attempt(
        SubmissionAttempt(
            attempt_id=attempt_id,
            submission_reference=creation_request.submission_reference,
            kind="result",
            recorded_at=datetime.now(UTC),
            result=result,
        )
    )
    case = OrderCaseFile(
        order=creation_request.order,
        country_context=creation_request.country_context,
        confirmation=creation_request.confirmation,
        submission=result.submission,
        company_order_number=result.company_order_number,
    )
    assert asyncio.run(SQLiteCaseStorage(database).create_case(case)).status == "saved"
    loaded = asyncio.run(SQLiteCaseStorage(database).load_case(OrderCaseKey.for_case(case)))
    assert loaded.stored.case.company_order_number == result.company_order_number
    assert len(memory.attempts(case.order.merchant_id, creation_request.submission_reference)) == 2


def test_concurrent_protected_creates_are_one_fake_order(simulator_url, creation_request):
    client = SimulatorHTTPClient(simulator_url)

    async def both():
        return await asyncio.gather(
            client.create_order(creation_request), client.create_order(creation_request)
        )

    first, second = asyncio.run(both())
    assert first.submission.status == second.submission.status == "accepted"
    assert first.company_order_number == second.company_order_number


def test_client_rejects_success_for_changed_inputs(monkeypatch, creation_request):
    import io
    import json

    import wasel_runtime.simulator.client as transport
    from wasel_core.domain.cases import OrderSubmission
    from wasel_core.domain.creation import CompanyOrderCreationResult
    from wasel_core.domain.records import utc_now

    false_success = CompanyOrderCreationResult(
        input_fingerprint="f" * 64,
        company_order_number="SIM-wrong",
        submission=OrderSubmission(
            status="accepted",
            submission_reference=creation_request.submission_reference,
            submitted_order=creation_request.order,
            country_context=creation_request.country_context,
            recorded_at=utc_now(),
        ),
    )

    class Opener:
        def open(self, *args, **kwargs):
            return io.BytesIO(
                json.dumps(
                    {"simulated": True, "data": false_success.model_dump(mode="json")}
                ).encode()
            )

    monkeypatch.setattr(transport, "build_opener", lambda *args: Opener())
    client = SimulatorHTTPClient("http://127.0.0.1:1")
    assert asyncio.run(client.create_order(creation_request)).submission.status == "unknown"
