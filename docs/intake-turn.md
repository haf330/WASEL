# Order-message turn and front-door task (CR-4b)

`wasel_runtime.intake_turn.run_turn(host, session, text)` runs one merchant message
through the order-entry model, proposal tools, semantic review, at most one repair,
and a final reply. The host supplies an `Intake` session, `conversation(session)`
returning its `SingleOrderConversation`, `view(session)`, `endpoint` and `intake_only`.
The service order chat collects the merchant's address in the order proposal.
It presents a summary when the name, phone, address and amount are supplied,
unless the merchant says more details are coming. The reader, proposal tool and
semantic reviewer share this rule. A correction updates the summary, and the
merchant must approve the current summary before the service confirms the order.
After confirmation, the background worker runs the configured geography check.

`Endpoint` checks the configured provider, price and zero-retention route before
model generation. At most six intake calls run per message.
Output is capped at 2,400 tokens, request context at 48 KB.
Existing local guards and errors remain in place; exceeding a limit does not grant
permission to accept unchecked order data.

`IntakeUsage(path, ledger=None)` stores each attempt before dispatch and records the
provider's reported cost and token counts when it returns. Missing cost remains unknown;
an interrupted call stays reserved. There is no USD 2 spending limit (owner CR12).
With a `wasel_runtime.geography.usage.UsageLedger`, each attempt also reserves USD 0.06
before dispatch. Reservations are conservative cumulative bounds, not actual billed cost;
reported costs stay in the separate per-call record. Existing history is preserved.

The workspace playground uses an unlimited application ledger in live mode, separate
from geography and pickup ledgers. Its `--usage-ledger PATH` selects the file (default
`WASEL/data/intake-usage.sqlite3` from the workspace root); `--init-usage-ledger` explicitly
creates it once and refuses an existing file. Later starts omit the initialization flag.
An absent ledger or a ledger with a different limit stops startup before generation.
The per-call history remains at `scratch/intake-playground/usage.sqlite3`.
These files are local runtime data and must stay out of version control.

## Application order task and timer (step 3)

`wasel_runtime.order_task.OrderTask(host_for, topic_memory)` implements the front door's
order handler. `host_for(topic)` must select the trusted current merchant/account for that
person. Its host supplies `new_session()`, a `sessions` dictionary,
`conversation(session)` returning the real `SingleOrderConversation`, and
`turn(session, text)` calling the application `run_turn`. The conversation recipient must
match the topic's person. Restored state must match the current merchant and actor.
The host owns company checking, review storage, background confirmation or submission,
model endpoint and the final outcome view; none of those integrations is invented here.

Each unfinished turn is checkpointed in SQLite `topic_order_state` (schema 16), without
creating a draft label or changing the retention clock. Each turn reconstructs the real
conversation with the original order and conversation IDs. Temporary host sessions are
removed after use. A saved draft owns its payload instead of keeping a second checkpoint;
reopening restores active state. Closing or deleting removes checkpoint and draft payloads.
An absent checkpoint is an error, never permission to silently start another order.
A failed restore leaves the saved draft available.

Register the task under `TopicKind.ORDER` on an existing `FrontDoor`, then wrap the door
with `FrontDoorRuntime(door, timer_seconds=60)`. Call synchronous `runtime.receive(event)`
from the channel host. `runtime.start_timer()` runs due actions once at startup and every
60 seconds, without requiring an inbound message; `runtime.close()` stops and joins it.
`receive()` and `run_due()` share one process lock, so a timer cannot save half a turn.
The timer stops on a failure and retains the exception in `runtime.timer_error`; the
playground exposes its error type in the front-door state. The host must inspect and
resolve it before restarting the timer. There is no hidden retry of a failed tick.
CR7's idle save, pickup close, reminder and deletion rules are unchanged. Initial idle
saving retains the prior topic activity time; the idle-save notice, reminder and deletion
all use that stored last-change time plus `keep_days`, including after reopening a draft.

Existing application databases need explicit `db-upgrade`; opening an old schema refuses.
The workspace playground offers `--upgrade-front-door` for its selected topic database.
It explicitly binds pre-step-3 single-account playground drafts to that invented account;
the generic application task refuses an unbound old payload. Active state from the older
in-memory host cannot be recovered if it was never saved.

This is a single-process runtime. Checkpoints, outbound sends and company/background
operations are not one transaction; this is not crash-proof exactly-once channel delivery.
The existing submission journal still owns company-creation safety. Real company and
channel integration remain unverified, and storage is still synthetic-only.

## Verification

After step 2, one real-model intake-only replay showed the full summary, accepted confirmation,
queued one background job and closed the topic: 2 calls, USD 0.000603715. No semantic-review,
Google, company-submission or real messaging call ran in that replay. Step 3 changes state
and runtime wiring, not model instructions. Offline tests cover the real state lifecycle,
account isolation, timer serialization/failure, schema upgrade and the moved turn through a
host restart and simulated submission.

The final task/timer composition was live-checked under CR14 (9 calls, USD 0.004708780):
reviewed summary; active-order restore in a new process; one accepted simulated submission;
second-order idle save; draft reopen in a fresh process; automatic reminder and deletion.
An accelerated test clock and 0.05-second timer exercised the same rules; product defaults
stayed unchanged. A local harness assertion was corrected after confirmation; the saved
submission was inspected without repeating confirmation or its model calls.

The run exposed inconsistent expiry-date text after reopening a draft. That correction,
and retention from prior activity on first idle save, pass offline regression cases;
no additional paid run was made. One model reply exposed internal geographic routing status,
which the accepted merchant-chat design excludes. This single run establishes narrow
wiring evidence, not broad extraction or response quality.

## Merchant reply boundary (CR15, 2026-11-16)

The observed leak came from an extra generated reply after the exact full summary was
already displayed. When a fresh summary is ready for approval, `run_turn` now supplies
only the short confirmation request in the proposal's English or Arabic response language.
It makes no extra reply-model call for that transition. This does not approve the order,
change geography, hide the full summary or bypass any blocking check.

If the merchant previously could not provide more locating detail (`no_more_detail`),
the normal address-checking profile still says that the address is incomplete and needs
review before asking for confirmation. That is about the destination's insufficient detail,
not an internal mapping failure. The collection-only profile still defers geographic work:
`run_turn` passes the host's `intake_only` to `Endpoint.generate`, and the proposal form
then leaves out the address-quality and place fields (`address_*`, `place_*`).

Other turns, including later questions and requests for useful address detail, retain the
natural model reply. Both intake profiles now explicitly forbid exposing company routing,
mapping or assignment status; ordinary source-backed place information remains allowed.
The confirmation boundary is code-enforced; the instruction for other turns remains a
model instruction, not a general output filter or a proof of language accuracy.

Six application regression checks cover the exact recorded disclosure, English/Arabic
confirmation, a later question, an insufficient-address question and the address-review
notice when no further detail is available. 2,200 application tests, 97 playground tests,
Ruff and 11 README examples pass. The owner chose to keep verification offline for now;
no new model calls were made. A focused three-message live probe is prepared in the
workspace (`live_reply_boundary_probe.py`) and requires a later explicit go-ahead.
