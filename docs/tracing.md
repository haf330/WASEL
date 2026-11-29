# Tracing

Owner, 2026-11-20: track every step (tool calls, retries, fallbacks, failures, latency) so the
source of any failure can be pinpointed. Built on OpenTelemetry. **Step 2a (this):** the module,
the local store and a command to read it. **Step 2b:** every model call. **Step 2c:** calls to the
company system, map services and message sends. **Step 2d:** the service records by default;
entry points start traces and later work links back. Steps 2e–2h add the agent's internals,
order-chat internals, the recording-failure count on `/health` and Langfuse export.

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

## Model calls (step 2b)

| Step | Where | Records |
| --- | --- | --- |
| `model_request:<name>` | coordination and pickup models | the whole request, across provider fallbacks |
| `model_route` | each configured provider | provider, attempt n of m, `fallback_from` |
| `model_call:<name>` | the shared OpenRouter connection | model, provider, reasoning effort, cost upper bound, tries, input and output (content switch) |
| `model_try` | each try, including retries | attempt, tokens in/out/cached, cost, finish reason; a `retry_wait` event on the call |
| `model_call:order_chat:<phase>` | the order-chat model (reply, proposal, review) | tries across routes, skipped routes, rate-limit waits |

Failures are named precisely: a provider timeout (`model_provider.timeout`), rate limits and
5xx (`model_provider.unavailable`), 401/403 (`model_provider.access_denied`, for us to fix), a
cut-off answer (`model.output_invalid`), a refusal (`model.refused`), an unexpected model or
provider, and a request too large. A retry or fallback that saves the work shows the trace as
"Recovered after …".

## Outside calls (step 2c)

| Step | Where | Records |
| --- | --- | --- |
| `company_read` > `company_try` | the company contract client | path, order, each try's HTTP status, `retry_wait` events, the read status and reason on failure; the token is never recorded |
| `http:<host>` | map services (Google) through the shared HTTP helper | method, path (never query parameters, which can carry keys), status; failures named `geography.*` |
| `send` | every coordination case message | channel, case, final state (sent, failed, unknown), detail, text (content switch), `already_claimed` for a duplicate |
| `frinzo_send` | the Frinzo connection | result status, `unclear_answer_checked` when an answer was lost and looked up |
| event `message_held` | the outbox | a coordination message held while the person is busy or with staff |

A message whose delivery is unknown is named `channel.delivery_unknown` (staff should look); a
refused one `channel.send_failed`. Model calls' HTTP status is recorded on their try (2b).

## In the service (step 2d)

`[service] tracing = true` (default) records every span in `usage/spans.sqlite3`;
`tracing_content = true` (default, invented data) keeps model inputs and outputs and message
texts. Each trace's first step carries the version stamp: app version, `WASEL_COMMIT` when the
host sets it, and a settings fingerprint.

| Trace starts at | Step |
| --- | --- |
| A message, tap or menu choice | `incoming` (person, channel, kind, route) |
| A held burst released into a turn | `burst_turn` |
| Staff writing, pausing or handing back | `staff_wrote`, `staff_pause`, `staff_hand_back` |
| A coordination case wake (trigger, reply, deadline) | `case_wake` (case, order, reason); a child when inside another step |
| A due coordination deadline | `deadline:<kind>` (case, order, attempt, handled), linked to the step that scheduled it |
| A confirmed-order job pass | `order_job` (phase before and after), linked to the turn that queued it |
| An operations action | `operations:<action>` (who, target, result) |

Reply wakes and due deadlines run in the coordination worker pool with the trace carried over.
Deadlines save the scheduling step's link in their record (absent when unset); confirmed-order
jobs in a new `trace_link` column (schema 28). Not yet linked: delivery results that arrive
later for a sent message, and the draft timer's idle ticks (they start no trace).

## Order chat, pickup and job internals (step 2f)

