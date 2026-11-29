"""The reworked case agent on a live model, with built-in tool calling (loop rework step 5).

Same settings, usage ledger, retries and provider order as the investigator
(`examples/coordination-decision.toml`: OpenAI, then Azure, then Claude Haiku), all through
OpenRouter, which turns each provider's tool calls into one format. Checked 2026-11-29 on
OpenRouter's public endpoint list: all three routes accept `tools`, `tool_choice` and
`reasoning`. The case agent runs at high reasoning effort (owner, 2026-11-28).

Not wired into the service: step 5 runs it on its own for a smoke play.
"""

import json
import os

import httpx

from wasel_core import tracing
from wasel_core.coordination.case_agent.wake import ModelTurn, ToolCall
from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_runtime.coordination_agent import without_length_caps
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel, next_route_may_help
from wasel_runtime.geography.settings import GeoSettings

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

    def __init__(self, settings: GeoSettings, *, allowance=None, transport=None, effort=None):
        effort = effort or CASE_AGENT_EFFORT
        self.endpoints = tuple(
            e.model_copy(update={"reasoning_effort": effort}) for e in settings.candidates
        )
        self.limits, self.allowance, self.transport = settings.limits, allowance, transport
        self.last_context: EvaluationContext | None = None

    async def step(self, messages, tools) -> ModelTurn:
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise DependencyFailure("missing_credentials")
        context = EvaluationContext(self.limits, self.allowance)
        self.last_context = context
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
