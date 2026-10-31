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
Reconciliation tools exist separately; automatic reconciliation and safe creation
retry orchestration remain incomplete.

The later outcome notification uses `submission_reply` and `MessagingPort`. A
notification claim is saved before sending; unknown/failed delivery is not resent.
Exceptions stop the job as blocked for investigation instead of unbounded retry.
Blocked-job recovery and durable notification-receipt/retry support remain future
work. Recording messaging establishes no real channel delivery.

The local playground opts in using `--intake-only --synthetic-submission
--background-directory PATH`. Restarting with the same explicitly selected directory
opens its synthetic application/company/jobs files and resumes pending work. Older
preview modes and sessions remain available. Its manual state view/export reads
available background outcomes; it does not create an order. This is a local
synthetic integration, not a deployed Talabetak/WhatsApp service.
