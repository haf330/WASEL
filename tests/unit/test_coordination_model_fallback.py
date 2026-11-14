"""The coordination model falls back to the next configured provider while the first stays
temporarily unavailable (owner, 2026-11-12), against mocked HTTP."""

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


def answer(provider):
    return {
        "model": "openai/gpt-6-luna",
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


def test_the_settings_list_luna_on_azure_then_on_openai():
    candidates = load_geo_settings(SETTINGS).candidates
    assert [(c.model, c.provider) for c in candidates] == [
        ("openai/gpt-6-luna", "azure"),
        ("openai/gpt-6-luna", "openai"),
    ]
    assert candidates[0].input_usd_per_million == candidates[1].input_usd_per_million


def test_a_rate_limited_first_provider_falls_back_to_the_next(monkeypatch):
    providers = []

    def handler(request):
        provider = json.loads(request.content)["provider"]["only"][0]
        providers.append(provider)
        return httpx.Response(200, json=RATE_LIMITED if provider == "azure" else answer("OpenAI"))

    result, context = run(handler, monkeypatch)
    assert result == '{"ok": true}'
    assert providers == ["azure", "azure", "openai"]  # one retry on Azure, then the fallback
    assert any(
        e.get("kind") == "model_fallback" and e.get("provider") == "openai" for e in context.events
    )
    assert "SECRET" not in json.dumps(context.events)


def test_a_permanent_failure_does_not_fall_back(monkeypatch):
    providers = []

    def handler(request):
        providers.append(json.loads(request.content)["provider"]["only"][0])
        return httpx.Response(200, json={"error": {"code": 400, "message": "invalid request"}})

    with pytest.raises(DependencyFailure, match="model_refused_or_invalid_response"):
        run(handler, monkeypatch)
    assert providers == ["azure"]


def test_when_every_provider_is_rate_limited_the_failure_stays_temporary(monkeypatch):
    def handler(request):
        return httpx.Response(200, json=RATE_LIMITED)

    with pytest.raises(DependencyFailure) as failure:
        run(handler, monkeypatch)
    assert failure.value.temporary
