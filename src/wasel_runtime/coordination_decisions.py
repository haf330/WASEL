"""OpenAI's Decisions API through OpenRouter's alpha endpoint, for reply routing (M118).

One `choice` question per call. The request pins the OpenAI provider with no fallback and asks
for `data_collection: deny`. It does not require zero data retention: no zero-retention
endpoint serves this model on OpenRouter (M119), and the owner accepted that for routing
calls only (M120). The endpoint is alpha; its shape may change.
"""

import json
import os
import time
from decimal import Decimal, InvalidOperation

import httpx

from wasel_core.coordination.routing import CaseChoice
from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_runtime.geography.http import JsonHTTP

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
DECISIONS_MODEL = "openai/gpt-6-luna-decisions"
DECISIONS_PROVIDER = "openai"
# Listed on OpenRouter on 2026-11-15: $0.10 per million input tokens, output not charged.
INPUT_USD_PER_MILLION = Decimal("0.10")
MAX_INPUT_BYTES = 60_000


class LiveDecisionsChooser:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    async def choose(
        self, state: dict, instructions: str, criteria: dict[str, str], context: EvaluationContext
    ) -> CaseChoice:
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise DependencyFailure("missing_credentials")
        body = {
            "model": DECISIONS_MODEL,
            "state": state,
            "questions": {
                "case": {"type": "choice", "instructions": instructions, "criteria": criteria}
            },
            "provider": {
                "only": [DECISIONS_PROVIDER],
                "allow_fallbacks": False,
                "data_collection": "deny",
                "max_price": {"prompt": float(INPUT_USD_PER_MILLION), "completion": 0},
            },
        }
        size = len(json.dumps(body, ensure_ascii=False).encode())
        if size > MAX_INPUT_BYTES:
            raise DependencyFailure("model_input_limit")
        # Bytes are a conservative token bound; output is not charged.
        upper = Decimal(size + 1024) * INPUT_USD_PER_MILLION / Decimal(1_000_000)
        started = time.monotonic()
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            reply = await JsonHTTP(client).request(
                "POST",
                DECISIONS_URL,
                context=context,
                timeout=context.remaining(context.limits.model_seconds),
                upper_usd=upper,
                body=body,
                headers={"Authorization": "Bearer " + key},
            )
        return self._answer(reply, context, time.monotonic() - started)

    @staticmethod
    def _answer(reply: dict, context: EvaluationContext, elapsed: float) -> CaseChoice:
        try:
            if "error" in reply:
                raise DependencyFailure("model_refused_or_invalid_response")
            model = reply.get("model")
            if not isinstance(model, str) or not model.startswith(DECISIONS_MODEL):
                raise DependencyFailure("unexpected_model")
            provider = reply.get("provider")
            if not isinstance(provider, str) or provider.casefold() != DECISIONS_PROVIDER:
                raise DependencyFailure("unexpected_provider")
            answer = reply["answers"]["case"]
            if answer.get("type") == "refusal":
                raise DependencyFailure("model_refusal")
            if answer.get("type") != "choice":
                raise DependencyFailure("invalid_model_response")
            probabilities = {
                str(option): float(value) for option, value in answer["probabilities"].items()
            }
            if any(not 0 <= value <= 1 for value in probabilities.values()):
                raise DependencyFailure("invalid_model_response")
            usage = reply.get("usage") or {}
            cost = usage.get("cost")
            if cost is not None:
                cost = Decimal(str(cost))
                if not cost.is_finite() or cost < 0:
                    raise DependencyFailure("invalid_usage_metadata")
            context.record(
                "model",
                model=model,
                provider=provider,
                elapsed_seconds=elapsed,
                prompt_tokens=usage.get("input_tokens"),
                completion_tokens=usage.get("output_tokens"),
                reported_cost_usd=str(cost) if cost is not None else None,
            )
            return CaseChoice(
                choice=str(answer["choice"]),
                probabilities=probabilities,
                confidence=answer.get("confidence"),
            )
        except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
            raise DependencyFailure("invalid_model_response") from None
