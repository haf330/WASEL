# One bounded investigation of a saved unknown creation

`OrderReconciler` implements one application-owned lookup through the existing
account-context and company-lookup ports. It uses the synthetic company and durable
SQLite. It adds no merchant command or confirmation step and never calls creation.
The original confirmed request, translated parameters, creation report and attempt
history remain unchanged.

## Entry and eligibility

Trusted application code calls:

```python
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.reconciliation import OrderReconciler

actor = AccountContextRequest(
    actor_reference="fixture-merchant-sender",
    source_channel="whatsapp",
    merchant_id=key.merchant_id,
)
outcome = await OrderReconciler(SQLiteReconciliations(database), accounts, lookup).reconcile(
    key, actor
)
```

Here `key` is the saved merchant/draft `ReviewKey`, `database` is an initialized
synthetic `SQLiteDatabase`, and `accounts`/`lookup` implement the existing ports.
These are trusted internal interfaces, not an authentication endpoint or model
tool. The caller establishes merchant scope and supplies the lookup actor's trusted
channel reference. Reading an existing investigation requires trusted scope too.

The first invocation requires a **durably saved unknown creation result** and
consistent original journal/attempt evidence. The store verifies eligibility and
claims the submission atomically. Active pending submissions, unfinished claims,
`interrupted_at` markers and already accepted/rejected/failed creation results are
refused before dependency calls. Even an observed acceptance whose save failed
may remain ineligible when its durable execution is unfinished.

A saved unknown proves the adapter returned, not that company processing stopped.
Cancellation, local timeout, age or process loss cannot establish remote finality.
No lease, expiry, takeover or caller-provided liveness assertion is introduced.
Recovery of unfinished creation remains required through a separate protocol.

## Ownership and operation context

Explicit schema **v5** adds `reconciliations`, uniquely keyed by draft and original
submission reference. Older files need explicit `db-upgrade`; opening never
upgrades silently. Synthetic-only storage and T001 restrictions remain in force.

Only a newly confirmed durable claim can progress. Concurrent/later invocations
read the existing snapshot, including its original actor context; they do not
start another investigation. An uncertain claim commit raises `UnknownCommit`
without calling either dependency. If that claim actually rolled back, no lookup
was authorized, and a later explicit invocation can make the first durable claim.

The owner calls `AccountContextPort` once with the exact selected merchant. Its
ready context is saved with the frozen `CompanyOrderLookupRequest` before lookup.
The original creation account context is never refreshed. Another authorized
lookup actor, including staff, may investigate; company actions enforce current
access. Invalid, stale, future or foreign-merchant context prevents lookup.
Account failures are retained separately from company lookup outcomes.

An uncertain account/request save returns an explicit persistence warning and
does not dispatch lookup. Once preparation is confirmed, the owner calls
`CompanyOrderLookupPort` once. No transaction spans a dependency call. The
synthetic HTTP adapter has no lookup retries; the demo also disables its separate
account-read retry allowance.

Interruptions/programming exceptions propagate, with best-effort interruption
recording. A hard crash may leave only the claim or prepared request. Neither
that record nor restart grants replay authority. Denied, unavailable, invalid and
inconclusive investigations are also retained without another attempt.

**This is a temporary safety boundary.** A separate safe-recovery
protocol must later define repeat investigations and interrupted work. Only local
application of an already saved found/conflict result is implemented below.
The single-claim rule in this schema does not settle the future
recovery protocol. No automatic polling or restart worker exists.

## Evidence, current case and failures

The coordinator revalidates reports, reference and full lookup fingerprint,
including exact decimal representation and the new account context. Evaluation
must follow original confirmation, creation result, reconciliation claim, context
establishment and saved lookup preparation, and cannot follow local receipt.
Unusable reports become safely bound `invalid_company_data`; their claimed number
is not consumed. These checks establish consistency, not external truth.

