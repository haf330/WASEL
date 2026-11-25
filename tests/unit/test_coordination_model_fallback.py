"""The coordination model falls back to the next configured provider (owner, 2026-11-12;
since 2026-11-24 OpenAI, then Azure, then Claude Haiku, and on any provider-side failure),
against mocked HTTP."""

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
from wasel_runtime.geography.settings import load_geo_settings

SETTINGS = Path(__file__).resolve().parents[2] / "examples/coordination-decision.toml"
RATE_LIMITED = {
    "error": {
        "code": 429,
        "message": "temporarily rate-limited upstream",
        "metadata": {"error_type": "rate_limit_exceeded"},
    }
}


def answer(provider, model="openai/gpt-6-luna"):
    return {
        "model": model,
        "provider": provider,
        "choices": [{"message": {"content": '{"ok": true}'}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": "0.000002"},
    }


def run(handler, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "SECRET-ROUTER-KEY")
    settings = load_geo_settings(SETTINGS)
    model = LiveCoordinationModel(
        settings,
        transport=httpx.MockTransport(handler),
        schema={"type": "object"},
        schema_name="fallback_check",
    )

    async def scenario():
        context = EvaluationContext(GeographicLimits(model_retries=1), UsageAllowance())
        context.start_model()
        return await model.complete([{"role": "user", "content": "x"}], context), context

    return asyncio.run(scenario())


def test_a_rate_limited_first_provider_falls_back_to_the_next(monkeypatch):
    providers = []

    def handler(request):
        provider = json.loads(request.content)["provider"]["only"][0]
        providers.append(provider)
        return httpx.Response(200, json=RATE_LIMITED if provider == "openai" else answer("Azure"))

    result, context = run(handler, monkeypatch)
    assert result == '{"ok": true}'
    assert providers == ["openai", "openai", "azure"]  # one retry on OpenAI, then the fallback
    assert any(
        e.get("kind") == "model_fallback" and e.get("provider") == "azure" for e in context.events
    )
    assert "SECRET" not in json.dumps(context.events)


def test_access_refusals_move_on_until_claude_haiku_answers(monkeypatch):
    """2026-11-24: Azure answered HTTP 403 and the agent stopped instead of trying another route."""
    providers = []

    def handler(request):
        provider = json.loads(request.content)["provider"]["only"][0]
        providers.append(provider)
        if provider == "anthropic":
            return httpx.Response(200, json=answer("Anthropic", "anthropic/claude-haiku-5.5"))
        return httpx.Response(403, json={"error": {"code": 403, "message": "access denied"}})

    result, context = run(handler, monkeypatch)
    assert result == '{"ok": true}'
    assert providers == ["openai", "azure", "anthropic"]
    assert [e["provider"] for e in context.events if e.get("kind") == "model_fallback"] == [
        "azure",
        "anthropic",
    ]


def test_a_failure_on_our_side_does_not_try_another_route(monkeypatch):
    providers = []

    def handler(request):
        providers.append(json.loads(request.content)["provider"]["only"][0])
        return httpx.Response(200, json=answer("OpenAI"))

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    settings = load_geo_settings(SETTINGS)
    model = LiveCoordinationModel(
        settings, transport=httpx.MockTransport(handler), schema={"type": "object"}, schema_name="x"
    )

    async def scenario():
        context = EvaluationContext(GeographicLimits(), UsageAllowance())
        context.start_model()
        return await model.complete([{"role": "user", "content": "x" * 200_000}], context)

    monkeypatch.setenv("OPENROUTER_API_KEY", "SECRET-ROUTER-KEY")
    with pytest.raises(DependencyFailure, match="model_input_limit"):
        asyncio.run(scenario())
    assert providers == []


def test_when_every_provider_is_rate_limited_the_failure_stays_temporary(monkeypatch):
    def handler(request):
        return httpx.Response(200, json=RATE_LIMITED)

    with pytest.raises(DependencyFailure) as failure:
        run(handler, monkeypatch)
    assert failure.value.temporary


def test_text_limits_reach_the_provider_as_a_rule_not_a_cap(monkeypatch):
    """2026-11-25: a strict provider stopped two driver requests at exactly 160 characters,
    mid-sentence. The limit goes as words in the description; our validation keeps it."""
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["response_format"]["json_schema"]["schema"])
        return httpx.Response(200, json=answer("OpenAI"))

    monkeypatch.setenv("OPENROUTER_API_KEY", "SECRET-ROUTER-KEY")
    schema = {
        "type": "object",
        "properties": {"request": {"type": "string", "maxLength": 160, "description": "Ask."}},
    }
    model = LiveCoordinationModel(
        load_geo_settings(SETTINGS),
        transport=httpx.MockTransport(handler),
        schema={"type": "object"},
        schema_name="length_check",
    ).with_schema(schema, "length_check")

    async def scenario():
        context = EvaluationContext(GeographicLimits(model_retries=1), UsageAllowance())
        context.start_model()
        return await model.complete([{"role": "user", "content": "x"}], context)

    asyncio.run(scenario())
    (request,) = [p["properties"]["request"] for p in sent]
    assert "maxLength" not in request
    assert request["description"] == "Ask. At most 160 characters; end with a complete sentence."
    assert schema["properties"]["request"]["maxLength"] == 160  # the caller's schema is unchanged
