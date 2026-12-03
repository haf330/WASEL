"""The reworked case agent on a live model, with built-in tool calling (loop rework step 5).

Same settings, usage ledger, retries and provider order as the investigator
(`examples/coordination-decision.toml`: OpenAI, then Azure, then Claude Haiku), all through
OpenRouter, which turns each provider's tool calls into one format. Checked 2026-11-29 on
OpenRouter's public endpoint list: all three routes accept `tools`, `tool_choice` and
`reasoning`. The case agent runs at high reasoning effort (owner, 2026-11-28).

`live_case_coordinator` builds the grader playground coordinator and supports
story plays (`python -m wasel_runtime.evaluation run --case-agent`).
"""

import json
import os
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import httpx

from wasel_core import tracing
from wasel_core.coordination.baselines import SIMPLE, ManagerFirstWake
from wasel_core.coordination.case_agent.plug import CaseAgentCoordinator, CaseAgentLoop
from wasel_core.coordination.case_agent.reader import PROMPT as READER_PROMPT
from wasel_core.coordination.case_agent.reader import Verdict
from wasel_core.coordination.case_agent.wake import ModelTurn, ToolCall
from wasel_core.coordination.routing import ReplyRouter, RoutingDecision
from wasel_core.domain.records import utc_now
from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_runtime.coordination_agent import (
    ROUTER_AGREEING_TRIES,
    ROUTER_MAX_OUTPUT_TOKENS,
    LiveCoordinationModel,
    without_length_caps,
)
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel, next_route_may_help
from wasel_runtime.geography.settings import GeoSettings, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.grader_keys import model_key

CASE_AGENT_EFFORT = "high"


def inline_refs(schema: dict) -> dict:
    """The schema with `$ref`s replaced by their definitions, which every provider reads."""
    defs = schema.get("$defs", {})

    def walk(value):
        if isinstance(value, list):
            return [walk(v) for v in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            found = defs[value["$ref"].rsplit("/", 1)[-1]]
            extra = {k: v for k, v in value.items() if k != "$ref"}
            return walk({**found, **extra})
        return {k: walk(v) for k, v in value.items() if k not in ("$defs", "title")}

    return walk(schema)


def provider_tools(specs) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec["description"],
                "parameters": without_length_caps(inline_refs(spec["parameters"])),
            },
        }
        for spec in specs
    ]


def provider_messages(messages: list[dict]) -> list[dict]:
    """The wake's messages in the chat format: assistant tool calls and their results."""
    out = []
    for message in messages:
        role = message["role"]
        if role == "assistant":
            entry = {"role": "assistant", "content": message.get("content")}
            if message.get("calls"):
                entry["tool_calls"] = [
                    {
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                        },
                    }
                    for call in message["calls"]
                ]
            out.append(entry)
        elif role == "tool":
            out.append(
                {"role": "tool", "tool_call_id": message["id"], "content": message["content"]}
            )
        else:
            out.append({"role": role, "content": message["content"]})
    return out


class ToolCallingModel(OpenRouterModel):
    """One step: the model may answer with text, tool calls, or both."""

    def __init__(self, http, api_key, endpoint, *, tools: list[dict]):
        super().__init__(
            http, api_key, endpoint, schema={"type": "object"}, schema_name="case_step"
        )
        self.tools = tools
        # The cost bound counts the request's size; the tool list is part of it.
        self.schema = {"tools": tools}

    def _payload(self, messages):
        payload = super()._payload(messages)
        payload.pop("response_format")
        payload["tools"] = self.tools
        payload["tool_choice"] = "auto"
        # No `parallel_tool_calls`: with `require_parameters` every route refused it (smoke play,
        # 2026-11-29); the models make several calls in one step without it.
        return payload

    def _answer(self, message: dict) -> str:
        calls = []
        for call in message.get("tool_calls") or ():
            raw = call["function"].get("arguments") or "{}"
            try:
                arguments = json.loads(raw)
            except json.JSONDecodeError:
                arguments = {"unreadable_arguments": raw[:500]}
            if not isinstance(arguments, dict):
                arguments = {"unreadable_arguments": raw[:500]}
            calls.append(
                {"id": call["id"], "name": call["function"]["name"], "arguments": arguments}
            )
        text = message.get("content")
        if not calls and not (isinstance(text, str) and text.strip()):
            raise DependencyFailure("invalid_model_response")
        return json.dumps({"text": text, "calls": calls}, ensure_ascii=False)


