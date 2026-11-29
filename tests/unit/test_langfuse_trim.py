"""Langfuse gets one span per model call (owner, 2026-11-29: "Yes, trim it"); the local store
keeps every span."""

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from wasel_core import tracing
from wasel_runtime.tracing import configure


@pytest.fixture
def traced(tmp_path):
    sent = InMemorySpanExporter()
    handle = configure(tmp_path / "spans.sqlite3", batch=False, export=sent)
    yield handle, sent
    handle.stop()


def one_call(*, first_try_fails=False):
    with tracing.step("case_wake", layer="coordination"):
        with tracing.step("agent_call:decide", layer="agent"):
            with tracing.step("model_request:decide", layer="model_provider"):
                with tracing.step("model_route", layer="model_provider", provider="openai"):
                    with tracing.step("model_call:decide", layer="model_provider") as call:
                        call.set_attribute("gen_ai.request.model", "luna")
                        if first_try_fails:
                            with tracing.step("model_try", layer="model_provider") as failed:
                                tracing.fail(failed, "timeout")
                        with tracing.step("model_try", layer="model_provider") as done:
                            done.set_attribute("gen_ai.usage.input_tokens", 100)
                            done.set_attribute("gen_ai.usage.output_tokens", 20)
                            done.set_attribute("wasel.cost_usd", "0.0001")


def by_name(spans):
    return {span.name: span for span in spans}


def test_langfuse_gets_the_call_with_its_usage_under_the_agent_step(traced):
    handle, sent = traced
    one_call()
    spans = by_name(sent.get_finished_spans())
    assert set(spans) == {"case_wake", "agent_call:decide", "model_call:decide"}
    call = spans["model_call:decide"]
    assert call.parent.span_id == spans["agent_call:decide"].context.span_id
    assert call.attributes["gen_ai.usage.input_tokens"] == 100
    assert call.attributes["wasel.cost_usd"] == "0.0001"
    assert call.attributes["gen_ai.request.model"] == "luna"
    assert call.attributes["wasel.result"] == "ok"
    [root] = handle.store.recent()
    names = [span["name"] for span in handle.store.trace(root["trace_id"])]
    assert len(names) == 6 and "model_route" in names and "model_try" in names  # store keeps all


def test_a_failed_try_is_still_sent_under_its_call(traced):
    _, sent = traced
    one_call(first_try_fails=True)
    spans = sent.get_finished_spans()
    tries = [span for span in spans if span.name == "model_try"]
    call = by_name(spans)["model_call:decide"]
    assert len(tries) == 1 and tries[0].attributes["wasel.result"] != "ok"
    assert tries[0].parent.span_id == call.context.span_id
    assert call.attributes["gen_ai.usage.output_tokens"] == 20


def test_a_wrapper_that_starts_a_trace_is_sent(traced):
    _, sent = traced
    with tracing.step("model_request:pickup_turn", layer="model_provider"):
        with tracing.step("model_route", layer="model_provider"):
            with tracing.step("model_call:pickup_turn", layer="model_provider"):
                pass
    spans = by_name(sent.get_finished_spans())
    assert set(spans) == {"model_request:pickup_turn", "model_call:pickup_turn"}
    root = spans["model_request:pickup_turn"]
    assert root.parent is None
    assert spans["model_call:pickup_turn"].parent.span_id == root.context.span_id


def test_a_try_outside_a_call_is_sent_with_its_usage(traced):
    _, sent = traced
    with tracing.step("agent_call:decide", layer="agent"):
        with tracing.step("model_route", layer="model_provider"):
            with tracing.step("model_try", layer="model_provider") as one:
                one.set_attribute("gen_ai.usage.input_tokens", 5)
    spans = by_name(sent.get_finished_spans())
    assert set(spans) == {"agent_call:decide", "model_try"}
    assert spans["model_try"].parent.span_id == spans["agent_call:decide"].context.span_id
    assert spans["model_try"].attributes["gen_ai.usage.input_tokens"] == 5
