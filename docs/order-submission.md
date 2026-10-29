# One initial checked-and-confirmed WhatsApp submission

The separate [bounded reconciliation operation](order-reconciliation.md) now
executes one lookup for a durably saved unknown creation. It preserves this
workflow's original request/report/history; unfinished/interrupted creation
recovery remains deferred. Current SQLite schema is v5; v4 below describes the
submission increment's original migration.

This slice implements one application-owned initial creation attempt with the
synthetic company. It does not implement merchant-language interpretation,
live WhatsApp/company integration or recovery execution. The existing normal flow
is details, checks, full summary, confirmation, automatic submission. There is no
extra merchant submission command or approval. Structured fixtures and the
completed reviewer provide the input independently of unfinished free-text intake.

## Entry and evidence

Trusted application code calls `await OrderSubmitter(store, creation).submit(key)`.
Import `OrderSubmitter` from `wasel_core.submission`, `SQLiteSubmissions` from
`wasel_core.memory.submissions`, and `PreparedSimulatorCreation` from
`wasel_runtime.simulator.submission`. `key` is the existing merchant/draft
`ReviewKey`, not caller-reconstructed order details or a new submission reference.
These are trusted internal interfaces, not an authentication endpoint or LLM tool.

For a new submission the coordinator loads the saved current `OrderReview`.
Invalidated or blocking checks and absent confirmation refuse execution.
Review validation binds checks, exact business details, actor, summary and
confirmation. The storage claim atomically compares the whole review snapshot,
closing a concurrent correction/invalidation race between loading and claiming.
There is no invented check expiry; the integration remains responsible for
reporting external staleness. The creation operation enforces current synthetic
company permissions. Geographic uncertainty remains nonblocking and its operations
review context is retained on the case; no operations notification is sent.

## Durable ownership and frozen inputs

Explicit SQLite schema v4 adds `submission_executions`, with a globally unique
draft key and unique reference linked to the original journal. Existing files
must use `python -m wasel_runtime --settings examples/simulator.toml db-upgrade`;
ordinary opening does not initialize or upgrade them. Storage remains synthetic
only; T001 and real-data retention are unresolved.

One write transaction establishes ownership and preserves:

- The exact checked review and its confirmation evidence.
- A generated submission reference and immutable full creation request.
- The adapter reference and exact translated parameter JSON, excluding credentials.
- One attempt identity, `prepared` and `dispatch_started` events, a pending complete
  case and metadata audit. A compatible preexisting complete case keeps its creation
  time and receives a new revision.

`dispatch_started` records durable permission to begin possible dispatch. It is
**not proof** that bytes left the process. Only the newly successful claim returns
dispatch authority. An unknown claim commit raises `UnknownCommit` and this caller
does not execute. Reading the claim later never grants authority, even if the
first process stopped before the network call. Definite storage failures/conflicts
also prevent execution and retain their existing safe exception categories.

The synthetic adapter first prepares the exact creation JSON. After claim it
reconstructs from that saved JSON and calls the existing `CompanyOrderCreationPort`
once. `SimulatorHTTPClient` sends the same JSON bytes; integration tests compare
the recorded parameters with the actual HTTP body. The translation is synthetic
identity mapping, not a real company adapter or an external idempotency guarantee.
Preparation must have no external side effects; other adapters must implement
the prepared-parameter obligation before they can be used.

No database transaction spans a company call. Later review changes cannot change
the saved request or number/reference. A repeated call returns the original saved
execution even if the latest review changed. A new reference cannot bypass the
per-draft claim. Existing legacy journals or incompatible/already-submitted cases
are refused for inspection rather than bypassed. General low-level memory and
company ports are trusted infrastructure; this coordinator does not technically
prevent unrelated code from bypassing its workflow.

## Outcomes and persistence

The coordinator validates returned reports against the frozen request, fingerprint,
exact decimal representation, reference, geography and chronology. Unusable or
mismatched reports become a safe bound `unknown`; their claimed number or raw
response is not consumed. A terminal result, updated complete case, result attempt
and metadata audit commit atomically. A concurrent case revision is not overwritten.

| Reported status | Meaning and returned data |
| --- | --- |
| `accepted` | A usable matching creation report supplies the official company number; the case and execution retain it. |
| `rejected` | Definitive refusal without creation; existing rejection kind/input issues are preserved. No unchanged resubmission. |
| `failed` | Technical failure definitely prevented creation. No automatic retry in this slice. |
| `unknown` | Creation may have happened. Retain uncertainty and require lookup; no resend. |
| `unfinished` | Durable claim without a saved creation result. It may still be running or have been interrupted. No resend or automatic lookup. |

