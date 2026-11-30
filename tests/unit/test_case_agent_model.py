"""Loop rework step 5: the case agent's live model with built-in tool calling, on mocked HTTP.

Checks the request (tools, no single-answer format, high effort, provider order) and the
reading of replies (tool calls, text only, unreadable arguments, fallback). No paid call.
"""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from wasel_core.coordination.case_agent.tools import tool_specs
from wasel_core.geography.execution import DependencyFailure, UsageAllowance
from wasel_runtime.case_agent_model import LiveCaseModel, inline_refs, provider_messages
from wasel_runtime.geography.settings import load_geo_settings

SETTINGS = Path(__file__).resolve().parents[2] / "examples/coordination-decision.toml"


def reply(message, provider="OpenAI", model="openai/gpt-6-luna"):
    return {
        "model": model,
        "provider": provider,
        "choices": [{"message": message, "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 1200, "completion_tokens": 80, "cost": "0.0002"},
    }


CALL = {
    "role": "assistant",
    "content": None,
    "tool_calls": [
        {
            "id": "call_1",
            "type": "function",
            "function": {
                "name": "send_message",
                "arguments": json.dumps(
                    {"to": "d", "text": "What happened?", "purpose": "ask", "expects": "fact"}
                ),
            },
        }
    ],
}


def step(handler, monkeypatch, messages=None, *, on_model=None):
    monkeypatch.setenv("OPENROUTER_API_KEY", "SECRET-ROUTER-KEY")
    model = LiveCaseModel(
        load_geo_settings(SETTINGS),
        allowance=UsageAllowance(),
        transport=httpx.MockTransport(handler),
        on_model=on_model,
    )
    messages = messages or [
        {"role": "system", "content": "charter"},
        {"role": "user", "content": "{}"},
    ]
    return asyncio.run(model.step(messages, tool_specs())), model


def test_the_request_carries_the_tools_at_high_effort(monkeypatch):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=reply(CALL))

    turn, _ = step(handler, monkeypatch)
    body = seen[0]
    assert "response_format" not in body and body["tool_choice"] == "auto"
    assert "parallel_tool_calls" not in body
    assert body["reasoning"] == {"effort": "high"}
    assert body["provider"]["only"] == ["openai"] and body["provider"]["require_parameters"]
    names = [t["function"]["name"] for t in body["tools"]]
    assert names == [s["name"] for s in tool_specs()]
    assert "$ref" not in json.dumps(body["tools"]) and "maxLength" not in json.dumps(body["tools"])
    assert turn.calls[0].name == "send_message" and turn.calls[0].arguments["to"] == "d"


def test_text_only_and_unreadable_arguments(monkeypatch):
    def text_only(request):
        return httpx.Response(200, json=reply({"role": "assistant", "content": "Thinking."}))

    turn, _ = step(text_only, monkeypatch)
    assert turn.text == "Thinking." and turn.calls == ()
    broken = json.loads(json.dumps(CALL))
    broken["tool_calls"][0]["function"]["arguments"] = "{not json"

    def bad_args(request):
        return httpx.Response(200, json=reply(broken))

    turn, _ = step(bad_args, monkeypatch)
    assert turn.calls[0].arguments == {"unreadable_arguments": "{not json"}


def test_an_empty_answer_is_a_model_failure(monkeypatch):
    def empty(request):
        return httpx.Response(200, json=reply({"role": "assistant", "content": ""}))

    with pytest.raises(DependencyFailure):
        step(empty, monkeypatch)


def test_a_failing_provider_falls_back_in_the_owners_order(monkeypatch):
    providers = []
    used = []

    def handler(request):
        provider = json.loads(request.content)["provider"]["only"][0]
        providers.append(provider)
        if provider == "anthropic":
            return httpx.Response(200, json=reply(CALL, "Anthropic", "anthropic/claude-haiku-5.5"))
        return httpx.Response(403, json={"error": {"code": 403, "message": "denied"}})

    turn, model = step(handler, monkeypatch, on_model=used.append)
    assert providers == ["openai", "azure", "anthropic"] and turn.calls
    assert used == ["anthropic/claude-haiku-5.5"]
    assert "SECRET" not in json.dumps(model.last_context.events)


def test_the_wakes_messages_become_chat_messages():
    chat = provider_messages(
        [
            {"role": "system", "content": "c"},
            {
                "role": "assistant",
                "content": None,
                "calls": [{"id": "1", "name": "read_order", "arguments": {}}],
            },
            {"role": "tool", "id": "1", "content": '{"steps": []}'},
        ]
    )
    assert chat[1]["tool_calls"][0]["function"] == {"name": "read_order", "arguments": "{}"}
    assert chat[2] == {"role": "tool", "tool_call_id": "1", "content": '{"steps": []}'}


def test_references_are_written_out():
    schema = inline_refs(
        next(s for s in tool_specs() if s["name"] == "watch_promise")["parameters"]
    )
    assert schema["properties"]["by"]["properties"]["kind"]["enum"]


def test_the_live_reader_asks_luna_at_low_effort_and_counts_its_cost(monkeypatch):
    from wasel_runtime.case_agent_model import LiveMessageReader

    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        verdict = {"problems": [{"kind": "safety", "quote": "03 222333", "why": "Private."}]}
        return httpx.Response(
            200, json=reply({"role": "assistant", "content": json.dumps(verdict)})
        )

    monkeypatch.setenv("OPENROUTER_API_KEY", "SECRET-ROUTER-KEY")
    settings = load_geo_settings(SETTINGS)
    counter = LiveCaseModel(settings, allowance=UsageAllowance())
    reader = LiveMessageReader(
        settings,
        allowance=UsageAllowance(),
        transport=httpx.MockTransport(handler),
        counter=counter,
    )
    verdict = asyncio.run(reader.read({"draft": "Call 03 222333."}))
    assert verdict.problems[0].kind == "safety"
    body = seen[0]
    assert (
        body["reasoning"] == {"effort": "low"} and body["response_format"]["type"] == "json_schema"
    )
    assert body["messages"][0]["content"].startswith("You check one message from WASEL")
    assert counter.cost > 0


def test_the_runner_can_play_the_case_agent_without_the_reader(tmp_path):
    from wasel_runtime.evaluation.__main__ import parser
    from wasel_runtime.evaluation.play import job

    args = parser().parse_args(["run", "--stories", "x", "--live", "--case-agent", "--no-reader"])
    assert job({"story": "x"}, 1, tmp_path, args)["reader"] is False
    args = parser().parse_args(["run", "--stories", "x", "--live", "--case-agent"])
    assert job({"story": "x"}, 1, tmp_path, args)["reader"] is True
