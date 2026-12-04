"""Offline Criterion 6 verification: tools, state scopes, and malformed/stale at real interfaces.

Drives real FastAPI routes (`create_app`), `Service`, `LocalChannel`, `WhatsAppTestChannel`,
`CaseAgentCoordinator` + `CaseAgentLoop`, `LiveCaseModel` + `LiveMessageReader` (over
`httpx.MockTransport`), `ContractCompany` + `PretendTalabetak`, and real SQLite stores.
Zero paid model calls; zero network access.
"""

import hashlib
import hmac
import json
import re
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi.testclient import TestClient
from investigation_support import ACTOR, BRANCH, HOLDERS, MERCHANT
from test_service import Model

from wasel_core.coordination.case_agent.plug import CaseAgentCoordinator, CaseAgentLoop
from wasel_core.coordination.case_agent.wake import MAX_STEPS
from wasel_core.domain.logistics import CompanyOrderHistoryResult, LogisticsReadStatus
from wasel_core.geography.execution import UsageAllowance
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.case_agent_model import LiveCaseModel, LiveMessageReader
from wasel_runtime.channel import LocalChannel
from wasel_runtime.company_api.client import ContractCompany
from wasel_runtime.company_api.fake import PretendTalabetak, PretendTransport
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import load_geo_settings
from wasel_runtime.http import create_app
from wasel_runtime.service import Service
from wasel_runtime.settings import CompanyConnectionSettings, ServiceSettings
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.state import SimulatorState
from wasel_runtime.whatsapp import WhatsAppSettings, WhatsAppTestChannel

SECRET = "fixture-channel-secret-16"
LOCAL = {"base_url": "http://127.0.0.1:8780", "client": ("127.0.0.1", 50000)}
COORD_SETTINGS = Path(__file__).resolve().parents[2] / "examples/coordination-decision.toml"
TEST_DETAILS = {
    "customer_name": "Nadia Karam",
    "customer_phone": "03 111222",
    "address": "Hamra main street, Beirut",
    "order_price": "25",
    "currency": "USD",
}


async def _no_wait(_seconds):
    return None


def _openrouter_reply(message: dict, *, provider: str = "OpenAI", model: str = "openai/gpt-6-luna"):
    return {
        "model": model,
        "provider": provider,
        "choices": [{"message": message, "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 60, "cost": "0.0002"},
    }


def _tool_message(calls: list[dict]) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": f"call_{i}",
                "type": "function",
                "function": {
                    "name": c["name"],
                    "arguments": c["arguments"]
                    if isinstance(c["arguments"], str)
                    else json.dumps(c["arguments"], ensure_ascii=False),
                },
            }
            for i, c in enumerate(calls, start=1)
        ],
    }


def _csrf_token(html: str) -> str:
    match = re.search(r"name=['\"]token['\"]\s+value=['\"]([^'\"]+)['\"]", html)
    assert match is not None, "CSRF token input not found on page"
    return match.group(1)


def _add_delay_order(company: SimulatedCompany, reason: str = "No Answer لم يرد") -> str:
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.set_delivery_branch(number, BRANCH)
    company.coordination.set_order_details(number, TEST_DETAILS, TEST_DETAILS)
    company.coordination.add_step(
        number,
        "Picked Up",
        holder=HOLDERS["driver"],
        detail="To Be Delivered",
        branch_id=BRANCH,
    )
    company.state.advance(3600)
    company.coordination.add_step(
        number,
        "Delayed",
        holder=HOLDERS["driver"],
        reason=reason,
        branch_id=BRANCH,
    )
    return number


