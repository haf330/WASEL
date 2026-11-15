"""M118 hybrid reply routing: the Decisions adapter and the choice path. No live calls."""

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest

from wasel_core.coordination.routing import CaseChoice, ReplyRouter
from wasel_core.domain.coordination import CaseTrigger, CoordinationCase
from wasel_core.geography.execution import DependencyFailure, EvaluationContext, GeographicLimits
from wasel_runtime.coordination_decisions import DECISIONS_MODEL, LiveDecisionsChooser

NOW = datetime(2026, 11, 15, 12, tzinfo=UTC)


def case(number):
    return CoordinationCase(
        merchant_id="synthetic-merchant",
        company_order_number=number,
        trigger=CaseTrigger.REJECTED_CANCELLATION,
        trigger_reference=f"synthetic:{number}",
        opened_at=NOW,
    )


class Allowance:
    def __init__(self):
        self.reserved = []

    def reserve(self, upper):
        self.reserved.append(upper)


def context():
    return EvaluationContext(GeographicLimits(), Allowance())


def decisions_reply(choice="case_1", probabilities=None, **extra):
    return {
        "model": DECISIONS_MODEL + "-20261006",
        "provider": "OpenAI",
        "answers": {
            "case": {
                "type": "choice",
                "choice": choice,
                "confidence": 0.9,
                "probabilities": probabilities or {"case_1": 0.95, "case_2": 0.03, "unclear": 0.02},
            }
        },
        "usage": {"input_tokens": 300, "output_tokens": 0, "cost": 0.00003},
        **extra,
    }


def transport(reply, status=200, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(status, json=reply)

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "SYNTHETIC-TEST-KEY")


def test_the_adapter_pins_openai_denies_collection_and_reads_the_choice():
    seen = []
    chooser = LiveDecisionsChooser(transport=transport(decisions_reply(), seen=seen))
    ctx = context()
    picked = asyncio.run(chooser.choose({"current_reply": "hi"}, "Which?", {"case_1": "A"}, ctx))
    assert picked.choice == "case_1" and picked.probabilities["case_1"] == 0.95
    body = seen[0]
    assert body["model"] == DECISIONS_MODEL
    assert body["provider"]["only"] == ["openai"] and body["provider"]["allow_fallbacks"] is False
    assert body["provider"]["data_collection"] == "deny" and "zdr" not in body["provider"]
    assert body["questions"]["case"]["type"] == "choice"
    model_events = [e for e in ctx.events if e["kind"] == "model"]
    assert model_events and model_events[0]["reported_cost_usd"] == "0.00003"


@pytest.mark.parametrize(
    "reply,status",
    [
        ({"error": {"message": "No endpoints found", "code": 404}}, 404),
        (decisions_reply(model="openai/other-model"), 200),
        (decisions_reply(provider="Azure"), 200),
        ({**decisions_reply(), "answers": {"case": {"type": "refusal"}}}, 200),
    ],
)
def test_the_adapter_turns_bad_answers_into_failures(reply, status):
    chooser = LiveDecisionsChooser(transport=transport(reply, status))
    with pytest.raises(DependencyFailure):
        asyncio.run(chooser.choose({"current_reply": "hi"}, "Which?", {"case_1": "A"}, context()))


class Chooser:
    def __init__(self, choice, probability=0.95, fail=False):
        self.choice, self.probability, self.fail, self.calls = choice, probability, fail, []

    async def choose(self, state, instructions, criteria, context):
        self.calls.append((state, criteria))
        if self.fail:
            raise DependencyFailure("unsupported_provider_request")
        return CaseChoice(choice=self.choice, probabilities={self.choice: self.probability})


class SpanModel:
    def __init__(self):
        self.calls = 0

    async def complete(self, messages, context):
        self.calls += 1
        return json.dumps({"unclear": True, "spans": []})


def route(router, text, cases, **kwargs):
    return asyncio.run(router.route(text, cases, **kwargs))


def test_a_confident_choice_sends_the_whole_reply_to_that_case():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    chooser, spans = Chooser("case_2"), SpanModel()
    router = ReplyRouter(spans, chooser=chooser, allowance=Allowance())
    routed = route(router, "I went at noon", (first, second))
    assert [(r.case.case_id, r.exact_words) for r in routed] == [(second.case_id, "I went at noon")]
    assert spans.calls == 0
    state, criteria = chooser.calls[0]
    assert set(criteria) == {"case_1", "case_2", "unclear"}
    assert state["cases"]["case_1"]["order_number"] == "SIM-A-1001"


@pytest.mark.parametrize("choice,probability", [("case_1", 0.6), ("unclear", 0.99)])
def test_a_low_or_unclear_choice_holds(choice, probability):
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    router = ReplyRouter(SpanModel(), chooser=Chooser(choice, probability), allowance=Allowance())
    assert route(router, "I went at noon", (first, second)) is None


def test_a_reply_naming_two_orders_and_a_held_clarification_use_the_span_model():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    chooser, spans = Chooser("case_1"), SpanModel()
    router = ReplyRouter(spans, chooser=chooser, allowance=Allowance())
    route(router, "SIM-A-1001 is ready; SIM-B-1002 should wait", (first, second))
    route(router, "Order SIM-A-1001", (first, second), held_text="it is ready")
    assert spans.calls == 2 and chooser.calls == []


def test_a_choice_naming_another_order_than_the_reply_is_refused_by_the_gate():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    router = ReplyRouter(SpanModel(), chooser=Chooser("case_1"), allowance=Allowance())
    assert route(router, "SIM-B-1002 is ready", (first, second)) is None


def test_a_failed_choice_call_holds_and_is_reported():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    reports = []
    router = ReplyRouter(
        SpanModel(),
        chooser=Chooser("case_1", fail=True),
        allowance=Allowance(),
        diagnostics=reports.append,
    )
    assert route(router, "I went at noon", (first, second)) is None
    assert reports[0]["status"] == "failed" and reports[0]["path"] == "choice"


def test_the_live_router_has_its_own_capped_settings(monkeypatch):
    from pathlib import Path

    from wasel_runtime.coordination_agent import ROUTER_MAX_OUTPUT_TOKENS, live_coordinator

    settings = Path(__file__).parents[2] / "examples/coordination-decision.toml"
    coordinator = live_coordinator(None, None, None, None, settings, actor_reference="test")
    router = coordinator.router
    assert isinstance(router.chooser, LiveDecisionsChooser)
    assert all(e.max_output_tokens == ROUTER_MAX_OUTPUT_TOKENS for e in router.model.endpoints)
    assert all(e.reasoning_effort == "low" for e in router.model.endpoints)


def test_a_reply_naming_an_order_outside_the_open_cases_holds_without_a_call():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    chooser, spans, reports = Chooser("case_1"), SpanModel(), []
    router = ReplyRouter(spans, chooser=chooser, allowance=Allowance(), diagnostics=reports.append)
    assert route(router, "SIM-C-1003 was delivered already", (first, second)) is None
    assert chooser.calls == [] and spans.calls == 0
    assert reports[0]["path"] == "unlisted_order" and reports[0]["status"] == "held"
