# One checked WhatsApp order: review and confirmation

`wasel_core.checking.OrderReviewer` reviews one complete order using established
trusted context and the existing `OrderChecker`, messaging and `OrderConfirmation`
interfaces. It returns confirmation evidence for the later automatic-submission
workflow. It never calls company creation and adds no merchant submission action.
Website/warehouse confirmation remains company-owned and is refused here.

## Runnable synthetic demonstration

From the application repository after the README setup:

```bash
uv run python -m wasel_runtime.order_review --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
```

Add `--correct-price 18.4500` to demonstrate rechecking, a full updated summary and
new approval. Add `--scenario partial_validation` to demonstrate a blocking company
check, with no summary or confirmation. `resolved.json` and `failed.json` are other
supplied geographic reports in the same example directory; uncertain/failed
geography does not block review.

The demonstration invokes `OrderChecker` and actual loopback company HTTP in
temporary isolated synthetic state. It records plain text through
`RecordingMessagingAdapter`, which contacts nobody, and supplies explicitly
invented correlated approval events. It persists invalidation, reopens the SQLite
database, demonstrates the gate and rechecks before reusing unchanged business
approval. Geographic reports are replayed; no geographic inference, free-text/LLM
interpretation, message delivery or human viewing is established.

## Inputs and operations

Use `SQLiteOrderReviews(database)` behind `OrderReviewStore` and construct
`OrderReviewer(store, messaging)`. All public reads/mutations use a `ReviewKey`
(merchant plus draft UUID). `OrderReview` is an immutable latest snapshot with an
integer revision. Caller-established recipient mapping and conversation identity
are trusted inputs, not authentication performed by this code.

| Operation | Behavior |
| --- | --- |
| `start(request, checks, recipient, conversation_id)` | Insert once with a complete `OrderCheckRequest` and exact matching `OrderCheckResult`. It cannot overwrite an existing review or clear its invalidation. |
| `await send_summary(key)` | Require current nonblocking checks. Persist the exact `TextMessage` association before the one messaging call. Return the send report alongside the review. |
| `apply_reply(key, reply)` | Consume one trusted `SummaryReply`. A correlated approval records matching `OrderConfirmation`; a correction request clears approval/summary/checks. |
| `invalidate_checks(key, reason)` | Atomically persist absence of current checks and a safe explanation. Retain unchanged business approval as historical evidence, with its use gated. |
| `await recheck(key, checker, request=...)` | Persist invalidation before invoking `OrderChecker`; install results only if that review revision is still current. An optional complete corrected request keeps the same merchant/draft/actor/entry mode. Business changes clear summary and approval. |
| `confirmation_evidence(key)` | Reload persisted state and require current nonblocking checks plus matching approval. Return the existing `OrderConfirmation` record. |

The summary includes customer/phones, original and supplied clarified address,
map link, exact price and resolved currency, parcel count and all supplied
parcel/preferences fields, including an explicit false fragile flag. Price
excludes delivery charge; no final receipt total is guessed. A zero price without
currency requires no currency question. Internal routing, account metadata and
WASEL identifiers are excluded. SV17 (2026-11-17): `send_summary(key, language=...)`
writes the fixed labels, heading and closing line in the merchant's language (English or
Arabic, from the turn's reply language; anything else uses English). Values are exactly as
recorded in both. Stored reviews and history accept the exact summary in either language.

## What qualifies as presentation and confirmation evidence?

For this increment, a trusted integration must classify an event as unambiguous
approval and correlate it to the exact stored summary. `SummaryReply` contains:

- The outgoing summary message reference and full `TextMessage` fingerprint,
  binding its exact text and recipient/conversation.
- The acting account ID, recipient and conversation ID, all matching the review.
- The actual timezone-aware event time and a source evidence reference to that
  confirmation event.
- `decision="confirm"` or `decision="correction_requested"`. A reply requesting
  any correction must use the latter, even if it also contains approval words.