class LiveCaseModel:
    """The `CaseModel` port on OpenRouter, trying the settings' providers in order."""

    def __init__(
        self,
        settings: GeoSettings,
        *,
        allowance=None,
        transport=None,
        effort=None,
        on_model: Callable[[str], None] | None = None,
    ):
        effort = effort or CASE_AGENT_EFFORT
        self.endpoints = tuple(
            e.model_copy(update={"reasoning_effort": effort}) for e in settings.candidates
        )
        self.limits, self.allowance, self.transport = settings.limits, allowance, transport
        self.last_context: EvaluationContext | None = None
        self.cost = Decimal(0)  # reported cost of every call so far
        self.on_model = on_model

    def _count(self, context) -> None:
        for event in context.events:
            if event.get("kind") == "model" and event.get("reported_cost_usd"):
                self.cost += Decimal(event["reported_cost_usd"])

    async def step(self, messages, tools) -> ModelTurn:
        key = os.environ.get("OPENROUTER_API_KEY", "")
        if not model_key(key):
            raise DependencyFailure("missing_credentials")
        context = EvaluationContext(self.limits, self.allowance)
        self.last_context = context
        try:
            return await self._step(context, key, messages, tools)
        finally:
            self._count(context)
            if self.on_model is not None:
                for event in context.events:
                    if event.get("kind") == "model" and event.get("model"):
                        self.on_model(event["model"])

    async def _step(self, context, key, messages, tools) -> ModelTurn:
        chat, specs = provider_messages(messages), provider_tools(tools)
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            for number, endpoint in enumerate(self.endpoints):
                context.start_model()
                if number:
                    context.record(
                        "model_fallback", model=endpoint.model, provider=endpoint.provider
                    )
                model = ToolCallingModel(JsonHTTP(client), key, endpoint, tools=specs)
                try:
                    with tracing.step(
                        "model_route", layer="model_provider", provider=endpoint.provider
                    ):
                        answer = json.loads(await model.complete(chat, context))
                    return ModelTurn(
                        text=answer["text"],
                        calls=tuple(ToolCall(**call) for call in answer["calls"]),
                    )
                except DependencyFailure as failure:
                    if number == len(self.endpoints) - 1 or not next_route_may_help(failure):
                        raise
        raise DependencyFailure("temporarily_unavailable", temporary=True)


READER_EFFORT = "low"  # owner-approved plan: the second reader is Luna at low effort
READER_MAX_OUTPUT_TOKENS = 3000


class LiveMessageReader:
    """The second reader on the live model (step 6). Its cost is added to `counter.cost`, so
    a wake's recorded cost includes its checks."""

    def __init__(self, settings: GeoSettings, *, allowance=None, transport=None, counter=None):
        low = settings.model_copy(
            update={
                "candidates": tuple(
                    e.model_copy(
                        update={
                            "reasoning_effort": READER_EFFORT,
                            "max_output_tokens": READER_MAX_OUTPUT_TOKENS,
                        }
                    )
                    for e in settings.candidates
                )
            }
        )
        self.model = LiveCoordinationModel(
            low,
            transport=transport,
            schema=Verdict.model_json_schema(),
            schema_name="case_reader",
        )
        self.limits, self.allowance, self.counter = settings.limits, allowance, counter

    async def read(self, brief: dict) -> Verdict:
        context = EvaluationContext(self.limits, self.allowance)
        context.start_model()
        try:
            raw = await self.model.complete(
                [
                    {"role": "system", "content": READER_PROMPT},
                    {"role": "user", "content": json.dumps(brief, ensure_ascii=False)},
                ],
                context,
            )
        finally:
            if self.counter is not None:
                self.counter._count(context)
        return Verdict.model_validate_json(raw)


def live_case_coordinator(
    store,
    messaging,
    company,
    policy,
    settings_path: Path,
    *,
    actor_reference: str,
    clock=None,
    transport: httpx.AsyncBaseTransport | None = None,
    on_model: Callable[[str], None] | None = None,
    reader: bool = True,
    baseline: str | None = None,
    allow_missing_key: bool = False,
) -> CaseAgentCoordinator:
    """Today's coordinator and reply router with the case agent plugged in (story plays).

    The router is the investigator's (Luna, low reasoning, three agreeing tries); both it and
    the case agent reserve every call in the settings' usage ledger."""
    settings = load_geo_settings(settings_path)
    if settings.pricing_checked_at is None or not settings.provider_terms_checked:
        raise ValueError("coordination model pricing and provider terms must be verified")
    if not allow_missing_key and not os.environ.get("OPENROUTER_API_KEY"):
        raise ValueError("missing_credentials: OPENROUTER_API_KEY required")
    ledger = UsageLedger(settings.usage_ledger, settings.total_usage_usd)
    router_settings = settings.model_copy(
        update={
            "candidates": tuple(
                e.model_copy(
                    update={
                        "max_output_tokens": ROUTER_MAX_OUTPUT_TOKENS,
                        "reasoning_effort": "low",
                    }
                )
                for e in settings.candidates
            )
        }
    )
    router = ReplyRouter(
        LiveCoordinationModel(
            router_settings,
            transport=transport,
            schema=RoutingDecision.model_json_schema(),
            schema_name="coordination_reply_route",
        ),
        agreeing_tries=ROUTER_AGREEING_TRIES,
        limits=settings.limits,
        allowance=ledger,
    )
    model = LiveCaseModel(settings, allowance=ledger, transport=transport, on_model=on_model)
    # Owner, 2026-11-30: "let's try one run without the reader" (code's screen still runs).
    reader = (
        LiveMessageReader(settings, allowance=ledger, transport=transport, counter=model)
        if reader and baseline is None
        else None
    )
    # Course baselines (owner, 2026-11-30): same coordinator, tools and limits; no reader.
    swap = {}
    if baseline == "simple":
        swap = {"charter": SIMPLE}
    elif baseline == "manager-first":
        swap = {"wake": ManagerFirstWake}
    elif baseline is not None:
        raise ValueError(f"unknown baseline: {baseline}")
    timing = {"clock": clock} if clock else {}
    return CaseAgentCoordinator(
        store,
        messaging,
        company,
        policy,
        lambda messenger: CaseAgentLoop(
            store,
            messenger,
            company,
            policy,
            model,
            clock=clock or utc_now,
            reader=reader,
            **swap,
        ),
        actor_reference=actor_reference,
        router=router,
        **timing,
    )
