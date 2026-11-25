# Increment history

These sections were moved unchanged from `README.md` on 2026-11-01, newest first. They record what each increment added and its evidence at the time; some describe behavior since replaced (for example the first geographic resolver, removed 2026-11-01). The README and the other `docs/` files describe current behavior.


## Tool-loop geographic resolver — 2026-11-01 (moved from the README on 2026-11-25)

Intake geography now uses `ToolLoopResolver`: the model searches every curated
company area label (spelling-, article- and transliteration-tolerant), asks Lebanon-restricted Google
Places where landmarks are, and finishes only on an area a search returned; branch
and route come from the reference. On the 50-address answer key it scored 138/150
through the application runtime (held-out 81/90), against 24/150 for the previous
resolver. The previous `GeographicResolver`, its prompt and its
resolve/screen/pilot/evaluate commands are removed (last in commit `25ccb09`);
sections below about them are historical. `python -m wasel_runtime.geography` keeps
the offline setup and ledger commands. See [routing setup](routing-intake.md)
and [geographic resolution](geography.md).

Search preserves Latin vowel positions, excludes standalone digits and fuzzy or
short-consonant embedded fragments in address context, keeps specific address clues
within a searched company group, and reports truncated candidate lists explicitly. A
resolver-only Google-off switch supports paired evaluation; production defaults remain
enabled. Multiword searches expose exact name mentions separately from whole-name
matches, with no fuzzy fragment matching. Google lookups accept explicit locality
context chosen by the model. Road-name ambiguity is verified through address clues
and Google; an in-town public place takes precedence over its broader town using the
parcel service's applicable assignment. On the 2026-11-14/15 150-run answer-key
comparison (`tool-loop:57765a8f57ad`), the resolver scored 148/150 with 0 wrong routes
(82/84 resolvable held-out) with Google enabled and 146/150 with 0 wrong routes
with Google disabled (`--no-google`); the 2026-11-01 scores above remain historical
(note: 33 of 50 answer-key cases remain pending owner review).

Coordination replies can identify an open order by its unique customer name as well as
its order number. Replies to a released combined message also carry its original
`(1)`, `(2)` positions into routing and validation. Duplicate names and unmapped
positions are held; exact excerpts and cross-case checks still apply. Offline checks
cover the wiring; real-model acceptance of these new anchors remains pending.

## Optional exact weight and explicit parcel service

Exact kilograms are optional. Preserve and validate positive weight when supplied;
missing weight does not prevent completion. `parcel_service` on the existing draft
is `normal`, `bulky_heavy`, explicit `unknown`, or absent/unclassified. Where the
service distinction is needed, ask **“Is the parcel bulky or heavy?”**. A category
needs source evidence; 1X, fragility, price, merchant identity and kilograms do not
establish it, and no category creates a numeric weight.

A sole assignment covers both categories. With alternative services and unknown
classification, keep supported locality and leave service/route unresolved for
operations review. Existing geographic uncertainty remains nonblocking for submission.
Category edits require fresh checks, exact summary and confirmation; automatic
synthetic submission and review-only mode retain their existing gates.

Older weight-only records remain readable without category inference. An absent
new field is omitted from serialization to preserve legacy fingerprints/summaries;
explicit unknown is retained. `require_weight` remains callable but is a no-op;
the former `bulky_above_kg` test-policy setting is accepted and ignored. New routing
contexts invalidate the former weight-selector mapping version. Talabetak size codes,
production bulky/heavy criteria and API representation remain unresolved. Changed
runtime instructions/tool language has **pending real-model acceptance**; offline
tests establish guards and wiring only. See [routing](routing-intake.md) and
[source evidence](intake-grounding.md).

## Price evidence in intake

The intake-only instructions ask the model to cite the exact price phrase rather
than an entire order containing unrelated numbers. When a merchant answers a price
clarification, the model is instructed to refer back to the original price evidence.
The source, amount and currency checks remain unchanged. The local host provides
one targeted correction within the existing turn budget; repeated invalid model
actions can still require clarification. No broad language-accuracy claim follows.

## Natural confirmation and currency-bearing price proposals

