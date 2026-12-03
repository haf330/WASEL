"""Explicit endpoint/privacy/structured-output/retry checks against mocked HTTP."""

import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    UsageAllowance,
)
from wasel_core.geography.tool_loop import LoopAction
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import ModelEndpoint

ENDPOINT = ModelEndpoint(
    model="fixture/model",
    provider="FixtureProvider",
    input_usd_per_million="1",
    output_usd_per_million="2",
)

SCHEMA = LoopAction.model_json_schema()


def reply(**changes):
    return {
        "model": "fixture/model",
        "provider": "FixtureProvider",
        "choices": [{"message": {"content": '{"action":"finish"}'}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": "0.00014"},
        **changes,
    }


def invoke(handler, *, limits=None, endpoint=ENDPOINT):
    async def scenario():
        context = EvaluationContext(limits or GeographicLimits(), UsageAllowance())
        context.start_model()
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), trust_env=False
        ) as client:
            model = OpenRouterModel(JsonHTTP(client), "SECRET-ROUTER-KEY", endpoint, schema=SCHEMA)
            result = await model.complete([{"role": "user", "content": "fixture address"}], context)
            return result, context

    return asyncio.run(scenario())


def test_explicit_model_provider_privacy_no_fallback_or_response_cache_and_usage():
    def handler(request):
        assert request.url == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer SECRET-ROUTER-KEY"
        body = json.loads(request.content)
        assert body["model"] == "fixture/model"
        assert body["provider"]["only"] == ["FixtureProvider"]
        assert body["provider"]["allow_fallbacks"] is False
        assert body["provider"]["zdr"] is True
        assert body["provider"]["data_collection"] == "deny"
        assert body["provider"]["require_parameters"] is True
        assert body["response_format"]["json_schema"]["strict"] is True
        assert not {"models", "route", "preset", "plugins"}.intersection(body)
        assert not any("cache" in name.lower() for name in request.headers)
        schema = body["response_format"]["json_schema"]["schema"]
        assert set(schema["required"]) == set(schema["properties"])
        return httpx.Response(200, json=reply())

    result, context = invoke(handler)
    assert result == '{"action":"finish"}'
    assert context.model_attempts == 1
    assert context.events[-1]["reported_cost_usd"] == "0.00014"
    assert context.events[-1]["cached_tokens"] is None
    assert context.allowance.reserved_usd == Decimal("0.00014")
    assert "SECRET" not in json.dumps(context.events)


@pytest.mark.parametrize("reported", ["0.00014", "0", None])
def test_budget_reuses_only_the_unused_part_of_a_known_cost(tmp_path, reported):
    from wasel_core.geography.execution import LimitReached
    from wasel_runtime.geography.usage import UsageLedger

    async def scenario():
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json=reply(usage={"cost": reported}))

        path = tmp_path / "budget.sqlite3"
        # This fits one worst-case request plus the small reported first cost.
        limit = Decimal("0.013")
        UsageLedger.initialize(path, limit)
        ledger = UsageLedger(path, limit)
        context = EvaluationContext(GeographicLimits(), ledger)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = OpenRouterModel(JsonHTTP(client), "key", ENDPOINT, schema=SCHEMA)
            messages = [{"role": "user", "content": "fixture address"}]
            await model.complete(messages, context)
            if reported is None:
                first_bound = ledger.reserved_usd
                assert first_bound > 0
                with pytest.raises(LimitReached, match="usage_budget_exhausted"):
                    await model.complete(messages, context)
                assert ledger.reserved_usd == first_bound
                assert len(calls) == 1
            else:
                await model.complete(messages, context)
                assert ledger.reserved_usd == 2 * Decimal(reported)
                assert len(calls) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_temporary_model_service_failure_retries_once(status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status) if len(calls) == 1 else httpx.Response(200, json=reply())

    _, context = invoke(handler)
    assert context.model_retries == 1
    assert context.model_attempts == len(calls) == 2
    bounds = [Decimal(e["reserved_upper_usd"]) for e in context.events if e["kind"] == "http"]
    assert context.allowance.reserved_usd == bounds[0] + Decimal("0.00014")


def test_retries_pause_after_throttling(monkeypatch):
    monkeypatch.undo()  # the configured pauses, not the suite's zero-second ones
    pauses = []

    async def pause(seconds):
        pauses.append(seconds)

    monkeypatch.setattr("wasel_runtime.geography.openrouter.asyncio.sleep", pause)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429) if len(calls) < 3 else httpx.Response(200, json=reply())

    _, context = invoke(handler, limits=GeographicLimits(model_retries=2))
    assert pauses == [2.0, 6.0] and context.model_retries == 2


@pytest.mark.parametrize(
    "error",
    [
        {
            "code": 429,
            "message": "temporarily rate-limited upstream",
            "metadata": {"error_type": "rate_limit_exceeded"},
        },
        {"code": "503", "message": "unavailable"},
        {"message": "busy", "metadata": {"error_type": "rate_limit_exceeded"}},
    ],
)
def test_a_temporary_error_body_is_retried(error):
    calls = []

    def handler(request):
        calls.append(request)
        return (
            httpx.Response(200, json={"error": error})
            if len(calls) == 1
            else httpx.Response(200, json=reply())
        )

    _, context = invoke(handler)
    assert context.model_retries == 1 and len(calls) == 2


