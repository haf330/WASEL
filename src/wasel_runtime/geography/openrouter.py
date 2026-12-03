"""One explicit OpenRouter endpoint, structured actions and bounded temporary retries."""

import asyncio
import json
import time
from decimal import Decimal, InvalidOperation

from wasel_core import tracing
from wasel_core.geography.execution import DependencyFailure, EvaluationContext, LimitReached
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.settings import ModelEndpoint
from wasel_runtime.grader_keys import model_key

# Failures another provider route cannot fix: our own keys, ledger and input size.
LOCAL_FAILURES = frozenset({"missing_credentials", "usage_ledger_unavailable", "model_input_limit"})


def next_route_may_help(failure: DependencyFailure) -> bool:
    """Owner, 2026-11-24: any provider-side failure, an access refusal included, moves to the
    next route (OpenAI, then Azure, then Claude Haiku); our own limits and setup do not."""
    return not isinstance(failure, LimitReached) and failure.code not in LOCAL_FAILURES


class RouteChain:
    """One structured call tried on each provider route in order, as `OpenRouterModel`."""

    def __init__(
        self,
        http: JsonHTTP,
        api_key: str,
        endpoints,
        *,
        schema: dict,
        schema_name: str = "geographic_action",
    ) -> None:
        self.endpoints = tuple(endpoints)
        self.models = tuple(
            OpenRouterModel(http, api_key, endpoint, schema=schema, schema_name=schema_name)
            for endpoint in self.endpoints
        )

    async def complete(self, messages: list[dict], context: EvaluationContext) -> str:
        for number, model in enumerate(self.models):
            if number:
                context.start_model()
                context.record(
                    "model_fallback", model=model.endpoint.model, provider=model.endpoint.provider
                )
            try:
                with tracing.step(
                    "model_route",
                    layer="model_provider",
                    provider=model.endpoint.provider,
                    fallback_from=self.endpoints[number - 1].provider if number else None,
                ) as route:
                    tracing.attempt(route, number + 1, of=len(self.models))
                    return await model.complete(messages, context)
            except DependencyFailure as failure:
                if number == len(self.models) - 1 or not next_route_may_help(failure):
                    raise
        raise DependencyFailure("temporarily_unavailable", temporary=True)


def strict_schema(value):
    """Require all nullable fields explicitly for compatible strict-schema endpoints."""
    if isinstance(value, list):
        return [strict_schema(v) for v in value]
    if not isinstance(value, dict):
        return value
    if "$ref" in value:
        # OpenAI's strict format allows nothing beside a reference ("$ref cannot have keywords
        # {'description'}"); Pydantic puts a field's description there (owner, 2026-11-26).
        return {"$ref": value["$ref"]}
    value = {k: strict_schema(v) for k, v in value.items() if k not in {"default", "title"}}
    if value.get("type") == "object":
        value["additionalProperties"] = False
        value["required"] = list(value.get("properties", {}))
    return value


# OpenRouter can answer HTTP 200 with an error body, such as code 429 "temporarily rate-limited
# upstream" (owner, 2026-11-12: seen in live coordination plays). These codes mean "retry
# shortly", as the same HTTP statuses do.
TEMPORARY_ERROR_CODES = frozenset({408, 429, 500, 502, 503, 504})


def _temporary_error(error) -> bool:
    if not isinstance(error, dict):
        return False
    try:
        code = int(error.get("code"))
    except (TypeError, ValueError):
        code = None
    metadata = error.get("metadata") if isinstance(error.get("metadata"), dict) else {}
    return code in TEMPORARY_ERROR_CODES or metadata.get("error_type") == "rate_limit_exceeded"


def _last_model_event(context) -> dict | None:
    return next((e for e in reversed(context.events) if e.get("kind") == "model"), None)


def _finish_reason(span, reply) -> None:
    try:
        reason = reply["choices"][0].get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError):
        return
    if isinstance(reason, str):
        span.set_attribute("gen_ai.response.finish_reasons", [reason])


def _attributes_tries(span, number: int) -> None:
    span.set_attribute("wasel.tries", number)


