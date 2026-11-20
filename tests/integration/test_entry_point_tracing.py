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