def test_a_refusal_error_body_is_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"error": {"code": 400, "message": "invalid request"}})

    with pytest.raises(DependencyFailure, match="model_refused_or_invalid_response"):
        invoke(handler)
    assert len(calls) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 302])
def test_permanent_errors_and_redirects_never_trigger_hidden_retry(status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status)

    with pytest.raises(DependencyFailure):
        invoke(handler)
    assert len(calls) == 1


def test_llm_retry_is_shared_across_model_turns():
    async def scenario():
        context = EvaluationContext(GeographicLimits(), UsageAllowance())
        calls = []

        def handler(request):
            calls.append(request)
            return (
                httpx.Response(503) if len(calls) in (1, 3) else httpx.Response(200, json=reply())
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = OpenRouterModel(JsonHTTP(client), "secret", ENDPOINT, schema=SCHEMA)
            context.start_model()
            await model.complete([], context)
            context.start_model()
            with pytest.raises(DependencyFailure, match="temporarily_unavailable"):
                await model.complete([], context)
        assert len(calls) == context.model_attempts == 3
        assert context.model_retries == 1

    asyncio.run(scenario())


def test_zero_configured_model_retries():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503)

    with pytest.raises(DependencyFailure):
        invoke(handler, limits=GeographicLimits(model_retries=0))
    assert len(calls) == 1


@pytest.mark.parametrize(
    "body",
    [
        reply(model="other/model"),
        reply(provider="OtherProvider"),
        reply(provider=None),
        reply(choices=[]),
        reply(choices=[{"message": {"refusal": "No"}}]),
        reply(usage={"prompt_tokens": "private malicious data"}),
        reply(usage={"cost": "NaN"}),
        reply(usage={"cost": "-1"}),
        {"error": {"message": "secret raw provider error"}},
    ],
)
def test_unusable_or_mismatched_response_fails_without_echoing_provider_data(body):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=body)

    with pytest.raises(DependencyFailure) as error:
        invoke(handler)
    assert "secret" not in str(error.value)
    assert "private" not in str(error.value)
    assert len(calls) == 1


def test_input_bound_prevents_dispatch():
    def no_network(request):
        pytest.fail("oversized model input dispatched")

    tiny = ModelEndpoint.model_validate(ENDPOINT.model_dump() | {"max_input_bytes": 1})
    with pytest.raises(DependencyFailure, match="model_input_limit"):
        invoke(no_network, endpoint=tiny)


def test_response_size_is_bounded():
    with pytest.raises(DependencyFailure, match="provider_response_too_large"):
        invoke(lambda r: httpx.Response(200, content=b"x" * 1_000_001))


def test_unapproved_origin_is_rejected_without_credentials_dispatch():
    async def scenario():
        def no_network(request):
            pytest.fail("unapproved host contacted")

        async with httpx.AsyncClient(transport=httpx.MockTransport(no_network)) as client:
            context = EvaluationContext(GeographicLimits(), UsageAllowance())
            with pytest.raises(ValueError, match="unapproved_provider_origin"):
                await JsonHTTP(client).request(
                    "POST",
                    "https://attacker.example/",
                    context=context,
                    timeout=1,
                    upper_usd=Decimal("0"),
                    headers={"Authorization": "secret"},
                )
        assert context.allowance.reserved_usd == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("choices", [None, {}, [], [None], [{"message": []}]])
def test_malformed_nested_response_is_dependency_failure(choices):
    with pytest.raises(DependencyFailure, match="invalid_model_response"):
        invoke(lambda _: httpx.Response(200, json=reply(choices=choices)))


def test_explicit_verified_provider_display_label():
    endpoint = ModelEndpoint.model_validate(
        ENDPOINT.model_dump()
        | {"provider": "fixture-slug/turbo", "response_provider": "FixtureProvider"}
    )
    _, context = invoke(lambda _: httpx.Response(200, json=reply()), endpoint=endpoint)
    assert context.events[-1]["provider"] == "FixtureProvider"


def test_luna_azure_uses_configured_token_and_reasoning_parameters():
    endpoint = ENDPOINT.model_copy(
        update={
            "model": "openai/gpt-6-luna",
            "provider": "azure",
            "response_provider": "Azure",
            "token_parameter": "max_completion_tokens",
            "reasoning_effort": "none",
        }
    )

    def handler(request):
        body = json.loads(request.content)
        assert body["max_completion_tokens"] == endpoint.max_output_tokens
        assert "max_tokens" not in body
        assert body["reasoning"] == {"effort": "none"}
        assert body["provider"]["only"] == ["azure"]
        return httpx.Response(200, json=reply(model=endpoint.model, provider="Azure"))

    invoke(handler, endpoint=endpoint)
