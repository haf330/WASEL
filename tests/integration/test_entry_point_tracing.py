"""Tracing 2d (owner, 2026-11-20): a case wake holds its steps; a deadline that fires hours
later is its own trace linked to the wake that scheduled it."""

from test_investigation_agent import Models, ask, started, step

from wasel_runtime.tracing import configure, tree_text


def test_a_reminder_hours_later_links_back_to_the_wake_that_asked(tmp_path):
    handle = configure(tmp_path / "spans.sqlite3", batch=False)
    try:
        models = Models()
        play = started(
            tmp_path,
            models,
            step("ask", ask=[ask("parcel_holder", "What happened?")]),
            step("wait"),
        )
        play.wait_due(2.1)  # the reminder falls due
        roots = handle.store.recent(20)
        traces = {r["trace_id"]: handle.store.trace(r["trace_id"]) for r in roots}
    finally:
        handle.stop()
    [wake_trace] = [t for t in traces.values() if t[0]["name"] == "case_wake"]
    wake = wake_trace[0]
    assert wake["attributes"]["wasel.reason"] and wake["attributes"]["wasel.case"]
    sends = [s for s in wake_trace if s["name"] == "send"]
    assert sends and all(s["trace_id"] == wake["trace_id"] for s in sends)
    reminders = [t[0] for t in traces.values() if t[0]["name"] == "deadline:reminder"]
    assert reminders  # one per person asked
    for reminder in reminders:
        assert reminder["links"][0]["trace_id"] == wake["trace_id"]
        assert reminder["attributes"]["wasel.handled"] is True
    assert tree_text(wake_trace).splitlines()[2].startswith("case_wake")


def test_inside_a_wake_each_answer_action_and_tool_is_a_step(tmp_path):
    """Tracing 2e: the agent's decisions, actions and tool use are visible; a rule's refusal is
    recorded as a refusal with its reason, not as a fault."""
    handle = configure(tmp_path / "spans.sqlite3", batch=False, record_content=True)
    try:
        models = Models()
        started(
            tmp_path,
            models,
            step("close", closing={"step_sequence": 1, "reason": "Nothing to do."}),
            step("ask", ask=[ask("parcel_holder", "What happened?")]),
            step("wait"),
        )
        [root] = [r for r in handle.store.recent(20) if r["name"] == "case_wake"]
        spans = handle.store.trace(root["trace_id"])
    finally:
        handle.stop()
    names = [s["name"] for s in spans]
    assert names.count("agent_call:decide") == 3
    first = next(s for s in spans if s["name"] == "agent_call:decide")
    assert first["attributes"]["wasel.answer.next"] == "close"
    assert "wasel.content.answer" in first["attributes"]
    close = next(s for s in spans if s["name"] == "act:close")
    assert close["result"] == "refused" and close["failure_code"] == "agent.action_refused"
    assert close["attributes"]["wasel.refused_reason"]
    tool = next(s for s in spans if s["name"] == "tool:close_case")
    assert tool["result"] == "refused" and tool["parent_id"] == close["span_id"]
    asking = next(s for s in spans if s["name"] == "act:ask")
    assert asking["result"] == "ok"
    assert any(s["name"] == "send" and s["parent_id"] == asking["span_id"] for s in spans)
    assert "Failed at" not in tree_text(spans)  # refusals are not failures to chase
