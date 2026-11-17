# Confirmed orders before geographic processing

The experimental intake-only profile collects required fields with exact weight
optional, and preserves the supplied address. Address presence/text validation and
source/value checks remain; geographic adequacy does not gate the summary. The
model receives collection instructions without geographic tools. Missing required
fields and invalid supplied values still require correction. Supplied optional
information is preserved. This profile omits the older semantic model audit:
deterministic guards validate proposed mutations, not general language accuracy.

A current summary must be confirmed before saving a background job. Intake closes
on that confirmation. A code-owned acknowledgment reports WASEL saving; it does
not report company acceptance. Later changes are separate amendments. Amendment
execution and automatic cancellation/replacement are not implemented here.

`ConfirmedOrders` explicitly initializes a separate synthetic jobs database. It
references the full confirmed review already stored by `SQLiteOrderReviews`, with
a confirmation fingerprint, language and durable phase. No incomplete messages or
transcript are persisted. A cross-process OS lock serializes each job and releases
on process death. Pending jobs can be resumed from the same directory. Windows
locking is implemented but this checkpoint was executed on macOS only.

The processor builds current configured mapping context, runs geography and company
checks, and attaches matching findings without changing the confirmed order,
actor, country or summary. Revision conflicts refuse the write. Area, branch and
route are required for resolved results. The most specific supported company area
wins; building-level detail is unnecessary when an area assignment suffices. The
existing configured service selection uses explicit parcel classification for
dual assignments; sole assignments cover both categories. Unknown category keeps
supported locality but no eligible service/route assignment, with nonblocking
operations review. The former 10 kg test rule is superseded, never a verified
Talabetak rule. Size-code meaning, company criteria and API representation remain
open. The reference remains partial test data.

The existing resolver's time, lookup, HTTP, retry, output-correction and usage
limits remain. The collection host shares one technical backup attempt between
proposal/reply calls inside the existing six-start ceiling, using its configured
approved backup; a local structural correction remains bounded. No automatic
provider fallback or additional budget is enabled.

On exhausted geographic technical failure, supported partial fields survive and
the company-bound result is unresolved. `evaluation_incomplete` accompanies the
technical reason, without falsely claiming that the merchant's address is missing.
The order and result travel together through the existing synthetic creation
request. No separate operations message is sent.

The existing `OrderSubmitter` owns dispatch claims, frozen requests and observed
outcomes. Resuming a ready/submitted job reads an existing claim without recreating
an order. Unknown creation remains unknown and never grants retry authority.
Reconciliation tools exist separately. One host-supplied lookup after an unknown result
is described under OL1 below; broader automatic reconciliation and safe creation retry
orchestration remain incomplete.

The later outcome notification uses `submission_reply` and `MessagingPort`. A
notification claim is saved before sending; unknown/failed delivery is not resent.
Exceptions stop the job as blocked for investigation instead of unbounded retry.
Since schema 23 a stopped job keeps a reason code (`JobStopped.code`; a failure during a
claimed send is `delivery_unconfirmed`) and the claimed message (`claim`). A person releases
it only through the operations view of the single service (see `docs/service.md`): resend
once, mark as told, or record the outcome after a manual check. Automatic retry and
durable delivery receipts remain future work. Recording messaging establishes no real channel delivery.

## Result through the front door (OL1)

Owner decisions OL1–OL4 (2026-11-16). `ConfirmedOrders(..., results=, reconcile=)`:

- `results` is a front door (`FrontDoorRuntime`: `awaits_result`, `report_result`). When the
  order was confirmed through `OrderTask`, its topic waits for the result (schema 18,
  `topic_results`), and the worker sends `outcome_notice` text through the front door: the
  order's label, the result and a fixed next step. It is linked to the order topic and sent
  at once, even when the merchant is in another task. The saved state (`created`,
  `not_created`, `unknown`) changes only after the channel accepts the message. An order
  that no topic waits for keeps the direct notice described above.
- While the result is pending, a reply to one of that order's messages gets a fixed “being
  sent” notice. After a created order, such a reply is told that changing a sent order is not
  available yet. No model classifies these replies; other messages route as before.
- `reconcile` is the host's saved lookup, `async (ReviewKey) -> ReconciliationOutcome`. With
  it, an unknown creation result tells the merchant we are checking (phase `checking`), the
  next worker pass runs the one-claim lookup, and one follow-up reports found or not created.
  If the lookup does not establish the result, the merchant is told once that it needs a
  manual check and the job stops as blocked. Without `reconcile`, no check is promised.

Open: when the lookup should run after an unknown result and whether it may repeat (T007);
recovery of blocked jobs other than through the operations view; a host that uses `OrderTask` with background jobs but no `results`
leaves the topic's result pending; real channel delivery; existing-order changes.

The local playground opts in using `--intake-only --synthetic-submission
--background-directory PATH`. Restarting with the same explicitly selected directory
opens its synthetic application/company/jobs files and resumes pending work. Older
preview modes and sessions remain available. Its manual state view/export reads
available background outcomes; it does not create an order. This is a local
synthetic integration, not a deployed Talabetak/WhatsApp service.
