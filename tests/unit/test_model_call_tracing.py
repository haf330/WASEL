"""Tracing step 2b (owner, 2026-11-20): every model call, try and fallback is a step with model,
provider, tokens, cost, finish reason and a named failure."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    UsageAllowance,
)
from wasel_runtime.coordination_agent import LiveCoordinationModel
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import load_geo_settings
from wasel_runtime.tracing import configure, first_cause, tree_text

SETTINGS = Path(__file__).resolve().parents[2] / "examples/coordination-decision.toml"
RATE_LIMITED = {"error": {"code": 429, "metadata": {"error_type": "rate_limit_exceeded"}}}


def answer(provider):
    return {
        "model": "openai/gpt-6-luna",
        "provider": provider,
        "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 120,
            "completion_tokens": 8,
            "cost": "0.000031",
            "prompt_tokens_details": {"cached_tokens": 100},
        },
    }


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(OpenRouterModel, "retry_delays", (0.0,))
    monkeypatch.setenv("OPENROUTER_API_KEY", "SECRET-ROUTER-KEY")
    handle = configure(tmp_path / "spans.sqlite3", batch=False, record_content=True)
    yield handle
    handle.stop()


def call(handler, retries=1):
    model = LiveCoordinationModel(
        load_geo_settings(SETTINGS),
        transport=httpx.MockTransport(handler),
        schema={"type": "object"},
        schema_name="decide",
    )

    async def scenario():
        context = EvaluationContext(GeographicLimits(model_retries=retries), UsageAllowance())
        context.start_model()
        return await model.complete([{"role": "user", "content": "What happened?"}], context)

    return asyncio.run(scenario())


def spans_of(handle):
    [root] = handle.store.recent()
    return {s["span_id"]: s for s in handle.store.trace(root["trace_id"])}


def test_a_retry_then_a_fallback_reads_as_routes_calls_and_tries(recorded):
    def handler(request):
        provider = json.loads(request.content)["provider"]["only"][0]
        return httpx.Response(200, json=RATE_LIMITED if provider == "openai" else answer("Azure"))

    assert call(handler) == '{"ok": true}'
    [root] = recorded.store.recent()
    spans = recorded.store.trace(root["trace_id"])
    names = [s["name"] for s in spans]
    assert names[0] == "model_request:decide" and spans[0]["result"] == "ok"
    assert names.count("model_route") == 2 and names.count("model_call:decide") == 2
    assert names.count("model_try") == 3  # two on OpenAI (one retry), one on Azure
    openai, azure = [s for s in spans if s["name"] == "model_route"]
    assert openai["result"] == "failed" and openai["failure_code"] == "model_provider.unavailable"
    assert azure["result"] == "ok" and azure["attributes"]["wasel.fallback_from"] == "openai"
    last_try = [s for s in spans if s["name"] == "model_try"][-1]
    a = last_try["attributes"]
    assert a["gen_ai.usage.input_tokens"] == 120 and a["gen_ai.usage.output_tokens"] == 8
    assert a["wasel.cached_tokens"] == 100 and a["wasel.cost_usd"] == "0.000031"
    # The cost is on the try alone, so spend sums count it once (review 2026-11-22, finding 4).
    assert [s["name"] for s in spans if "wasel.cost_usd" in s["attributes"]] == ["model_try"]
    ok_call = next(s for s in spans if s["parent_id"] == azure["span_id"])
    assert ok_call["attributes"]["gen_ai.usage.input_tokens"] == 120
    assert a["gen_ai.response.finish_reasons"] == ["stop"] and a["wasel.provider"] == "Azure"
    openai_call = next(s for s in spans if s["parent_id"] == openai["span_id"])
    assert openai_call["attributes"]["wasel.tries"] == 2
    assert any(e["name"] == "retry_wait" for e in openai_call["events"])
    text = tree_text(spans)
    assert text.splitlines()[0].startswith("Trace ")
    assert "Recovered after 4 failed step(s); first: model_try" in text
    assert "SECRET" not in json.dumps(spans)


def test_inputs_and_outputs_are_kept_only_with_the_switch(recorded):
    call(lambda request: httpx.Response(200, json=answer("OpenAI")))
    model_call = next(s for s in spans_of(recorded).values() if s["name"] == "model_call:decide")
    assert "What happened?" in model_call["attributes"]["wasel.content.input"]
    assert model_call["attributes"]["wasel.content.output"] == '{"ok": true}'


def test_a_permanent_failure_is_pinpointed_at_the_try_that_failed(recorded):
    def handler(request):
        return httpx.Response(200, json={"error": {"code": 400, "message": "invalid request"}})

    with pytest.raises(DependencyFailure):
        call(handler)
    spans = list(spans_of(recorded).values())
    cause = first_cause(spans)
    assert cause["name"] == "model_try"
    assert cause["failure_code"] == "model.refused"
    assert cause["failure_raw"] == "model_refused_or_invalid_response"


def test_a_slow_provider_is_named_as_a_timeout(recorded):
    async def slow(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json=answer("Azure"))

    model = LiveCoordinationModel(
        load_geo_settings(SETTINGS),
        transport=httpx.MockTransport(slow),
        schema={"type": "object"},
        schema_name="decide",
    )

    async def scenario():
        limits = GeographicLimits(model_retries=0, model_seconds=0.05)
        context = EvaluationContext(limits, UsageAllowance())
        context.start_model()
        return await model.complete([{"role": "user", "content": "x"}], context)

    with pytest.raises(DependencyFailure, match="model_timeout"):
        asyncio.run(scenario())
    spans = list(spans_of(recorded).values())
    tries = [s for s in spans if s["name"] == "model_try"]
    assert tries and all(t["failure_code"] == "model_provider.timeout" for t in tries)


class Budget:
    def reserve(self, *args, **kwargs):
        return 1

    def finish(self, *args, **kwargs):
        return None

    def elapsed(self, *args, **kwargs):
        return None


def order_chat(monkeypatch, replies):
    """The order-chat model with its HTTP replaced: each reply is (status, body)."""
    import wasel_runtime.intake_turn as intake

    pending = list(replies)

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None, headers=None):
            status, body = pending.pop(0)
            return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(intake.httpx, "Client", Client)
    endpoint = intake.Endpoint("key", Budget(), True, routes=intake.ROUTES[:2])
    endpoint.pause = lambda seconds: None
    for model, provider in endpoint.routes:
        for audit in (False, True):
            endpoint.verified_at[(model, provider, audit)] = 10**12
        endpoint.route_names[(model, provider)] = provider
    return endpoint


def order_answer(model, provider):
    return {
        "model": model,
        "provider": provider,
        "choices": [{"message": {"content": "Thanks!"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 4, "cost": 0.00001},
    }


def test_order_chat_retries_and_fallback_are_traced_with_the_http_reason(recorded, monkeypatch):
    import wasel_runtime.intake_turn as intake

    (m1, p1), (m2, p2) = intake.ROUTES[:2]
    endpoint = order_chat(
        monkeypatch,
        [(429, {"error": {"message": "rate"}}), (503, {}), (200, order_answer(m2, p2))],
    )
    message, _ = endpoint.generate([{"role": "system", "content": "x"}], proposal=False, timeout=5)
    assert message["content"] == "Thanks!"
    spans = list(spans_of(recorded).values())
    root = spans[0]
    assert root["name"] == "model_call:order_chat:reply" and root["attributes"]["wasel.tries"] == 3
    tries = [s for s in spans if s["name"] == "model_try"]
    assert [t["failure_code"] for t in tries] == [
        "model_provider.unavailable",
        "model_provider.unavailable",
        None,
    ]
    assert tries[0]["attributes"]["http.response.status_code"] == 429
    assert tries[2]["attributes"]["wasel.fallback_from"] == p1
    assert tries[2]["attributes"]["gen_ai.usage.input_tokens"] == 50
    assert any(e["name"] == "retry_wait" for e in root["events"])


def test_order_chat_access_denied_moves_to_the_next_route(recorded, monkeypatch):
    """Owner, 2026-11-24: an access refusal on one route moves to the next one."""
    import wasel_runtime.intake_turn as intake

    _, (m2, p2) = intake.ROUTES[:2]
    endpoint = order_chat(
        monkeypatch, [(403, {"error": {"message": "denied"}}), (200, order_answer(m2, p2))]
    )
    message, _ = endpoint.generate([{"role": "system", "content": "x"}], proposal=False, timeout=5)
    assert message["content"] == "Thanks!"


def test_order_chat_access_denied_is_named_for_us_to_fix(recorded, monkeypatch):
    endpoint = order_chat(
        monkeypatch, [(401, {"error": {"message": "bad key"}}), (401, {"error": {}})]
    )
    with pytest.raises(ValueError):
        endpoint.generate([{"role": "system", "content": "x"}], proposal=False, timeout=5)
    cause = first_cause(list(spans_of(recorded).values()))
    assert cause["failure_code"] == "model_provider.access_denied"
    assert cause["attributes"]["wasel.failure.who"] == "us"