The explicitly correlated approval establishes presentation and approval together.
There is no mandatory separate read/display receipt or presentation assertion.
Messaging acceptance, delivery and read events alone never create approval. A
bare uncorrelated "yes" cannot be accepted by this workflow. This does not require
a particular keyword or platform reply feature: the integration must establish
unambiguous association and intent using a mechanism it actually supports. The single-order intake coordinator can now translate a source-evidenced model
interpretation into this record with a code-owned current-summary binding. Live
channel sender authentication and company integration remain unimplemented. Supplied assertions cannot prove that the intended
human actually viewed the message.

A matching correlated approval can settle a missing/unknown send acknowledgment;
it must still identify the exact persisted summary. A definitive failed send
cannot be approved. Calling `send_summary` explicitly after a reported failure
prepares one new message; there is no automatic retry. Accepted, delivered,
unknown or interrupted sends are never silently resent. Repeated identical
approval events are idempotent; a different approval cannot replace recorded
evidence. An old summary reply cannot approve a newly presented correction.

## Freshness, persistence and failures

Exact-input binding rejects changed requests, including metadata, company
definitions, country and account context. It cannot discover an external rule or
evidence change. The trusted caller must explicitly invalidate checks when it
learns they are stale. No expiry period or caller-supplied freshness timestamp is
invented. Rechecking invokes the existing checker and its ports; those trusted
dependencies remain responsible for actually evaluating current facts, rather
than relabelling a cached old report. This workflow does not prove external truth.

Invalidity survives process restart in the same SQLite database. Only the initial
insert accepts a supplied report; after invalidation the workflow requires a new
checker execution. In-flight older executions cannot overwrite a newer
invalidation/correction because replacement compares revisions atomically.
Interruption/failure during rechecking leaves checks invalid. Geography-only or
metadata refresh preserves unchanged business approval, while blocking new
confirmation/evidence use until checking succeeds. Corrected business details
require a newly checked full summary and approval, including after reverting to
earlier values. Retained approval is not permission to bypass the current gate.

`ReviewRefused.code` distinguishes `checks_invalidated`, `blocking_checks`,
`confirmation_required`, `reply_not_correlated`, `already_confirmed`,
`summary_send_failed`, `summary_already_prepared` and `review_identity_changed`.
Malformed caller records raise validation errors. Malformed/mismatched messaging
reports become bound `unknown` send results without copying their findings.
Cancellation and programming exceptions propagate. There are no hidden retries
or background tasks.

Storage preserves the existing distinct `MemoryNotFound`, `MemoryConflict`,
`MemoryUnavailable`, `InvalidMemory` and `UnknownCommit` errors. Uncertain commits
are not reported as definite failures or automatically repeated. Reload state to
inspect the persisted outcome; a storage failure never returns usable approval
as a successful mutation. Audit metadata commits atomically with review state.
These interfaces assume trusted workflow code; possession of database write
access is not an authentication boundary.

Application schema **v3** adds one review table. Existing v1/v2 databases require
the existing explicit `db-upgrade` command before opening; migrations preserve
cases, conversations and journals. No automatic upgrade occurs. Storage remains
**synthetic-only**: this does not settle real-data retention or T001. Complete
review state is separate from complete-case storage and submission journals.
Only latest review state is stored; full field-change history, uncertain-send
recovery, automatic resumption/submission and live integrations remain outside
this increment.

Verification covers actual synthetic checker/company HTTP, messaging and SQLite,
including restart, migration, correction, binding, concurrency, rollback and lost
commit acknowledgment. It establishes neither natural-language understanding nor
production authority. No message collection, incomplete-input storage, company
creation/recovery, batches, new framework or resolver/provider change is added.

## Connected transient intake

`SingleOrderConversation` now connects partial intake, automatic checking and this
review workflow. The local invented-data host uses natural approval interpretation
through one proposal operation. See [single-order intake](single-order-intake.md).
The standalone demonstration above still uses invented structured events. Its
historical verification does not establish conversational accuracy.