class OpenRouterModel:
    # Pause before each retry: provider throttling arrives in short bursts, so an
    # immediate retry usually fails too. The last delay repeats for later retries.
    retry_delays: tuple[float, ...] = (2.0, 6.0)

    def __init__(
        self,
        http: JsonHTTP,
        api_key: str,
        endpoint: ModelEndpoint,
        *,
        schema: dict,
        schema_name: str = "geographic_action",
    ) -> None:
        self.http = http
        self.schema_name = schema_name
        self.api_key = api_key
        self.endpoint = endpoint
        self.schema = strict_schema(schema)

    async def complete(self, messages: list[dict], context: EvaluationContext) -> str:
        encoded = json.dumps(messages, ensure_ascii=False).encode()
        if len(encoded) > self.endpoint.max_input_bytes:
            raise DependencyFailure("model_input_limit")
        # UTF-8 bytes plus protocol/schema overhead is deliberately conservative.
        input_bound = len(encoded) + len(json.dumps(self.schema).encode()) + 4096
        upper = (
            Decimal(input_bound) * self.endpoint.input_usd_per_million
            + self.endpoint.max_output_tokens * self.endpoint.output_usd_per_million
        ) / Decimal(1_000_000)
        payload = self._payload(messages)
        # Tracing step 2b: one step per call, one child step per try.
        with tracing.step(
            f"model_call:{self.schema_name}",
            layer="model_provider",
            **{
                "gen_ai.operation.name": "chat",
                "gen_ai.system": "openrouter",
                "gen_ai.request.model": self.endpoint.model,
                "gen_ai.request.max_tokens": self.endpoint.max_output_tokens,
                "wasel.provider": self.endpoint.provider,
                "wasel.reasoning_effort": self.endpoint.reasoning_effort,
                "wasel.upper_usd": str(upper),
            },
        ) as call:
            tracing.content(call, "input", json.dumps(messages, ensure_ascii=False))
            number = 0
            while True:
                number += 1
                started = time.monotonic()
                try:
                    with tracing.step("model_try", layer="model_provider") as try_span:
                        tracing.attempt(try_span, number)
                        try:
                            async with asyncio.timeout(
                                context.remaining(context.limits.model_seconds)
                            ):
                                key = model_key(self.api_key)
                                if not key:
                                    raise DependencyFailure("missing_credentials")
                                reply = await self.http.request(
                                    "POST",
                                    "https://openrouter.ai/api/v1/chat/completions",
                                    context=context,
                                    timeout=context.remaining(context.limits.model_seconds),
                                    upper_usd=upper,
                                    body=payload,
                                    reported_cost=self._settlement_cost,
                                    headers={"Authorization": "Bearer " + key},
                                )
                        except TimeoutError:
                            tracing.fail(try_span, source="dependency", raw="model_timeout")
                            raise
                        _finish_reason(try_span, reply)
                        content = self._content(reply, context, time.monotonic() - started)
                        tracing.usage(try_span, _last_model_event(context))
                    # The try carries the cost; the call repeats the rest (review 2026-11-22).
                    tracing.usage(call, _last_model_event(context), cost=False)
                    _attributes_tries(call, number)
                    tracing.content(call, "output", content)
                    return content
                except (DependencyFailure, TimeoutError) as error:
                    temporary = isinstance(error, TimeoutError) or error.temporary
                    if not temporary or context.model_retries >= context.limits.model_retries:
                        _attributes_tries(call, number)
                        if isinstance(error, TimeoutError):
                            tracing.mark_current("dependency", "model_timeout")
                            raise DependencyFailure("model_timeout") from None
                        raise
                    context.model_retries += 1
                    if self.retry_delays:
                        delay = self.retry_delays[
                            min(context.model_retries, len(self.retry_delays)) - 1
                        ]
                        call.add_event("retry_wait", {"seconds": float(delay), "after_try": number})
                        await asyncio.sleep(context.remaining(delay))
                    context.start_model()
                    context.record("model_retry", code="temporary_transport_failure")

    def _payload(self, messages: list[dict]) -> dict:
        """The request body; a subclass may ask for something other than one JSON answer."""
        payload = {
            "model": self.endpoint.model,
            "messages": messages,
            self.endpoint.token_parameter: self.endpoint.max_output_tokens,
            "provider": {
                "only": [self.endpoint.provider],
                "allow_fallbacks": False,
                "require_parameters": True,
                **(
                    {"data_collection": "deny", "zdr": True}
                    if self.endpoint.zero_data_retention
                    else {}
                ),
                "max_price": {
                    "prompt": float(self.endpoint.input_usd_per_million),
                    "completion": float(self.endpoint.output_usd_per_million),
                },
            },
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": self.schema_name,
                    "strict": True,
                    "schema": self.schema,
                },
            },
        }
        if self.endpoint.reasoning_effort is not None:
            payload["reasoning"] = {"effort": self.endpoint.reasoning_effort}
        return payload

    def _settlement_cost(self, reply: dict) -> Decimal | None:
        provider = reply.get("provider")
        expected_provider = self.endpoint.response_provider or self.endpoint.provider
        if (
            "error" in reply
            or reply.get("model") != self.endpoint.model
            or not isinstance(provider, str)
            or provider.casefold() != expected_provider.casefold()
        ):
            return None
        usage = reply.get("usage")
        if not isinstance(usage, dict) or usage.get("cost") is None:
            return None
        try:
            actual = Decimal(str(usage["cost"]))
        except InvalidOperation:
            return None
        return actual if actual.is_finite() and actual >= 0 else None

    def _content(self, reply: dict, context: EvaluationContext, elapsed: float) -> str:
        try:
            if "error" in reply:
                if _temporary_error(reply["error"]):
                    raise DependencyFailure("temporarily_unavailable", temporary=True)
                raise DependencyFailure("model_refused_or_invalid_response")
            if reply.get("model") != self.endpoint.model:
                raise DependencyFailure("unexpected_model")
            # Returned provider labels may differ in case, but must identify the configured slug.
            actual_provider = reply.get("provider")
            if not isinstance(actual_provider, str):
                raise DependencyFailure("missing_provider_identity")
            if (
                actual_provider.casefold()
                != (self.endpoint.response_provider or self.endpoint.provider).casefold()
            ):
                raise DependencyFailure("unexpected_provider")
            choices = reply.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise DependencyFailure("invalid_model_response")
            message = choices[0].get("message")
            if not isinstance(message, dict):
                raise DependencyFailure("invalid_model_response")
            if message.get("refusal"):
                raise DependencyFailure("model_refusal")
            content = self._answer(message)
            usage = reply.get("usage") or {}
            if not isinstance(usage, dict):
                raise DependencyFailure("invalid_usage_metadata")
            cost = usage.get("cost")
            if cost is not None:
                cost = Decimal(str(cost))
                if not cost.is_finite() or cost < 0:
                    raise DependencyFailure("invalid_usage_metadata")
            for field in ("prompt_tokens", "completion_tokens"):
                token_count = usage.get(field)
                if token_count is not None and (type(token_count) is not int or token_count < 0):
                    raise DependencyFailure("invalid_usage_metadata")
            cached = usage.get("prompt_tokens_details") or {}
            cache_count = cached.get("cached_tokens") if isinstance(cached, dict) else None
            if cache_count is not None and (type(cache_count) is not int or cache_count < 0):
                raise DependencyFailure("invalid_usage_metadata")
            context.record(
                "model",
                model=self.endpoint.model,
                provider=actual_provider,
                elapsed_seconds=elapsed,
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                cached_tokens=cached.get("cached_tokens") if isinstance(cached, dict) else None,
                # SV63: prompt tokens newly saved for reuse (billed at the cache-write price).
                cache_write_tokens=cached.get("cache_write_tokens")
                if isinstance(cached, dict)
                else None,
                reported_cost_usd=str(cost) if cost is not None else None,
            )
            return content
        except (KeyError, IndexError, TypeError, InvalidOperation):
            raise DependencyFailure("invalid_model_response") from None

    def _answer(self, message: dict) -> str:
        """What the call returns from the model's message: here its one JSON answer."""
        content = message["content"]
        if not isinstance(content, str) or not content.strip():
            raise DependencyFailure("invalid_model_response")
        return content