In the intake-only profile, the model is instructed to interpret a contextually
clear “perfect” after the presented summary as approval, while preserving the
existing exact-summary, actor and correction gates. When the model proposes a
currency-bearing price such as `20$`, intake parses the amount and still checks
it against the cited merchant evidence and applicable currency. Conflicting
amounts/currencies remain blocked. Evidence is required for intent and approval.
A focused real-model run passed for the observed wording; broad language accuracy
and repeated malformed model actions remain unproven.

## Geographic run tracing

The local synthetic playground can inspect a confirmed order's tool-loop steps
(company searches, Google place searches and the finish), the final result and safe
diagnostics. Traces are in memory for the current process; routine diagnostics keep
no addresses, provider responses or credentials. Tracing observes behavior; it does
not establish geographic accuracy.

## Confirm first, process geography in the background

The new experimental intake-only profile collects required fields and presents a
summary without geographic questions or waiting for the resolver. Confirmed orders
are saved in WASEL; durable background jobs attach geographic findings, submit one
combined order/result to the local synthetic company and record a later outcome
notification. Unresolved results retain reliable partial fields. The existing
submission claim prevents automatic duplicate creation on restart.

See [behavior, recovery limits and simulated integrations](confirmed-background-orders.md).
`wasel_core.intake.Intake(..., defer_geography=True)` removes geographic adequacy
from readiness; compose `OrderChecker(..., defer_geography=True)` for collection.
`SingleOrderConversation(..., confirmed_handler=jobs.enqueue)` durably schedules
post-confirmation work through `wasel_runtime.confirmed_orders.ConfirmedOrders`.
The application database stays schema v5; the explicit synthetic job database is
separate. Real adapters, broad language/geography acceptance, amendments, blocked-job
recovery and notification receipt/retry orchestration remain incomplete.

## Confirmed intake through merchant outcome

`SingleOrderConversation(..., submitter=OrderSubmitter(...))` now automatically hands
fully confirmed intake to the existing one-attempt submission coordinator and sends
an English/Arabic merchant outcome through `MessagingPort`. Configure
`SQLiteOrderReviews` and `SQLiteSubmissions` with the same schema-v5 synthetic database;
no tables or migration were added. All conversation readiness holds remain enforced.
Acceptance/found includes the official order number; rejection includes company
reasons; uncertainty/failure never fabricates a number or triggers a resend.
Unconfirmed local saving or a found-result case conflict is reported separately.

