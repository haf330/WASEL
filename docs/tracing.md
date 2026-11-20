# Tracing

Owner, 2026-11-20: track every step (tool calls, retries, fallbacks, failures, latency) so the
source of any failure can be pinpointed. Built on OpenTelemetry. **Step 2a (this):** the module,
the local store and a command to read it. The service does not record anything yet; steps 2b–2h
add model calls, outside calls, entry points, the agent, order chat and Langfuse export.

## Recording steps (`wasel_core.tracing`)

- `step(name, layer=..., link=None, **attributes)` — one step; nested steps form a tree. A step
  with no parent starts a trace and carries the version stamp. An exception leaving a step marks
  it failed with its failure-catalog name (`docs/failures.md`), raw code, whether it is temporary
  and who acts, then re-raises unchanged.
- `fail(span, ...)`, `refused(span, reason, raw=...)` — mark a step without an exception; a
  refusal by a rule is counted but is not a failure to chase.
- `attempt(span, n, of=..., fallback_from=...)` — retries and fallbacks.
- `content(span, key, text)` — keeps model inputs or outputs only when recording content is on
  (invented data; the real-data policy is open).
- `trace_link()` / `step(..., link=...)` — save the current step with work that runs later
  (deadlines, jobs, sends) and link the later work back to it.
- `carry(function)` — keeps the trace when work moves to a thread pool. `async` code needs
  nothing extra.
- With no recorder configured every call is a no-op (about 3 µs per step).

## The local store (`wasel_runtime.tracing`)

`configure(path, record_content=..., stamp=..., batch=True)` records spans in one SQLite file
(`spans` table: trace, parent, name, layer, start, end, result, failure name and raw code,
attributes, events, links). Spans are written in batches off the request path (about 16 µs per
recorded step measured locally). A failed write or a span dropped because the queue is full is
counted in `recording_failures`, never lost silently and never raised into the work.

The first cause of a trace is the failed step with no failed step under it that ended first. A
trace whose top step still finished is shown as recovered (a retry or fallback worked).

```bash
python -m wasel_runtime.tracing recent --store PATH [--failed] [--limit N]
python -m wasel_runtime.tracing show TRACE_ID --store PATH
```

`show` prints the trace as a timed tree with "Failed at: …" or "Recovered after …" on top.
