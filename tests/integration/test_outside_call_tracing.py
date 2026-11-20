"""Tracing step 2c (owner, 2026-11-20): calls to the company system, map services and message
sends are steps with their tries, waits, results and named failures."""

import asyncio
import json
from decimal import Decimal

import httpx
import pytest
from test_investigation_agent import Models, ask, started, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    UsageAllowance,
)
from wasel_runtime.company_api.client import ContractCompany, ReadFailed
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.tracing import configure, first_cause


@pytest.fixture
def recorded(tmp_path):
    handle = configure(tmp_path / "spans.sqlite3", batch=False, record_content=True)
    yield handle
    handle.stop()


def every_span(handle):
    with handle.store._connect() as db:
        ids = [row[0] for row in db.execute("SELECT DISTINCT trace_id FROM spans")]
    return [span for trace_id in ids for span in handle.store.trace(trace_id)]


async def no_pause(seconds):
    return None


def company(handler):
    return ContractCompany(
        "https://company.invalid",
        "SECRET-COMPANY-TOKEN",
        None,
        transport=httpx.MockTransport(handler),
        pause=no_pause,
    )


def test_a_company_read_that_is_retried_shows_each_try_and_the_wait(recorded):
    answers = [
        httpx.Response(503, json={"error": {"code": "busy", "retry_after_seconds": 1}}),
        httpx.Response(200, json={"ok": True}),
    ]
    reader = company(lambda request: answers.pop(0))
    body = asyncio.run(reader._get("/v1/orders/history", {"company_order_number": "SIM-1"}))
    assert body == {"ok": True}
    read, first, second = every_span(recorded)
    assert read["name"] == "company_read" and read["result"] == "ok"
    assert read["attributes"]["wasel.order"] == "SIM-1"
    assert any(
        e["name"] == "retry_wait" and e["attributes"]["seconds"] == 1.0 for e in read["events"]
    )
    assert first["result"] == "failed" and first["failure_code"] == "company_api.read_failed"
    assert first["attributes"]["http.response.status_code"] == 503
    assert second["attributes"]["http.response.status_code"] == 200
    assert "SECRET" not in json.dumps(every_span(recorded))


def test_a_refused_company_read_is_pinpointed_with_its_reason(recorded):
    reader = company(lambda request: httpx.Response(401, json={"error": {"code": "bad_token"}}))
    with pytest.raises(ReadFailed):
        asyncio.run(reader._get("/v1/orders/history", {"company_order_number": "SIM-1"}))
    spans = every_span(recorded)
    cause = first_cause(spans)
    assert cause["name"] == "company_try" and cause["failure_code"] == "company_api.read_failed"
    read = next(s for s in spans if s["name"] == "company_read")
    assert read["attributes"]["wasel.read_status"] == "access_denied"
    assert read["attributes"]["wasel.read_reason"] == "bad_token"


def map_call(handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            context = EvaluationContext(GeographicLimits(), UsageAllowance())
            return await JsonHTTP(client).request(
                "GET",
                "https://places.googleapis.com/v1/places:searchText",
                context=context,
                timeout=5,
                upper_usd=Decimal("0.01"),
                params={"key": "SECRET-MAP-KEY"},
            )

    return asyncio.run(run())


def test_a_map_service_failure_is_named_as_geography_not_as_the_model(recorded):
    with pytest.raises(DependencyFailure):
        map_call(lambda request: httpx.Response(429))
    [span] = every_span(recorded)
    assert span["name"] == "http:places.googleapis.com" and span["layer"] == "geography"
    assert span["failure_code"] == "geography.unavailable"
    assert span["failure_raw"] == "temporarily_unavailable"
    assert span["attributes"]["http.response.status_code"] == 429
    assert "SECRET" not in json.dumps(span)  # query parameters are never recorded


def test_a_map_service_answer_is_timed_with_its_status(recorded):
    assert map_call(lambda request: httpx.Response(200, json={"places": []})) == {"places": []}
    [span] = every_span(recorded)
    assert span["result"] == "ok" and span["attributes"]["url.path"] == "/v1/places:searchText"


def test_a_case_message_send_records_its_state(tmp_path, recorded):
    models = Models()
    started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    sends = [s for s in every_span(recorded) if s["name"] == "send"]
    assert sends and all(s["attributes"]["wasel.send_state"] == "sent" for s in sends)
    assert any("What happened?" in s["attributes"].get("wasel.content.text", "") for s in sends)


def test_a_send_whose_outcome_is_unknown_is_named_for_staff(tmp_path, recorded, monkeypatch):
    async def lost(self, request):
        raise ConnectionError("acknowledgement lost")

    monkeypatch.setattr(RecordingMessagingAdapter, "send_text", lost)
    models = Models()
    started(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("handoff", handoff={"issue": "Send outcome unresolved", "next_owner": "staff"}),
    )
    send = next(s for s in every_span(recorded) if s["name"] == "send")
    assert send["result"] == "failed" and send["failure_code"] == "channel.delivery_unknown"
    assert send["attributes"]["wasel.failure.who"] == "staff"
    assert "ConnectionError" in send["attributes"]["wasel.send_detail"]