`submission_reply` is a pure formatter; `conversation.report(outcome)` also accepts
an explicit reconciliation result. Sending failure never repeats company creation.
Intake closes when submission starts; later instructions/amendments remain future work.
Reply-attempt deduplication is local to the conversation instance; restart/channel
receipt handling remains a host responsibility. Omitting `submitter` keeps the local
preview review-only. Offline integration proves the connected synthetic path, not
live WhatsApp delivery or language accuracy. See [composition and limits](single-order-intake.md#optional-automatic-submission-and-merchant-outcome).

## Explicit application of saved found evidence

Trusted application code can call `apply_saved_found(store, review_key, account_context)`
from `wasel_core.reconciliation`. It uses already established merchant-scoped account
authority and durable validated found evidence originally saved after a case revision
conflict. It performs **zero creation, lookup or account calls**. No merchant command
or confirmation step is added.

The current case must preserve the exact order, confirmation, country and original
unknown submission. A later current geography is retained. A conflicting number or
incompatible state blocks application. One SQLite transaction compares the revision
and saves acceptance, an application receipt and audit together. Matching repeats
are harmless; a second race returns a conflict. The original lookup conflict,
unknown creation report, frozen request and attempts stay intact. Failed or uncertain
writes return the saved official number with a warning; an explicit later call reads
durable state. Startup does nothing automatically.

```bash
uv run python -m wasel_runtime.saved_found_application --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
```

This offline demo uses in-process synthetic services and temporary durable SQLite.
Its setup creates one unknown submission and one saved found/conflict result;
the application phase reports zero company calls and a stable repeat after restart.
Schema v5 is unchanged: a validated optional receipt lives in the existing
reconciliation row. Use the updated runtime for enriched records. See the
[eligibility, authority and failure contract](order-reconciliation.md#explicit-local-application-after-a-saved-conflict).
Broader creation/investigation recovery, retries, real company finality and T001/T007
remain incomplete. This branch is separate from the intake implementation and main.

Verified offline: **1,141 tests**, including **64 saved-found application cases**,
Ruff lint/format, eleven README Python examples, source/wheel builds and the
built-wheel zero-call demonstration pass. Tests establish local behavior only.

## Bounded reconciliation of a saved unknown creation

`OrderReconciler.reconcile(review_key, account_request)` establishes one lookup
operation using the exact saved creation request and separate current account
context. Only durably saved unknown creation results qualify. A durable claim
allows one caller to progress; concurrent callers and restart read its existing
state. No creation retry or lookup replay occurs. Interrupted/denied/inconclusive
investigations remain blocked temporarily; a separate safe-recovery protocol is
required later.

Found evidence retains the official number and reconciles a compatible current
case to accepted with lookup provenance, preserving the original creation report
and attempts. Authoritative noncreation remains separate from rejected/failed and
grants no retry authority. Empty searches and failed lookup preserve uncertainty.
Observed numbers survive result-save failures; case conflicts preserve evidence
without overwriting another write.

```bash
uv run python -m wasel_runtime.order_reconciliation --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
```

Other synthetic scenarios: `--scenario not_created`, `inconclusive`, `denied`,
`unavailable` or `invalid_data`. The demo uses loopback HTTP and temporary durable
synthetic state, with structured approval and replayed geography. Application
schema **v5** adds one reconciliation table; older files require explicit
`db-upgrade`. See [authority, evidence, persistence and recovery boundaries](order-reconciliation.md).
Real company guarantees, unfinished creation recovery, later investigations and
safe retries remain incomplete; T001/T007 stay open.

Verification: **1,077 tests**, including **67 new reconciliation integration cases**,
Ruff lint/format, eleven README Python examples, offline sdist/wheel builds and
built-wheel found/noncreation/inconclusive loopback demonstrations pass locally.
These checks establish local behavior, not real company guarantees.

## Confirmed-order submission: one initial synthetic attempt

`OrderSubmitter.submit(review_key)` advances a saved, checked and confirmed
WhatsApp order to one company-creation attempt. This is an application operation
after approval, with no extra merchant command or confirmation. It loads current
review evidence and atomically claims the draft before dispatch, preserving the
exact request, reference, translated parameters, pending case and attempt events.
Repeated/concurrent callers and restart never resend a claimed order.

Accepted results return and persist the official synthetic company number;
rejected, definitely failed and unknown results retain distinct meanings.
Unknown/interrupted submissions require reconciliation. If saving an observed
acceptance fails, its official number remains available with an explicit
persistence-unconfirmed warning. The separate bounded reconciliation operation
above handles saved unknown results; no creation retry or polling is implemented.
This is local workflow behavior, not company
idempotency or exactly-once delivery.

```bash
uv run python -m wasel_runtime.order_submission --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
```

Add `--scenario rejected`, `--scenario definite_failure` or `--scenario lost_reply`
to demonstrate the other outcomes. The demo uses real loopback HTTP, temporary
synthetic company/application databases, replayed geography and trusted structured
approval events. It reopens storage and repeats the application operation without
another create. It does not interpret merchant language or send messages.
See [execution, durability and recovery boundaries](order-submission.md).

Submission introduced schema **v4** with one execution table and explicit
`db-upgrade` for older files. Submission-checkpoint verification: **1,010 tests**, including 53 new
submission integration cases, pass; Ruff lint/formatting pass. Live company/channel
integration and broader recovery remain incomplete. T001/T007 stay open.

## Current model deployment

The configured local flows use GPT-6 Luna through Azure for intake, replies,
semantic review and geographic reasoning. `examples/routing-intake.toml` selects
`geography-luna.toml`, retaining the original geographic ledger and limits.
Historical Gemini screening settings/reports remain separate. Company checks
remain simulated. See [routing configuration](routing-intake.md).

## Single-order intake and natural review

Intake now checks price and fragility against bounded supported source wording
and detects clipped negation in fragility and address-carried delivery instructions.
Exact quotes remain unchanged; mismatches and ambiguity hold affected fields even
when an older value or default exists. Equivalent decimals and evidenced zero stay
valid. See [supported forms and limitations](intake-grounding.md).

The local host now lets Luna interpret full conversation context, request read-only
Google place evidence and propose source-evidenced changes. It writes natural
replies from actual accepted results. The model is instructed to keep questions and repeated references separate from
address facts. Live compliance is inconsistent. Positive selection binds a previously displayed finding
and current merchant evidence; selection, order completion and later summary
approval remain separate. Code owns source/value validation and workflow gates;
model wording is not proof of a saved change. The existing six-start/48 KB and
usage limits remain. See [geographic tools and limits](address-assessment.md).

Search-before-clarification now has a host backstop: unresolved source clues must
receive one bounded geographic evidence attempt before another generic locating
request. Luna forms the query; unchanged locating context is not searched again
automatically. The handoff shares the original planning and usage limits. A focused
address-only live replay returned a candidate without selecting or completing.
This does not close earlier retention, selection-meaning or completion/context gaps.

Current offline checks: 1,388 application tests, 29 scripted host tests, 54 fixture
assertions, Ruff, eleven README examples and packages. Broad end-to-end conversation
acceptance remains incomplete; see [scope and failure boundaries](address-assessment.md).

`wasel_core.intake.Intake` collects partial order details in memory using a trusted
`AccountContext`. `SingleOrderConversation` connects source-evidenced proposals
to automatic `OrderChecker` execution and the existing exact-summary review.
Ordinary contextual chat approval needs no keyword or button. Code binds it to
the current pre-turn summary and checks; corrections require new review.
Completed intake and later replies pass through an injected read-only semantic
review before summary/confirmation. Findings return to intake for one repair
and re-review or merchant clarification. Bounded technical reviewer outages may
continue to merchant confirmation with the review outcome kept internal; existing
blocking checks remain mandatory. A missing reviewer is an error. Company
creation is excluded.

The local workspace harness can connect the actual geographic resolver through
`examples/routing-intake.toml`, while company checks remain simulated and messaging
is recorded locally. This mode accepts optional exact weight and uses the
owner-curated partial test reference. Missing or uncertain routing stays flagged
for operations. See [routing setup and limits](routing-intake.md).
It is not a live WhatsApp or company connection. Real Gemini and GPT-6 Luna/Azure reviewer probes passed
three preserved reference/error controls each; primary connected owner-wording
probes also passed. These are narrow checks, not broad language acceptance.
Broader multilingual accuracy, real incomplete-data retention (T001) and live
company/channel integration remain incomplete. See [contracts, host responsibilities and limits](single-order-intake.md).

## Checked WhatsApp order review and confirmation

`OrderReviewer` now sends a readable full summary for one complete checked
WhatsApp order and accepts trusted structured approval correlated to that exact
summary. No read receipt is mandatory. Business corrections require rechecking,
a full updated summary and new approval. Explicit check invalidation persists in
SQLite across restart; unchanged business approval remains gated on fresh checks.
Company website confirmation stays company-owned. Review alone makes no creation call;
the separate submitter above consumes its saved evidence.
Verification: 957 tests (67 new), lint/formatting, eleven README examples and
offline source/wheel builds pass locally.

```bash
uv run python -m wasel_runtime.order_review --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json --correct-price 18.4500
```

This uses replayed synthetic geography, loopback company HTTP, recording messaging
and invented structured events. It proves neither message delivery nor language
understanding. See [inputs, evidence, failure handling and durable invalidation](order-review.md).
Review introduced schema v3; current application schema v5 requires explicit `db-upgrade` for older databases. Real-data saving remains disabled. Transient collection/contextual interpretation and synthetic submission are implemented separately; live integrations remain incomplete.

## Shared complete-order checking

`OrderChecker.check_order(request)` now executes shared checking for one complete
structured order with established account/country/company context. It invokes the
existing geographic interface, then company validation for WhatsApp. Portal and
warehouse entry retain company-owned company checks. Exact-input-bound reports
preserve partial findings, company blocking and separate nonblocking geographic
review. The checker itself does not collect details, confirm, store cases or create orders.

Run the invented-data demo from this repository after setup:

```bash
uv run python -m wasel_runtime.order_checking --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
```

It replays supplied synthetic geography and uses the existing company simulator
over loopback HTTP with temporary isolated state. It performs no live reasoning.
See [inputs, results, failure handling and demo variants](order-checking.md).
Local verification passes 890 tests (50 new), lint/formatting and eleven README
Python examples. Live geographic/company acceptance remains incomplete.

## Stage 1 resolver code checkpoint

Historical. The first resolver, its evaluation commands, suites and reports were
removed on 2026-11-01 and remain in git history (last in commit `25ccb09`). The
current resolver is described at the top of this file.

## Stage 0 foundation checkpoint

New foundation contracts include complete `SingleOrderInput`/`BatchOrderInput`, delivery-problem records, independent order-status/custody reads, plain-text messaging/delivery records and operation-history/journal records. Import them from `wasel_core.domain`; corresponding ports are in `wasel_core.ports`. The batch input is transient, with 1–10 complete drafts for one merchant/actor/channel/entry mode and unique draft IDs.

`wasel_runtime.settings.load_settings(Path("examples/simulator.toml"))` reads strict immutable TOML settings and separate synthetic resources. `FilePolicy(settings).get_policy()` returns supplied defaults/mappings; unknown statuses remain unknown. Settings changes need restart. Real-data saving is rejected, and `settings.require_simulator()` rejects real mode without fallback. No verified company connector exists. `RecordingMessagingAdapter` records synthetic plain-text requests in memory and returns **accepted**, without claiming delivery.

Save simulator TOML settings and geography, account and scenario JSON fixtures as
UTF-8. The runtime reads them explicitly as UTF-8, preserving Arabic names,
descriptions and configuration values on Windows. Administration commands emit
ASCII-escaped JSON so legacy terminals can print it; parsing recovers the original
text. This prevents a successful command from being reported as invalid input solely
because its output contains Arabic. Five offline regressions reproduce the original
failures and pass after the correction; the combined suite passes 840 tests, lint,
formatting and eleven README examples. Synthetic-data and permission rules are unchanged.

Synthetic durable SQLite memory and admin commands are implemented below. Simulator/HTTP and the GitHub check workflow are implemented below. The existing contract examples below describe record construction, not those future executions. 710 tests, eleven README examples and Ruff checks pass in a clean locked environment and against the built wheel. Stage 1 live development evidence is described above and in the linked evaluation report.

WASEL is a logistics operations application under development. Each delivery company will run a separate deployment with a reusable core, company-specific adapters, and separate operational data and credentials. Talabetak is the first intended integration.

Source repository: [haf330/WASEL](https://github.com/haf330/WASEL) (private).

## Company-first resolver integration — 2026-10-31

Implemented: company retrieval compares area names, legacy city context and route
labels; fuzzy area candidates remain available beside exact broad matches. Model
clues retain exact source excerpts and may carry up to four bounded search variants.
Variants are unverified search hypotheses and do not edit the saved address. The model
compares combined company context before choosing a Google lookup; clue labels alone
no longer force an initial lookup. Focused model lookup questions are preserved with
useful address context. Existing source, country, assignment, clue-relationship,
parcel-service eligibility and partial/unresolved gates remain in force.

Open work: Google fallback has not demonstrated an independently verified successful
company-area disambiguation. Existing Google grounded evidence adapter remains; the
experimental direct Places and nearby search programs are not production adapters.
Do not interpret a place address as company coverage. Candidate noise, model action
reliability, shortlist completeness and weak-spelling stability need further work.
Unknown parcel category still cannot select a normal route in a dual-service area.
An integrated synthetic Marj probe returned unresolved, retaining locality and Bekaa
branch with route omitted. This is integration evidence, not geographic acceptance.
Verification: application suite 1,756 tests passed; routing baseline keeps historical
observations and records one current retrieval change (092 adds the specific fuzzy district). General geography acceptance remains incomplete.
