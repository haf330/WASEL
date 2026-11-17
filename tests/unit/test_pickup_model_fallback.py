"""SV35: the pickup model uses OpenAI first and falls back to Azure while OpenAI stays
temporarily unavailable; the Azure route keeps its zero-data-retention request. Mocked HTTP."""

import asyncio
import json
from pathlib import Path

import httpx

from wasel_core.geography.execution import EvaluationContext, GeographicLimits, UsageAllowance
from wasel_runtime.geography.settings import load_geo_settings
from wasel_runtime.pickup_conversation import LivePickupModel

SETTINGS = Path(__file__).resolve().parents[2] / "examples/pickup-luna.toml"
RATE_LIMITED = {"error": {"code": 429, "message": "temporarily rate-limited upstream"}}


def test_openai_first_then_azure_with_its_own_data_rules(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "TEST-KEY")
    routes = []

    def handler(request):
        body = json.loads(request.content)
        routes.append((body["provider"]["only"][0], body["provider"].get("zdr")))
        if body["provider"]["only"][0] == "openai":
            return httpx.Response(200, json=RATE_LIMITED)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-6-luna",
                "provider": "Azure",
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": "0.000002"},
            },
        )

    model = LivePickupModel(load_geo_settings(SETTINGS), transport=httpx.MockTransport(handler))

    async def scenario():
        context = EvaluationContext(GeographicLimits(model_retries=1), UsageAllowance())
        context.start_model()
        return await model.complete([{"role": "user", "content": "x"}], context), context

    result, context = asyncio.run(scenario())
    assert result == '{"ok": true}'
    assert routes == [("openai", None), ("openai", None), ("azure", True)]
    assert any(e.get("kind") == "model_fallback" for e in context.events)