| Evidence | Durable result and current case |
| --- | --- |
| `found` | Retain the official number and update the compatible current case to accepted. The separate lookup record and metadata audit identify the source and applied case revision. Original creation remains unknown in its execution and attempts. |
| `not_created` | Retain authoritative finality evidence and its reason separately. Current creation status remains unknown; no rejection, technical failure or retry authority is fabricated. |
| `inconclusive` | Preserve uncertainty. Empty, hidden, delayed, multiple or uncorrelated results cannot prove noncreation. |
| `access_denied` | Retain denial without order details; preserve uncertainty. |
| `temporarily_unavailable` | Retain lookup failure; preserve uncertainty. |
| `invalid_company_data` | Retain unusable evidence without consuming its claimed number; preserve uncertainty. |

Authoritative noncreation requires company evidence that rules out delayed
visibility and later completion of the original request. The synthetic service's
final-outcome ledger is explicitly simulated evidence. Real company correlation,
visibility, completeness and finality remain unverified under T007.

Evidence, metadata audit and successful case application commit atomically. The
lookup record stores the original submission snapshot, operation context/request,
result, claimed case revision, case application status and resulting revision.
Its original reference links current acceptance to lookup provenance, rather than
inventing an accepted creation response. Current geography and order details are
preserved. `SubmissionExecution.case_revision` describes the old creation claim;
reconciliation reads the actual current revision independently.

If the case revision changes during lookup, save the found evidence/number with
`case_application="revision_conflict"` and a warning, without overwriting the case.
There is no automatic reapplication. The explicit local operation below may apply
eligible saved found evidence. If result persistence fails or commitment is
uncertain, return the valid observed result/number with `persistence="unconfirmed"`
and an explicit warning. The transaction may have committed; a later read reports
what was saved and never repeats lookup. Local write failure never establishes
noncreation or permits another create.

`ReconciliationOutcome.result`, `status`, `company_order_number`,
`case_application` and `uncertainty_remaining` expose those distinctions. An
authoritative saved noncreation settles the lookup question while the preserved
creation report stays unknown. A case conflict or unconfirmed persistence keeps
the operation unresolved. Derived properties are not stored JSON fields; the demo
emits them explicitly. `OrderSubmitter` continues to return its original creation
report; consume reconciliation evidence/current case for the established outcome.

## Explicit local application after a saved conflict

Trusted application code calls `await apply_saved_found(store, key, context)`, imported
from `wasel_core.reconciliation`, using the existing `SQLiteReconciliations` store.
`key` is the merchant/draft `ReviewKey`; `context` is an established `AccountContext`
for this operation. The caller's trusted integration establishes actual authority by
existing application conventions. Creating a context record or matching identifiers
does not authenticate anyone. Staff can use their own established context for the
selected merchant. Foreign-merchant or future context is refused. There is no new
authentication endpoint or invented expiration policy. The operation has no company
dependency and makes zero account, creation and lookup calls.

Evidence comes only from storage. The store revalidates the completed lookup,
original submission, immutable journal and attempts, exact original request/reference,
merchant/case identity, lookup account context, full fingerprint and chronology.
Only saved `found` evidence with its official number and original
`case_application="revision_conflict"` can cause a transition. An observed number
whose result did not commit, incomplete/interrupted claims, noncreation,
inconclusive, denied, unavailable and invalid reports are ineligible. If an uncertain
original result write actually committed, an explicit read may establish eligibility;
the caller's in-memory observation never does. Caller replacement evidence/numbers
are not inputs.

Compatibility requires the full current order, including exact decimal representation
and metadata, original confirmation, country context and complete original unknown
submission snapshot. Equal identifiers alone are insufficient. Current geography may
have advanced under the existing case contract and is preserved; submitted geography
remains frozen. A conflicting number, changed submission/request/business state,
country or approval is incompatible. Application time cannot regress the case.
An exactly matching accepted submission/number returns `already_applied` without
changing the case or inventing a receipt. This includes found evidence originally
applied by the first lookup. Once a receipt exists, reverting the case cannot authorize
a second application transition.