`SubmissionOutcome.result` exposes the saved result, or the observed matching
result if its save failed. `status`, `persistence`, `reconciliation_required` and
`warning` separate company observation from local durability. `persistence="confirmed"`
means the returned execution snapshot was durably read/saved; an unfinished claim
still has no company outcome. Properties such as `status` and
`reconciliation_required` are derived Python properties, not stored JSON fields.
The demo explicitly emits them in its JSON output.

If the result write fails or its commit acknowledgment is lost, return the observed
result with `persistence="unconfirmed"`, `reconciliation_required=True` and an
explicit warning to avoid resend. In particular, observed acceptance keeps its
official number; local failure is never evidence of company noncreation. The
durable claim remains. The outcome transaction may actually have committed, so a
later read can return its saved result; otherwise it returns `unfinished`. The
workflow does not attempt a second result write, lookup or create automatically.

Cancellation and programming exceptions propagate. Recording an interruption is
best effort; even if that write fails, the initial durable claim remains protective.
A hard process exit may leave no interruption event. Both a recorded interruption
and a bare unfinished claim survive restart without authorizing another create.
The complete case remains pending until a result is established; the execution
and attempt records distinguish an observed interruption from a possibly active
call. No lease, timeout-based takeover or invented liveness proof is added.

## Demonstration and verification

From the application directory after the README's locked environment setup:

```bash
uv run python -m wasel_runtime.order_submission --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
```

Optional creation scenarios: `rejected`, `definite_failure`, `lost_reply`,
`delayed_visibility`, `unavailable` or `unprotected`. Checks use the normal
synthetic company; the selected creation scenario runs after structured approval.
The demo starts a real loopback HTTP service with temporary isolated application
and company SQLite files, automatically submits after the synthetic approving
reply, reopens storage and repeats the internal operation without another create.
Output labels simulation and reports the official number only for acceptance.
Replayed geography and invented trusted events prove neither language reasoning
nor delivery/human viewing of the summary. No external service is called.

Run `uv run pytest tests/integration/test_order_submission.py -q` for the focused
integration suite. Its 53 cases exercise actual synthetic creation and durable
storage: six concurrent callers without company duplicate protection, pending
duplicates, current access changes, review races, local lock/rollback/commit loss,
hard process stops before/after creation, restart, actual HTTP acknowledgment loss,
saved HTTP parameters, malformed/mismatched results, accepted-result persistence
failure, case conflicts, legacy evidence, scope/corruption and explicit migration.
The full 1,010-test suite and Ruff checks pass locally on Python 3.12.
These establish local workflow behavior, not company exactly-once/idempotency.

## Remaining work

The owner originally deferred lookup execution to the next increment. The
separate bounded operation now handles saved unknown results; broader eventual
reconciliation remains required. Unknown outcomes and interrupted
unfinished submissions must be reconciled before a potentially duplicate create
or processing a subsequent instruction. A pending claim while the original call
still runs is not a lookup trigger. The bounded lookup operation
uses the exact saved request and a new operation's established
account context for durable unknown results only, persisting found/noncreation/
inconclusive evidence without creating again. Unfinished/interrupted creations
remain blocked pending a separate liveness/recovery protocol. Interrupted, denied
and inconclusive investigations are temporarily blocked, with safe recovery
explicitly required later. No automatic polling, retry or fallback policy is
inferred. Real correlation/visibility/finality guarantees require T007.

Later merchant instructions, persistent queue ownership, amendments, rejection
correction/resubmission, live authentication/channel/company integrations, batches,
operations delivery and retry/polling policy remain separate. Geography remains
paused. This increment does not modify reserved intake/reviewer modules, run an
LLM/Google call, settle T001/T007, or claim production-ready submission/recovery.

## Saved found evidence after a case conflict

The separate `apply_saved_found` reconciliation operation may explicitly apply an
already durable validated found/conflict result to a compatible current case. It
makes no company calls and preserves this submission's original unknown report,
attempts and frozen request. Failed/uncertain local writes retain the saved number
and grant no resend authority. See the [bounded application contract](order-reconciliation.md#explicit-local-application-after-a-saved-conflict).
