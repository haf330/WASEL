"""Tracing step 2a (owner, 2026-11-20): steps as a timed tree, failures named, first cause found."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from wasel_core import tracing
from wasel_core.geography.execution import DependencyFailure
from wasel_runtime.tracing import configure, first_cause, tree_text
from wasel_runtime.tracing.__main__ import main


@pytest.fixture
def recorded(tmp_path):
    handle = configure(tmp_path / "spans.sqlite3", batch=False, stamp={"app": "abc1234"})
    yield handle
    handle.stop()


def only_trace(handle):
    [root] = handle.store.recent()
    return handle.store.trace(root["trace_id"])


def test_without_a_recorder_steps_cost_nothing_and_change_nothing():
    tracing.use_provider(None)
    with tracing.step("anything", layer="agent") as span:
        tracing.attempt(span, 2)
        assert tracing.trace_link() is None
    with pytest.raises(ValueError), tracing.step("boom", layer="agent"):
        raise ValueError("raised unchanged")


def test_a_retried_model_call_reads_as_a_tree_and_says_it_recovered(recorded):
    with tracing.step("wake", layer="agent", case="case-1"):
        for number in (1, 2):
            try:
                with tracing.step("model_call:decide", layer="model_provider") as span:
                    tracing.attempt(
                        span, number, of=2, fallback_from="azure" if number == 2 else None
                    )
                    if number == 1:
                        raise DependencyFailure("model_timeout", temporary=True)
                break
            except DependencyFailure:
                continue
    spans = only_trace(recorded)
    assert [s["name"] for s in spans] == ["wake", "model_call:decide", "model_call:decide"]
    first, second = spans[1], spans[2]
    assert first["parent_id"] == spans[0]["span_id"] == second["parent_id"]
    assert first["result"] == "failed" and first["failure_code"] == "model_provider.timeout"
    assert first["failure_raw"] == "model_timeout"
    assert first["attributes"]["wasel.failure.who"] == "retry"
    assert second["result"] == "ok" and second["attributes"]["wasel.fallback_from"] == "azure"
    text = tree_text(spans)
    assert "Recovered after 1 failed step(s); first: model_call:decide" in text
    assert "model_provider.timeout" in text and "Failed at" not in text


def test_a_failure_that_stops_the_work_is_pinpointed_at_its_first_cause(recorded):
    from wasel_core.domain.logistics import LogisticsReadStatus
    from wasel_runtime.company_api.client import ReadFailed

    with pytest.raises(ReadFailed):
        with tracing.step("timeline_check", layer="agent"):
            with tracing.step("decide", layer="agent"):
                with tracing.step("company_read", layer="company_api", tool="order_steps"):
                    raise ReadFailed(LogisticsReadStatus.TEMPORARILY_UNAVAILABLE, "timed out")
    spans = only_trace(recorded)
    assert all(s["result"] == "failed" for s in spans)  # the error passed through all three
    cause = first_cause(spans)
    assert cause["name"] == "company_read" and cause["failure_code"] == "company_api.read_failed"
    text = tree_text(spans)
    assert text.splitlines()[1].startswith("Failed at: company_read — company_api.read_failed")
    assert "tool=order_steps" in text


def test_the_version_stamp_is_on_each_trace_s_first_step_only(recorded):
    with tracing.step("turn", layer="conversation"), tracing.step("route", layer="agent"):
        pass
    root, child = only_trace(recorded)
    assert root["attributes"]["wasel.version.app"] == "abc1234"
    assert "wasel.version.app" not in child["attributes"]


def test_content_is_kept_only_when_the_switch_is_on(tmp_path):
    for switch in (False, True):
        handle = configure(tmp_path / f"spans-{switch}.sqlite3", batch=False, record_content=switch)
        with tracing.step("model_call", layer="model_provider") as span:
            tracing.content(span, "output", "The driver says the van broke down.")
        [span] = only_trace(handle)
        assert ("wasel.content.output" in span["attributes"]) is switch
        handle.stop()


def test_a_case_agent_sized_input_is_kept_whole(tmp_path):
    """Owner, 2026-12-02: the old 20,000-character cut kept the instructions but dropped most of
    the case file the agent saw."""
    handle = configure(tmp_path / "spans.sqlite3", batch=False, record_content=True)
    text = "instructions " * 1_500 + "case file " * 6_000 + "END"
    with tracing.step("model_call", layer="model_provider") as span:
        tracing.content(span, "input", text)
    [span] = only_trace(handle)
    assert span["attributes"]["wasel.content.input"] == text
    handle.stop()


def test_work_in_a_thread_pool_stays_in_the_trace(recorded):
    def model_call():
        with tracing.step("model_call", layer="model_provider"):
            pass

    with tracing.step("wake", layer="agent"), ThreadPoolExecutor(1) as pool:
        pool.submit(tracing.carry(model_call)).result()
    wake, call = only_trace(recorded)
    assert call["parent_id"] == wake["span_id"] and call["trace_id"] == wake["trace_id"]


def test_async_steps_nest_under_their_parent(recorded):
    async def read(name):
        with tracing.step(name, layer="company_api"):
            await asyncio.sleep(0)

    async def wake():
        with tracing.step("wake", layer="agent"):
            await asyncio.gather(read("history"), read("details"))

    asyncio.run(wake())
    spans = only_trace(recorded)
    assert {s["parent_id"] for s in spans[1:]} == {spans[0]["span_id"]}


def test_later_work_links_back_to_the_step_that_scheduled_it(recorded):
    with tracing.step("wake", layer="agent"):
        with tracing.step("schedule_reminder", layer="agent"):
            saved = tracing.trace_link()
    with tracing.step("reminder", layer="agent", link=saved):
        pass
    reminder = recorded.store.recent(1)[0]
    trace_id, span_id = saved.split(":")
    assert reminder["links"] == [{"trace_id": trace_id, "span_id": span_id}]
    assert reminder["trace_id"] != trace_id  # its own trace, linked to the first


def test_a_rule_refusal_is_named_and_counted_but_not_an_error_of_the_service(recorded):
    with tracing.step("decide", layer="agent") as span:
        tracing.refused(span, "One question per person.", raw="ToolRefused")
    [span] = only_trace(recorded)
    assert span["result"] == "refused" and span["failure_code"] == "agent.action_refused"
    assert first_cause([span]) is None  # refusals are not failures to chase


def test_a_failed_write_is_counted_and_never_reaches_the_work(recorded, monkeypatch):
    def broken(spans):
        raise OSError("disk full")

    monkeypatch.setattr(recorded.store, "write", broken)
    with tracing.step("turn", layer="conversation"):
        pass
    assert recorded.recording_failures == 1


def test_the_command_lists_and_shows_traces(recorded, capsys):
    with pytest.raises(DependencyFailure):
        with tracing.step("turn", layer="conversation"):
            raise DependencyFailure("temporarily_unavailable", temporary=True)
    trace_id = recorded.store.recent()[0]["trace_id"]
    assert main(["recent", "--store", str(recorded.store.path), "--failed"]) == 0
    assert trace_id in capsys.readouterr().out
    assert main(["show", trace_id, "--store", str(recorded.store.path)]) == 0
    assert "Failed at: turn — model_provider.unavailable" in capsys.readouterr().out


def test_batched_spans_are_all_written_and_a_full_queue_is_counted(tmp_path):
    from wasel_runtime.tracing import CountingBatch

    handle = configure(tmp_path / "spans.sqlite3", batch=True)
    for _ in range(1200):
        with tracing.step("x", layer="agent"):
            pass
    handle.flush()
    with handle.store._connect() as db:
        assert db.execute("SELECT count(*) FROM spans WHERE name = 'x'").fetchone()[0] == 1200
    assert handle.recording_failures == 0
    handle.stop()

    class Slow:
        failures = 0

        def export(self, spans):
            return None

    small = CountingBatch(Slow(), max_queue=3, batch=1000, every=60)
    for _ in range(5):
        small.on_end(object())
    assert small.dropped == 2
    small.shutdown()