The operation reads the current revision, then reinspects source and case under the
existing SQLite write transaction. A concurrent matching application is harmless;
another revision change returns `revision_conflict`, without overwrite or hidden retry.
The conditional update includes the expected revision. Case acceptance, a single
validated `SavedFoundApplication` receipt and metadata audit commit together. The
receipt remains in the existing reconciliation JSON row and contains a fingerprint
of the full saved result (including its reference/number), established actor context,
application time and before/after revisions. Schema v5 and tables are unchanged;
old rows load with no receipt. Older binaries do not understand enriched records;
use the updated runtime. No new claim, table, lock service or recovery state machine
is added.

Original `ReconciliationExecution.case_application` stays `revision_conflict` as
history; its original result and all creation evidence remain unchanged. A subsequent
reconciliation read derives effective `case_application="applied"` from the receipt.
The new operation returns `SavedFoundApplicationOutcome` with `status` (`applied`,
`already_applied`, `revision_conflict`, `incompatible` or `unconfirmed`), persistence,
saved official number, execution/receipt, current revision when known and warning.
Ineligible/missing evidence raises `ReconciliationRefused`; invalid authority raises
`ValueError`. Storage failure before evidence can be read raises its existing storage
error, with no fabricated number. Failure after loading valid evidence returns its
number and `persistence="unconfirmed"`, never an inferred rollback or success.
Cancellation/programming errors propagate.

No startup action exists. After interruption or unknown acknowledgment, an explicit
later call reads durable state: committed acceptance returns `already_applied`; an
uncommitted update can be attempted only if still eligible and compatible. No
partial-commit boundary separates case, receipt and audit. Local failure never proves
noncreation, reopens dispatch or grants creation/lookup permission. Broad recovery of
unfinished creation or unsuccessful investigations remains visibly incomplete.

Run the offline demonstration:

```bash
uv run python -m wasel_runtime.saved_found_application --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
uv run pytest tests/integration/test_saved_found_application.py -q
```

Setup uses actual in-process synthetic checking/account/creation/lookup services and
durable SQLite, replayed geography and structured synthetic approval. It establishes
one saved unknown and found/conflict before measuring the local application phase's
zero company calls. Integration tests cover concurrency, stable repeats, current-case
compatibility, exact binding, ineligible outcomes, hard stops, cancellation, write
rollback and unknown acknowledgment with/without commitment. They establish local
behavior, never real company finality or exactly-once delivery.

The saved-found application increment passes 64 new integration cases; all 1,141
tests, Ruff lint/format, eleven README examples, offline source/wheel builds and a
built-wheel zero-call demonstration pass. No live or remote-CI result is inferred.

## Runnable synthetic lookup demonstration

From the application directory after the README environment setup:

```bash
uv run python -m wasel_runtime.order_reconciliation --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
```

Use `--scenario not_created`, `inconclusive`, `denied`, `unavailable` or
`invalid_data` for other outcomes. The demo uses temporary synthetic application
and company SQLite files, real loopback HTTP, replayed geography and structured
synthetic approval. For `not_created`, explicit synthetic fault injection hides a
definitive noncreation reply while the company retains its final ledger. It reopens
storage and reads the investigation again without another lookup. No external
service, real customer data, message delivery or language reasoning is involved.

Run `uv run pytest tests/integration/test_order_reconciliation.py -q` for the
**67 integration checks**. They exercise actual synthetic services/SQLite, concurrent callers,
interruption/hard exit and restart, exact binding/chronology, final noncreation,
inconclusive/access/transport/data failures, rollback/uncertain commits, number
preservation, case conflicts and explicit migration. Tests establish local
behavior, not company guarantees or exactly-once delivery. The full 1,077-test
suite, Ruff, eleven README examples, offline packages and built-wheel
found/noncreation/inconclusive demonstrations pass locally.

Unfinished creation recovery, subsequent investigations, broader result recovery,
safe creation retries, later-instruction queues, amendments, rejection correction,
real company/channel integration and T001/T007 remain incomplete. This operation
does not change intake/reviewer/geography ownership or run model/Google calls.