def _build_stack(
    simulator_settings,
    monkeypatch,
    *,
    model_handler,
    reader_handler=None,
    company=None,
    company_connection=None,
    extra_service_options=None,
    channel=None,
):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setattr(OpenRouterModel, "retry_delays", ())
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    if company is None:
        SimulatorState.initialize(simulator_settings.simulator_database)
        company = SimulatedCompany(simulator_settings)
    if channel is None:
        channel = LocalChannel(
            SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
        )
    options = ServiceSettings(
        coordination_merchants=(MERCHANT,),
        coordination_seconds=0.05,
        **(extra_service_options or {}),
    )
    settings = simulator_settings.model_copy(update={"service": options})
    geo_settings = load_geo_settings(COORD_SETTINGS)
    allowance = UsageAllowance()
    case_model = LiveCaseModel(
        geo_settings,
        allowance=allowance,
        transport=httpx.MockTransport(model_handler),
    )
    case_reader = (
        LiveMessageReader(
            geo_settings,
            allowance=allowance,
            transport=httpx.MockTransport(reader_handler),
            counter=case_model,
        )
        if reader_handler is not None
        else None
    )

    def make_coordinator(store, messaging, firm, policy, clock):
        return CaseAgentCoordinator(
            store,
            messaging,
            firm,
            policy,
            lambda messenger: CaseAgentLoop(
                store,
                messenger,
                firm,
                policy,
                case_model,
                clock=clock,
                reader=case_reader,
            ),
            actor_reference=ACTOR,
            clock=clock,
        )

    service = Service(
        settings,
        endpoint=Model(),
        company=company,
        messaging=channel,
        coordinator=make_coordinator,
        company_connection=company_connection,
    )
    app = create_app(service, secret=SECRET, channel=channel, manage=False, test_chat=True)
    client = TestClient(app, **LOCAL)
    return service, company, channel, client