`order_turn` (topic, messages, replies, finished, confirmed, refusals, failure text) and
`pickup_turn` (status) hold their model calls; each confirmed-order job pass holds `job_check`
(geography status, blocked), `job_submit` (submission, persistence), `job_result_message` and
`job_lookup`. A stopped job is named by its stop reason (`order_job.*`). The pickup turn is
checked through the running service.

## Recording health and cost (step 2g)

`/health` has `tracing: {on, recording_failures}` and the operations page shows "Tracing: on
(steps not recorded: N)". A failed recording write or a span dropped from a full queue is counted
there; it never makes the service unhealthy by itself, since the work goes on. Steps that start
in the same clock tick are ordered by the order they were saved, so a coarse clock (Windows)
cannot reorder a trace.

Cost, measured 2026-11-21 with the offline acceptance run (S1–S4) on and off: median turn
handling 1.040 s with tracing and 1.041 s without (within noise); about 3–4 recorded steps per turn
at roughly 16 µs each.

## Inside the coordination agent (step 2e)

Within a `case_wake`: `agent_call:<name>` for every agent model call (decide, the readers and
the writers) with the gist of its answer (`wasel.answer.next`, `check`, `kind`, `answer`,
`status`, `done`, `report_reason`) and the full answer when content is on; an `answer_corrected`
event when an answer did not match its schema and was asked again; `act:<next>` for each action
the agent chose (stage, check), marked `refused` with the rule's reason when a rule blocks it;
`tool:<name>` for each tool use, also `refused` rather than failed when a rule refuses it; a
`decision_refused` event when the decision cited messages or questions that do not exist.
Refusals are counted but are not failures to chase.

## Langfuse (step 2h)

With `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set (in `.env`, which `serve` reads for these
names, or the container environment), the service also sends spans to Langfuse's EU cloud
(`LANGFUSE_HOST`, default `https://cloud.langfuse.com`) over OpenTelemetry HTTP at
`/api/public/otel/v1/traces`, with the keys as Basic auth. Without both keys nothing is sent;
Since 2026-11-29 (owner: only chosen runs, to stay on the free plan) sending is off unless
`[service] tracing_langfuse = true` (set in `deploy/service.toml` and `deploy/playground.toml`) or
`evaluation run --langfuse`; message ratings are sent as scores only when the setting is on. Spans still go to the local store
first; the Langfuse export has its own batch, so a slow or refusing Langfuse never delays the
service or the store. Batches Langfuse does not accept are counted (`/health` →
`tracing.langfuse_failures`; operations page "Langfuse: sending (batches not accepted: N)").
Model inputs and outputs also carry `langfuse.observation.input` / `output` so Langfuse shows
them. Tested against a local stand-in only; not yet against Langfuse itself (needs the keys).

**What Langfuse gets (2026-11-29, owner: "Yes, trim it").** Langfuse's free plan counts every
span, and each model call was four nested spans. `LangfuseTrim` (`wasel_runtime.tracing.trim`)
sends one: the `model_call:*` span, with the token use, cost and provider of its successful
`model_try` copied onto it. Successful `model_request:*`, `model_route` and `model_try` spans are
not sent; failed ones are, so retries stay visible. A trace's first span is always sent, and a
child of a span not sent hangs under the nearest ancestor that is. The local store keeps every
span. On November's recorded runs this sends 46% fewer spans. Checked offline only.

**Slow answers (2026-11-29, owner: "now fix the timeout issue too").** A few batches in every
paid run timed out and never reached Langfuse: the OpenTelemetry library does not retry a
timeout. Now Langfuse batches hold at most 128 spans (`EXPORT_BATCH`; the store keeps 512),
each send may take 30 s, and a failed batch is sent again after 2 s and then 6 s
(`EXPORT_PAUSES`) before it counts as not accepted. Retries run on the sender's own thread, so
the service never waits for them; a batch that Langfuse refuses outright (bad keys) is also tried
three times. Checked offline against a slow stand-in.