def test_malformed_tool_arguments_recover_and_show_clean_user_and_staff_views(
    simulator_settings, monkeypatch
):
    seen_requests: list[dict] = []

    def model_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_requests.append(body)
        if len(seen_requests) == 1:
            # Return malformed JSON arguments on both a zero-arg tool and a structured tool.
            return httpx.Response(
                200,
                json=_openrouter_reply(
                    _tool_message(
                        [
                            {"name": "read_order", "arguments": "{not json"},
                            {"name": "send_message", "arguments": "{not json"},
                        ]
                    )
                ),
            )
        view = json.loads(body["messages"][1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return httpx.Response(
            200,
            json=_openrouter_reply(
                _tool_message(
                    [
                        {
                            "name": "send_message",
                            "arguments": {
                                "to": driver["id"],
                                "text": "Which phone number did you call for this delivery?",
                                "purpose": "ask",
                                "expects": "fact",
                            },
                        },
                        {
                            "name": "wake_me",
                            "arguments": {
                                "on_reply_from": driver["id"],
                                "why": "Waiting for driver phone check",
                            },
                        },
                    ]
                )
            ),
        )

    service, company, _, client = _build_stack(
        simulator_settings, monkeypatch, model_handler=model_handler
    )
    try:
        number = _add_delay_order(company)
        service.coordinate_once()

        assert len(seen_requests) == 2
        tool_errors = [m["content"] for m in seen_requests[1]["messages"] if m["role"] == "tool"]
        assert any("Arguments do not fit read_order" in msg for msg in tool_errors)
        assert any("Arguments do not fit send_message" in msg for msg in tool_errors)

        sent = client.get(
            "/channel/sent",
            params={"sender": "synthetic:driver-7"},
            headers={"X-Wasel-Secret": SECRET},
        ).json()["messages"]
        assert len(sent) == 1
        assert "Which phone number did you call for this delivery?" in sent[0]["text"]
        assert "unreadable_arguments" not in sent[0]["text"]

        ops_state = client.get("/operations/state").json()
        assert len(ops_state["open_cases"]) == 1
        case_row = ops_state["open_cases"][0]
        case_id = case_row["id"]
        assert case_row["flags"] == []
        assert case_row["needs_you"] is False

        home = client.get("/operations")
        assert home.status_code == 200
        assert number.rsplit("-", 1)[-1] in home.text

        detail = client.get(f"/operations/cases/{case_id}")
        assert detail.status_code == 200
        assert "Which phone number did you call for this delivery?" in detail.text
        assert "Wake failed" not in detail.text and "Company unreachable" not in detail.text

        pg = client.get(
            "/test-chat/state",
            params={"sender": "fixture-merchant-sender", "shop": MERCHANT},
        )
        assert pg.status_code == 200
        pg_json = pg.json()
        assert pg_json["live"]["case"]["flags"] == []
        # The story card's company record: every step of the order with its time (2026-12-04).
        record = pg_json["live"]["case"]["company_record"]
        assert record and record[-1]["status"] == pg_json["live"]["case"]["company_status"]
        assert all(step["at_beirut"] and step["status"] for step in record)
        driver_thread = next(t for t in pg_json["threads"] if t["role"] == "Driver")
        assert len(driver_thread["messages"]) == 1
        assert "Which phone number did you call" in driver_thread["messages"][0]["text"]
    finally:
        service.stop()


def test_malformed_reader_response_holds_message_and_recovers_via_staff_interface(
    simulator_settings, monkeypatch
):
    reader_state = {"malformed": True, "calls": 0}

    def model_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        view = json.loads(body["messages"][1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return httpx.Response(
            200,
            json=_openrouter_reply(
                _tool_message(
                    [
                        {
                            "name": "send_message",
                            "arguments": {
                                "to": driver["id"],
                                "text": "Did the customer answer when you called?",
                                "purpose": "ask",
                                "expects": "fact",
                            },
                        },
                        {
                            "name": "wake_me",
                            "arguments": {"on_reply_from": driver["id"], "why": "wait"},
                        },
                    ]
                )
            ),
        )

    def reader_handler(request: httpx.Request) -> httpx.Response:
        reader_state["calls"] += 1
        provider = json.loads(request.content)["provider"]["only"][0]
        provider_name = {"openai": "OpenAI", "azure": "Azure", "anthropic": "Anthropic"}[provider]
        model_name = (
            "anthropic/claude-haiku-5.5" if provider == "anthropic" else "openai/gpt-6-luna"
        )
        if reader_state["malformed"]:
            return httpx.Response(
                200,
                json=_openrouter_reply(
                    {"role": "assistant", "content": "NOT JSON AT ALL"},
                    provider=provider_name,
                    model=model_name,
                ),
            )
        return httpx.Response(
            200,
            json=_openrouter_reply(
                {"role": "assistant", "content": json.dumps({"problems": []})},
                provider=provider_name,
                model=model_name,
            ),
        )

    service, company, _, client = _build_stack(
        simulator_settings,
        monkeypatch,
        model_handler=model_handler,
        reader_handler=reader_handler,
    )
    try:
        _add_delay_order(company)
        service.coordinate_once()
        # Exhaust MAX_WAKE_ATTEMPTS (3) across retry intervals so the coordinator flags wake_failed.
        for _ in range(2):
            company.state.advance(16 * 60)
            service.coordinate_once()

        assert reader_state["calls"] > 0
        sent_during = client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()[
            "messages"
        ]
        assert sent_during == []

        ops_during = client.get("/operations/state").json()
        case_row = ops_during["open_cases"][0]
        case_id = case_row["id"]
        assert case_row["needs_you"] is True
        assert "Wake failed" in case_row["flags"]

        assert "Wake failed" in client.get("/operations").text
        detail_html = client.get(f"/operations/cases/{case_id}").text
        assert "Wake failed" in detail_html

        pg_during = client.get(
            "/test-chat/state",
            params={"sender": "fixture-merchant-sender", "shop": MERCHANT},
        ).json()
        assert "Wake failed" in pg_during["live"]["case"]["flags"]

        # Reader recovers; staff clears the flag and requests Check now via real HTTP actions.
        reader_state["malformed"] = False
        token = _csrf_token(detail_html)
        cleared = client.post(
            f"/operations/cases/{case_id}/act",
            data={
                "token": token,
                "action_id": "clear-reader-1",
                "action": "case_clear_flag",
                "actor": "Nadine",
            },
            follow_redirects=True,
        )
        assert cleared.status_code == 200
        assert "Clear the flag: done" in cleared.text

        checked = client.post(
            f"/operations/cases/{case_id}/act",
            data={
                "token": token,
                "action_id": "check-reader-1",
                "action": "case_check_now",
                "actor": "Nadine",
            },
            follow_redirects=True,
        )
        assert checked.status_code == 200
        assert "Check now: done" in checked.text

        service.coordinate_once()

        sent_after = client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()[
            "messages"
        ]
        assert len(sent_after) == 1
        assert "Did the customer answer when you called?" in sent_after[0]["text"]

        ops_after = client.get("/operations/state").json()["open_cases"][0]
        assert "Wake failed" not in ops_after["flags"]
        assert (
            "Did the customer answer when you called?"
            in client.get(f"/operations/cases/{case_id}").text
        )
    finally:
        service.stop()


def test_mid_wake_company_outage_blocks_stale_send_and_surfaces_in_ui_then_recovers(
    simulator_settings, monkeypatch
):
    state = {"outage": False, "tripped": False}

    def model_handler(request: httpx.Request) -> httpx.Response:
        # Simulate the company API going down while the model was deciding on the first wake.
        if not state["tripped"]:
            state["tripped"] = True
            state["outage"] = True
        body = json.loads(request.content)
        view = json.loads(body["messages"][1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return httpx.Response(
            200,
            json=_openrouter_reply(
                _tool_message(
                    [
                        {
                            "name": "send_message",
                            "arguments": {
                                "to": driver["id"],
                                "text": "Please confirm if you still hold the parcel.",
                                "purpose": "ask",
                                "expects": "fact",
                            },
                        },
                        {
                            "name": "wake_me",
                            "arguments": {"on_reply_from": driver["id"], "why": "wait"},
                        },
                    ]
                )
            ),
        )

    service, company, _, client = _build_stack(
        simulator_settings, monkeypatch, model_handler=model_handler
    )
    try:
        _add_delay_order(company)
        orig_history = company.read_order_history

        async def guarded_history(request):
            if state["outage"]:
                return CompanyOrderHistoryResult(
                    company_order_number=request.company_order_number,
                    input_fingerprint=request.fingerprint(),
                    evaluated_at=company.state.now(),
                    status=LogisticsReadStatus.TEMPORARILY_UNAVAILABLE,
                    reason="mid-wake outage",
                    history=None,
                )
            return await orig_history(request)

        company.read_order_history = guarded_history
        service.coordinate_once()

        sent_during = client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()[
            "messages"
        ]
        assert sent_during == []

        ops_during = client.get("/operations/state").json()
        case_row = ops_during["open_cases"][0]
        case_id = case_row["id"]
        assert case_row["needs_you"] is True
        assert "Company unreachable" in case_row["flags"]
        assert "Company unreachable" in client.get("/operations").text
        assert "Company unreachable" in client.get(f"/operations/cases/{case_id}").text

        pg_during = client.get(
            "/test-chat/state",
            params={"sender": "fixture-merchant-sender", "shop": MERCHANT},
        ).json()
        assert "Company unreachable" in pg_during["live"]["case"]["flags"]
        assert any("Company unreachable" in e["text"] for e in pg_during["events"])
        driver_thread = next(t for t in pg_during["threads"] if t["role"] == "Driver")
        assert driver_thread["messages"] == []

        # Company recovers; next due wake resumes the same wake_id and sends once.
        state["outage"] = False
        company.state.advance(16 * 60)
        service.coordinate_once()

        sent_after = client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()[
            "messages"
        ]
        assert len(sent_after) == 1
        assert "Please confirm if you still hold the parcel." in sent_after[0]["text"]

        trace = service.coordinator.store.case_trace(MERCHANT, UUID(case_id))
        starts = [e.data for e in trace if e.kind == "case_wake_started"]
        assert len(starts) == 2 and starts[0]["wake"] == starts[1]["wake"] and starts[1]["resumed"]
        assert any(e.kind == "company_back" for e in trace)

        ops_after = client.get("/operations/state").json()["open_cases"][0]
        assert "Company unreachable" not in ops_after["flags"]
        assert ops_after["needs_you"] is False
        assert "Company unreachable" not in client.get(f"/operations/cases/{case_id}").text

        pg_after = client.get(
            "/test-chat/state",
            params={"sender": "fixture-merchant-sender", "shop": MERCHANT},
        ).json()
        assert pg_after["live"]["case"]["flags"] == []
        driver_thread_after = next(t for t in pg_after["threads"] if t["role"] == "Driver")
        assert len(driver_thread_after["messages"]) == 1
    finally:
        service.stop()


def test_malformed_company_api_http_response_fails_safe_and_flags_operations_ui(
    simulator_settings, monkeypatch
):
    SimulatorState.initialize(simulator_settings.simulator_database)
    simulator = SimulatedCompany(simulator_settings)
    clock = simulator.state.now
    pretend = PretendTalabetak(clock=clock)
    pretend.add_contact("C-MER", MERCHANT, "merchant", "fixture-merchant-sender", MERCHANT)
    pretend.add_contact("C-DRV", "driver-7", "parcel_holder", "synthetic:driver-7", MERCHANT)
    inner_transport = PretendTransport(pretend)
    fault = {"corrupt_history": False, "history_calls": 0}

    class FaultyCompanyTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/history"):
                fault["history_calls"] += 1
                # Call 1 lets poll_events open the case; call 2 hits the wake read with bad JSON.
                if fault["corrupt_history"] and fault["history_calls"] >= 2:
                    return httpx.Response(
                        200,
                        json={
                            "snapshot_id": "bad-1",
                            "merchant_id": MERCHANT,
                            "steps": [],
                            # Missing required delay_count and request_cancel_count.
                        },
                    )
            return await inner_transport.handle_async_request(request)

    def model_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        view = json.loads(body["messages"][1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        return httpx.Response(
            200,
            json=_openrouter_reply(
                _tool_message(
                    [
                        {
                            "name": "send_message",
                            "arguments": {
                                "to": driver["id"],
                                "text": "What happened on this attempt?",
                                "purpose": "ask",
                                "expects": "fact",
                            },
                        },
                        {
                            "name": "wake_me",
                            "arguments": {"on_reply_from": driver["id"], "why": "wait"},
                        },
                    ]
                )
            ),
        )

    connection = ContractCompany(
        "http://pretend.test",
        "test-token",
        simulator,
        transport=FaultyCompanyTransport(),
        clock=clock,
        pause=_no_wait,
    )
    service, _, _, client = _build_stack(
        simulator_settings,
        monkeypatch,
        model_handler=model_handler,
        company=simulator,
        company_connection=connection,
        extra_service_options={
            "company_connection": CompanyConnectionSettings(
                base_url="http://pretend.test", events_seconds=0.001
            )
        },
    )
    try:
        # Establish initial cursor cleanly before adding the delayed order.
        service._events_due = 0.0
        service.coordinate_once()

        number = "ORD-C6-MALFORMED-1"
        pretend.add_order(
            number,
            MERCHANT,
            details=TEST_DETAILS,
            delivery_branch_id=BRANCH,
            merchant_contact_id="C-MER",
            holder_contacts=[{"holder_reference": "driver-7", "contact_id": "C-DRV"}],
        )
        pretend.add_step(
            number,
            "Picked Up",
            holder={"kind": "person", "reference": "driver-7", "display_name": "Invented Driver"},
            branch_id=BRANCH,
        )
        pretend.add_step(
            number,
            "Delayed",
            holder={"kind": "person", "reference": "driver-7", "display_name": "Invented Driver"},
            reason="No Answer لم يرد",
            branch_id=BRANCH,
            event="order.delayed",
        )

        fault["corrupt_history"] = True
        service._events_due = 0.0
        service.coordinate_once()

        assert (
            client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()["messages"] == []
        )
        ops_during = client.get("/operations/state").json()["open_cases"][0]
        case_id = ops_during["id"]
        assert ops_during["needs_you"] is True
        assert "Company unreachable" in ops_during["flags"]
        assert "Company unreachable" in client.get("/operations").text
        assert "Company unreachable" in client.get(f"/operations/cases/{case_id}").text

        fault["corrupt_history"] = False
        simulator.state.advance(16 * 60)
        service._events_due = 0.0
        service.coordinate_once()

        sent_after = client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()[
            "messages"
        ]
        assert len(sent_after) == 1
        assert "What happened on this attempt?" in sent_after[0]["text"]
        assert (
            "Company unreachable"
            not in client.get("/operations/state").json()["open_cases"][0]["flags"]
        )
    finally:
        service.stop()


def test_stale_staff_actions_return_recoverable_errors_without_corrupting_state(
    simulator_settings, monkeypatch
):
    wake_counter = {"n": 0}

    def model_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        view = json.loads(body["messages"][1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        wake_counter["n"] += 1
        if wake_counter["n"] == 1:
            return httpx.Response(
                200,
                json=_openrouter_reply(
                    _tool_message(
                        [
                            {
                                "name": "send_message",
                                "arguments": {
                                    "to": driver["id"],
                                    "text": "Why could you not deliver today?",
                                    "purpose": "ask",
                                    "expects": "fact",
                                },
                            },
                            {
                                "name": "wake_me",
                                "arguments": {"on_reply_from": driver["id"], "why": "ask driver"},
                            },
                        ]
                    )
                ),
            )
        reply_msg = driver["conversation"][-1]
        return httpx.Response(
            200,
            json=_openrouter_reply(
                _tool_message(
                    [
                        {
                            "name": "record_fact",
                            "arguments": {
                                "text": "Driver got no answer at 10.",
                                "message": reply_msg["number"],
                                "quote": "Nobody answered at 10.",
                            },
                        },
                        {
                            "name": "report_plan",
                            "arguments": {
                                "what_happened": "Driver called at 10 with no answer.",
                                "plan": "Retry tomorrow at 18:00.",
                                "decision_needed": "Approve retry tomorrow at 18:00?",
                                "facts": ["F1"],
                            },
                        },
                        {
                            "name": "wake_me",
                            "arguments": {"at": {"kind": "in", "minutes": 120}, "why": "wait"},
                        },
                    ]
                )
            ),
        )

    service, company, _, client = _build_stack(
        simulator_settings, monkeypatch, model_handler=model_handler
    )
    try:
        _add_delay_order(company)
        service.coordinate_once()

        # Driver replies; wake 2 reports plan to Branch Manager.
        res_in = client.post(
            "/channel/events",
            headers={"X-Wasel-Secret": SECRET},
            json={
                "sender": "synthetic:driver-7",
                "message_id": f"drv-{uuid4()}",
                "kind": "text",
                "text": "Nobody answered at 10.",
            },
        )
        assert res_in.status_code == 200
        if res_in.json()["route"] == "held":
            service.runtime.run_bursts(force=True)
        service.coordinate_once()

        case_row = client.get("/operations/state").json()["open_cases"][0]
        case_id = case_row["id"]
        assert case_row["stage"] == "Report with manager"

        manager_sent_before = client.get(
            "/channel/sent",
            params={"sender": "synthetic:fixture-branch-manager"},
            headers={"X-Wasel-Secret": SECRET},
        ).json()["messages"]
        assert len(manager_sent_before) == 1

        detail_html = client.get(f"/operations/cases/{case_id}").text
        token = _csrf_token(detail_html)

        # A newer reply arrives after the report, making a stale tab's Resend report invalid.
        company.state.advance(61 * 60)
        res_late = client.post(
            "/channel/events",
            headers={"X-Wasel-Secret": SECRET},
            json={
                "sender": "synthetic:driver-7",
                "message_id": f"drv-{uuid4()}",
                "kind": "text",
                "text": "Customer just called back.",
            },
        )
        assert res_late.status_code == 200
        if res_late.json()["route"] == "held":
            service.runtime.run_bursts(force=True)

        stale_resend = client.post(
            f"/operations/cases/{case_id}/act",
            data={
                "token": token,
                "action_id": "stale-resend-1",
                "action": "case_resend_report",
                "actor": "Rana",
            },
            follow_redirects=True,
        )
        assert stale_resend.status_code == 200
        assert (
            "Re-send the report: refused: the report is out of date (a newer reply): "
            "use Check now so the agent reports again"
        ) in stale_resend.text

        manager_sent_after = client.get(
            "/channel/sent",
            params={"sender": "synthetic:fixture-branch-manager"},
            headers={"X-Wasel-Secret": SECRET},
        ).json()["messages"]
        assert len(manager_sent_after) == 1

        # Staff A closes the case; Staff B's stale tab action is refused, and replay is idempotent.
        closed = client.post(
            f"/operations/cases/{case_id}/act",
            data={
                "token": token,
                "action_id": "close-1",
                "action": "case_close",
                "actor": "Rana",
                "detail": "Resolved directly by branch manager",
            },
            follow_redirects=True,
        )
        assert closed.status_code == 200
        assert "Close: done" in closed.text

        stale_takeover = client.post(
            f"/operations/cases/{case_id}/act",
            data={
                "token": token,
                "action_id": "stale-takeover-1",
                "action": "case_take_over",
                "actor": "Karim",
            },
            follow_redirects=True,
        )
        assert stale_takeover.status_code == 200
        assert "Take over: refused: the case is closed" in stale_takeover.text

        replay_close = client.post(
            f"/operations/cases/{case_id}/act",
            data={
                "token": token,
                "action_id": "close-1",
                "action": "case_close",
                "actor": "Rana",
                "detail": "Resolved directly by branch manager",
            },
            follow_redirects=True,
        )
        assert replay_close.status_code == 200
        assert "Close: done (already recorded)" in replay_close.text

        stale_csrf = client.post(
            f"/operations/cases/{case_id}/act",
            data={
                "token": "stale-token-before-restart",
                "action_id": "bad-token-1",
                "action": "case_take_over",
                "actor": "Karim",
            },
        )
        assert stale_csrf.status_code == 403
        assert "Reload the page." in stale_csrf.text
        assert client.get("/operations/state").json()["open_cases"] == []
    finally:
        service.stop()


def test_malformed_channel_webhook_and_playground_requests_return_clear_errors(
    simulator_settings,
):
    SimulatorState.initialize(simulator_settings.simulator_database)
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    db = SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    app_secret = "invented-app-secret"
    wa_settings = WhatsAppSettings(
        access_token="invented-token",
        phone_number_id="123456",
        app_secret=app_secret,
        verify_token="invented-verify-token-01",
        phones={"fixture-merchant-sender": "96170000001"},
    )
    channel = WhatsAppTestChannel(
        db,
        wa_settings,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
        ),
    )
    service = Service(
        simulator_settings.model_copy(
            update={"service": ServiceSettings(coordination_merchants=(MERCHANT,))}
        ),
        endpoint=Model(),
        company=SimulatedCompany(simulator_settings),
        messaging=channel,
    )
    app = create_app(
        service, secret=SECRET, channel=channel, manage=False, test_chat=True, whatsapp=channel
    )
    client = TestClient(app, **LOCAL)
    try:
        # 1. Channel authentication and schema validation (`extra="forbid"`, non-blank text).
        assert (
            client.post(
                "/channel/events",
                json={"sender": "s", "message_id": "m1", "kind": "text", "text": "hi"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/channel/events",
                headers={"X-Wasel-Secret": SECRET},
                json={
                    "sender": "fixture-merchant-sender",
                    "message_id": "m2",
                    "kind": "text",
                    "text": "hi",
                    "unexpected_field": 1,
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/channel/events",
                headers={"X-Wasel-Secret": SECRET},
                json={
                    "sender": "fixture-merchant-sender",
                    "message_id": "m3",
                    "kind": "text",
                    "text": "   ",
                },
            ).status_code
            == 422
        )

        # 2. Signed malformed WhatsApp webhook JSON -> 400 Unreadable body.
        bad_raw = b"{not valid json"
        sig = hmac.new(app_secret.encode(), bad_raw, hashlib.sha256).hexdigest()
        bad_hook = client.post(
            "/whatsapp/webhook",
            content=bad_raw,
            headers={"X-Hub-Signature-256": f"sha256={sig}", "Content-Type": "application/json"},
        )
        assert bad_hook.status_code == 400
        assert bad_hook.json()["detail"] == "Unreadable body."

        # 3. Playground state and controls validate shop, sender, and order cleanly.
        pg_html = client.get("/operations/playground").text
        token_match = re.search(r'const TOKEN\s*=\s*"([^"]+)"', pg_html)
        assert token_match is not None
        token = token_match.group(1)

        unknown_shop = client.get(
            "/test-chat/state",
            params={"sender": "fixture-merchant-sender", "shop": "no-such-shop"},
        )
        assert unknown_shop.status_code == 404
        assert unknown_shop.json()["detail"] == "No such playground shop."

        wrong_sender = client.get(
            "/test-chat/state",
            params={"sender": "stranger-sender", "shop": MERCHANT},
        )
        assert wrong_sender.status_code == 403
        assert wrong_sender.json()["detail"] == "That person is not in your shop."

        bad_control = client.post(
            "/test-chat/control",
            headers={"X-Wasel-Token": token},
            params={"shop": MERCHANT},
            json={"action": "not_a_real_control"},
        )
        assert bad_control.status_code == 422
        assert bad_control.json()["detail"] == "That control is not part of the playground."

        missing_order = client.post(
            "/test-chat/control",
            headers={"X-Wasel-Token": token},
            json={"action": "delay", "number": "SIM-NONEXISTENT-999"},
        )
        assert missing_order.status_code == 422
        assert missing_order.json()["detail"] == "Choose an order from the simulator."

        assert (
            client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()["messages"] == []
        )
        assert client.get("/operations/state").json()["open_cases"] == []
    finally:
        service.stop()


def test_first_step_cap_flags_agent_stalled_at_coordinator_interface(
    simulator_settings, monkeypatch
):
    steps_called = {"n": 0}

    def model_handler(_request: httpx.Request) -> httpx.Response:
        steps_called["n"] += 1
        return httpx.Response(
            200,
            json=_openrouter_reply(
                _tool_message([{"name": "unknown_tool", "arguments": {"bad": 1}}])
            ),
        )

    service, company, _, client = _build_stack(
        simulator_settings, monkeypatch, model_handler=model_handler
    )
    try:
        _add_delay_order(company)
        service.coordinate_once()

        assert steps_called["n"] == MAX_STEPS
        assert (
            client.get("/channel/sent", headers={"X-Wasel-Secret": SECRET}).json()["messages"] == []
        )

        case_row = client.get("/operations/state").json()["open_cases"][0]
        case_id = case_row["id"]
        assert case_row["needs_you"] is True
        assert "Agent stalled" in case_row["flags"]
        assert "Agent stalled" in client.get("/operations").text
        assert "Agent stalled" in client.get(f"/operations/cases/{case_id}").text
    finally:
        service.stop()
