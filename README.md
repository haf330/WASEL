# WASEL

## Tool-loop geographic resolver — 2026-11-01

Intake geography now uses `ToolLoopResolver`: the model searches every curated
company area label (spelling- and article-tolerant), asks Lebanon-restricted Google
Places where landmarks are, and finishes only on an area a search returned; branch
and route come from the reference. On the 50-address answer key it scored 138/150
through the application runtime (held-out 81/90), against 24/150 for the previous
resolver. The previous `GeographicResolver`, its prompt and its
resolve/screen/pilot/evaluate commands are removed (last in commit `25ccb09`);
sections below about them are historical. `python -m wasel_runtime.geography` keeps
the offline setup and ledger commands. See [routing setup](docs/routing-intake.md)
and [geographic resolution](docs/geography.md).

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
tests establish guards and wiring only. See [routing](docs/routing-intake.md) and
[source evidence](docs/intake-grounding.md).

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

## Candidate-focused geographic evidence

After an address search, the background resolver can request Google evidence for a
specific supplied company area while retaining the useful address context. It can
make distinct candidate lookups within the configured time and request limits. If a
model finishes unresolved with an uninvestigated uncertain candidate, code can request
one bounded follow-up and ask the model to reconsider. A validated unresolved partial
result is retained if optional follow-up work fails. The model can report comparisons
with evidence references; citations, names and proximity do not prove geographic or
company identity. Company routes still come from supplied applicable assignments.

A real synthetic probe made an address lookup and an El Marj candidate lookup,
compared El Marj and Taanayel, and remained unresolved. Model judgment and partial
localities are not independently proven; repeated live evaluation remains necessary.
The playground shows model comparison explanations in the live trace and exports;
exports omit Google finding summaries. Company/channel integrations are simulated.

## Geographic model response handling

When the model emits an initial clues action followed by a premature lookup and
optionally a finish action in one response, the resolver keeps only the validated
clues. It discards the unexecuted actions and performs the normal evidence search,
source checks and routing validation. Conflicting clue actions, malformed tails and
other invalid outputs still fail safely. Two real synthetic probes exercised this
recovery and continued to Google; both outcomes remained unresolved. This does not
prove general model or geographic reliability.

## Geographic relationships and evidence

The background resolver records each area clue, its local company candidates and
the relationship gate decision. The model can explain that a clue describes the
same area or broader context using cited geographic findings; conflicts, uncertain
or unsupported relationships stay unresolved. Source citations and matching
company assignments are checked, but do not prove the model interpreted geographic
evidence correctly. If the model identifies a resolved area with one cited complete
company assignment, code fills missing branch and route. Supported unresolved model
results retain partial fields. Google text searches request landmark location and
relationships while keeping all identified useful address context. Provider answers
may omit the necessary facts. Real tests included location-focused evidence but did
not demonstrate reliable resolution of the El Marj case; malformed model outputs
also prevented two attempts. Company data remains a partial local test reference.

## Clue-based background search

The configured background resolver identifies source-bound address clues and
searches candidate company areas separately for broad and specific place phrases.
It combines relevant geographic excerpts for Google and excludes recognized
non-location floor details while retaining the full saved order address. It verifies
returned source countries and routes against the partial company reference and keeps
uncertain results unresolved. Extraction and floor filtering are not exhaustive.
A limited live synthetic run succeeded; production mappings and broad geographic
accuracy remain unverified. See [routing setup](docs/routing-intake.md).

## Geographic run tracing

The local synthetic playground can inspect a confirmed order's background resolver
actions, eligible company candidates, Google response shape/status and validated
summaries with source links, plus the final result and safe diagnostics. These
bounded traces are in memory for the current process and do not expose private model
reasoning. Explicit conversation exports include trace metadata and references but
omit Google finding summaries. Previous sessions and restart cannot recover traces.
No raw provider response or credentials are written to routine diagnostics. The
trace observes existing routing behavior; it does not establish geographic accuracy.

## Evidence-assisted company-area search

The configured confirmed-order background flow can search the partial company
reference again using returned Google geographic findings. It keeps the original
candidates and checks any resulting assignment against the expanded snapshot before
saving the result. Google does not supply company routes. The model decides when to
request evidence; that decision can fail, and provider failures or ambiguity may leave
the result unresolved. Controlled tests cover this path; successful live retrieval of
an additional company area is not yet verified. The reference is a test dataset, not
verified production mapping. See [routing setup](docs/routing-intake.md).

## Confirm first, process geography in the background

The new experimental intake-only profile collects required fields and presents a
summary without geographic questions or waiting for the resolver. Confirmed orders
are saved in WASEL; durable background jobs attach geographic findings, submit one
combined order/result to the local synthetic company and record a later outcome
notification. Unresolved results retain reliable partial fields. The existing
submission claim prevents automatic duplicate creation on restart.

See [behavior, recovery limits and simulated integrations](docs/confirmed-background-orders.md).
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
live WhatsApp delivery or language accuracy. See [composition and limits](docs/single-order-intake.md#optional-automatic-submission-and-merchant-outcome).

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
[eligibility, authority and failure contract](docs/order-reconciliation.md#explicit-local-application-after-a-saved-conflict).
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
`db-upgrade`. See [authority, evidence, persistence and recovery boundaries](docs/order-reconciliation.md).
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
See [execution, durability and recovery boundaries](docs/order-submission.md).

Submission introduced schema **v4** with one execution table and explicit
`db-upgrade` for older files. Submission-checkpoint verification: **1,010 tests**, including 53 new
submission integration cases, pass; Ruff lint/formatting pass. Live company/channel
integration and broader recovery remain incomplete. T001/T007 stay open.

## Current model deployment

The configured local flows use GPT-6 Luna through Azure for intake, replies,
semantic review and geographic reasoning. `examples/routing-intake.toml` selects
`geography-luna.toml`, retaining the original geographic ledger and limits.
Historical Gemini screening settings/reports remain separate. Company checks
remain simulated. See [routing configuration](docs/routing-intake.md).

## Single-order intake and natural review

Intake now checks price and fragility against bounded supported source wording
and detects clipped negation in fragility and address-carried delivery instructions.
Exact quotes remain unchanged; mismatches and ambiguity hold affected fields even
when an older value or default exists. Equivalent decimals and evidenced zero stay
valid. See [supported forms and limitations](docs/intake-grounding.md).

The local host now lets Luna interpret full conversation context, request read-only
Google place evidence and propose source-evidenced changes. It writes natural
replies from actual accepted results. The model is instructed to keep questions and repeated references separate from
address facts. Live compliance is inconsistent. Positive selection binds a previously displayed finding
and current merchant evidence; selection, order completion and later summary
approval remain separate. Code owns source/value validation and workflow gates;
model wording is not proof of a saved change. The existing six-start/48 KB and
usage limits remain. See [geographic tools and limits](docs/address-assessment.md).

Search-before-clarification now has a host backstop: unresolved source clues must
receive one bounded geographic evidence attempt before another generic locating
request. Luna forms the query; unchanged locating context is not searched again
automatically. The handoff shares the original planning and usage limits. A focused
address-only live replay returned a candidate without selecting or completing.
This does not close earlier retention, selection-meaning or completion/context gaps.

Current offline checks: 1,388 application tests, 29 scripted host tests, 54 fixture
assertions, Ruff, eleven README examples and packages. Broad end-to-end conversation
acceptance remains incomplete; see [scope and failure boundaries](docs/address-assessment.md).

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
for operations. See [routing setup and limits](docs/routing-intake.md).
It is not a live WhatsApp or company connection. Real Gemini and GPT-6 Luna/Azure reviewer probes passed
three preserved reference/error controls each; primary connected owner-wording
probes also passed. These are narrow checks, not broad language acceptance.
Broader multilingual accuracy, real incomplete-data retention (T001) and live
company/channel integration remain incomplete. See [contracts, host responsibilities and limits](docs/single-order-intake.md).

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
understanding. See [inputs, evidence, failure handling and durable invalidation](docs/order-review.md).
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
See [inputs, results, failure handling and demo variants](docs/order-checking.md).
Local verification passes 890 tests (50 new), lint/formatting and eleven README
Python examples. Live geographic/company acceptance remains incomplete.

## Stage 1 resolver code checkpoint

Historical: this resolver and its resolve/screen/pilot/evaluate commands were removed on 2026-11-01.

The bounded geographic resolver, OpenRouter/Google connectors, configurable limits,
safe diagnostics, shared usage ledger and local resolve/screen/evaluate commands
are implemented. Historical real model screening and Google checks ran. Candidate 1
(`google/gemini-3.7-flash` through `google-vertex/global`) was selected from three
explicit endpoints. Google evidence uses verified Grounding Lite summaries with
source links in local output. Existing geographic contracts remain unchanged.

Combined with completed shared-main changes, local checks pass 911 tests,
lint/formatting and eleven README examples. See
[behavior and setup](docs/geography.md), [evaluation results and limitations](docs/geography-evaluation.md)
and [reference review](examples/geography/REFERENCE_REVIEW.md). Live acceptance
and unsupported URL limitations are reported there. No real company mappings,
customer-data approval, intake/submission integration or production readiness are claimed.

The contextual development increment adds prompt `wasel-geography-v4` and a
`pilot` command: one selected endpoint, one fresh run per reviewed development
case, with actual returned geographic fields in the run report. The five cases
use explicitly invented company mappings. See the
[development references](examples/geography/DEVELOPMENT_REVIEW.md) and
[pilot command](docs/geography.md). A development pilot is not final acceptance. The [development report](docs/geography-development.md)
records 4/5 matches under v3 and one targeted partial-field match under v4.

The geographic UTF-8 correction passed 835 tests, lint/formatting and eleven README
examples. Geographic command files and saved reports use UTF-8 explicitly,
preserving Arabic on Windows. Console JSON escapes non-ASCII characters for legacy
terminals; decoded JSON values remain unchanged. Five offline regressions cover
settings/credentials, requests, screening/final evaluation and console output.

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

## Current capability

`CanonicalOrderDraft` validates a complete order intake snapshot awaiting confirmation. It includes authenticated entry context, customer details, address text, order price excluding delivery charge, parcel count, delivery preferences, source references, and UTC timestamps. It generates an internal draft UUID. It does not create a company order or assign an official company order number.

The model preserves name spacing within names, original address text, and exact decimal prices. Phone numbers are checked against country numbering metadata and stored in E.164 international format. Deployment context supplies a country for national numbers; adapters will format numbers for company APIs and local display. Number validation does not verify ownership or reachability.

With a known phone region, bare ASCII country-prefixed digits such as `254712345678`
can normalize to `+254712345678`. The full digits must already match a valid E.164
number; the added interpretation never repairs or removes digits. If the regional
and international interpretations are valid but different, validation rejects the
input as ambiguous; supply `+` or `00` to make the international intent explicit.
This applies to both phone fields. Existing national parsing and explicit formats
remain supported; unprefixed numbers still require a known region. The fallback
does not infer a country from the address, expand to formatted/Unicode bare foreign
inputs, or change raw source/evidence text.

Phone and customer requirements remain provisional pending the company contract. A known currency default may come from deployment context; nonzero prices require a resolved currency. Zero prices can omit currency. Use strings or `Decimal` for fractional monetary and weight values; binary floating-point inputs are rejected to avoid precision loss.

Draft snapshots are immutable and reject unknown fields. Source references identify conversation/request records. Synthetic operation memory and submission journals can now retain those records separately, as described below. The caller must authenticate and authorize merchant/staff context before constructing records. Confirmation/submission record validation is implemented below; full intake conversations, edit history, live-verified address reasoning and routing, incomplete-input collection, batch workflows, receipt calculations, real API submission, and external integrations are not implemented. Synthetic persistence and transient complete batch inputs are implemented. WASEL is not ready for production use.

`GeoResolution` validates a separate, immutable geographic result linked to an order draft. One status covers destination and routing: `resolved` requires a named locality plus branch and route IDs; `unresolved` retains an incomplete conclusion; `failed` records a technical evaluation failure. Zone and country are optional. Locality means an area, town, or neighborhood, not an exact map pin. The model checks country-code syntax (uppercase two-letter text), not geographic validity or supported-country policy. Company configuration will supply country context and mappings; the core has no country default.

Unresolved and failed results require reason codes and preserve supported partial information. A failed result requires a technical reason (`provider_unavailable` or `lookup_error`); it need not invent a geographic problem. Technical failure alone uses `failed`. Other codes are `insufficient_address`, `ambiguous_destination`, `conflicting_evidence`, `missing_mapping`, and `outside_coverage`. Resolved results have no failure/review reasons. `needs_operations_review` is derived from status. These results do not block draft validation; a draft can exist without any geographic result. Absence means not evaluated yet. Sending review flags to operations remains unimplemented.

Results require the actual evaluation timestamp, normalized to UTC, and optionally retain evidence references and a company-mapping version. They do not contain coordinates, alternative destinations, confidence scores, raw provider/LLM responses, or free-text operations notes. Address text and the map link remain on the order. This record is a data contract. The Stage 1 resolver now consumes it as described above; sample correctness is measured separately in the Stage 1 evaluation report. A future intake workflow must show substantive destination corrections in the order confirmation.

`OrderCaseFile` validates an immutable record containing a complete order snapshot, explicit country context (including `None` when unknown), an optional matching geographic result, optional confirmation/submission records, an optional official company order number, and UTC case timestamps. The nested draft UUID is the case identity. No separate case ID or batch ID is generated. `needs_operations_review` is derived and true for missing, unresolved, or failed current geography; these conditions do not block the contract.

`OrderConfirmation` requires an actor, actual confirmation time, confirmation evidence reference, and business-content fingerprint. The fingerprint binds the draft and merchant identity to customer details, address/map link, exact order price/currency, parcels, and delivery preferences. Timestamps, source references/channel, creator/entry metadata, and internal geography do not affect it. Changing business details invalidates a carried-over confirmation. Fingerprint matching does not authenticate the actor, enforce merchant/staff permissions, or prove that confirmation happened; the trusted integration must establish those facts. The structured review workflow above enforces its supplied actor/content/summary association.

`OrderSubmission` records a WASEL-initiated creation request. Its statuses are `not_attempted`, `pending`, `accepted`, `rejected`, `failed`, and `unknown`. Rejected is a definitive company rejection; failed is a definite technical failure without creation; both require a text reason. Unknown does not claim whether creation occurred. Attempted records require a caller-supplied submission UUID, submitted order snapshot, and actual outcome/state timestamp. The reference identifies a request rather than a logical order or each network retry. An explicit not-attempted record contains no request details.

Attempted WASEL submission requires matching confirmation on the case. Acceptance requires the official company order number, stored once on the case. Other attempted outcomes cannot claim that number. Submission time cannot precede confirmation or follow case update time. Supplied event times require timezones and normalize to UTC. These checks validate the supplied record; they do not establish external truth or enforce transitions between separately constructed snapshots.

The submission retains its own immutable order, optional geographic result, and country context independently of later current routing conclusions. This preserves the core inputs used for that request. Real adapters must preserve exact translated company parameters without credentials. The separate synthetic submission journal now stores translated parameter JSON. No real company lookup, creation retry workflow or company duplicate-prevention guarantee is implemented. Request-reference reuse and history are future workflow responsibilities. Construct validated replacement records for changes; `model_copy(update=...)` does not run Pydantic validation.

A company-created website order may have an official company number without WASEL confirmation or submission records. `submission_status` then reports `not_attempted` **by WASEL**, even though the company order exists. The intended website integration calls shared WASEL checks before company-owned creation, then reports the creation result or supports lookup to link the official number. No website connection or callback is implemented. Synthetic persistence exists; Stage 1 live sample evidence is documented separately. Incomplete-input retention remains unresolved.

## Complete-case storage contract

`OrderCaseStoragePort` defines async `create_case(case)`, `load_case(key)` and
`replace_case(request)` operations. `SQLiteCaseStorage` now implements this contract for synthetic local data.
The contract reuses the existing complete `OrderCaseFile`; `OrderCaseKey` pairs its
draft UUID with supplied merchant scope. The trusted workflow must establish authority.
Foreign-merchant reads/replacements return scoped `not_found` without exposing the case.
Creation cannot reuse an existing draft UUID, even under another merchant.

`StoredOrderCase` wraps the case with a strict positive integer storage revision.
Creation starts at one; each successful replacement increments it by one.
`OrderCaseReplacement` carries the replacement case and `expected_revision` read by
the caller. A future adapter must compare and replace atomically; a conflict changes
nothing. Storage revisions are separate from confirmation fingerprints and submission
references. Storage does not approve business transitions or authenticate identities.

`OrderCaseLoadResult` distinguishes `found`, `not_found`, `temporarily_unavailable`
and `invalid_stored_data`. Only found exposes a case and revision. Call
`result.matches_key(key)` before consuming a read.
`OrderCaseWriteResult` distinguishes `saved`, `already_exists`, `not_found`,
`revision_conflict`, `temporarily_unavailable`, `invalid_stored_data` and `unknown`.
Only saved exposes the exact case and new revision; every other outcome requires a
safe reason and exposes no stored case/revision. Not-found/conflict are replacement
outcomes; already-exists is a create outcome. Unavailability means no write committed;
unknown means commitment is uncertain, so do not claim failure or blindly repeat it.

Use `OrderCaseWriteResult.fingerprint_for_create(case)` for creation reports and
`request.fingerprint()` for replacement reports. Check `matches_create(case)` or
`matches_replacement(request)` before applying a report. These helpers bind operation,
exact inputs (including decimal representation and expected revision), allowed outcome,
and successful saved content/revision. They do not prove a write occurred or provide
idempotency. Adapters must revalidate inputs and decoded records; do not silently repair
corruption or turn it into not-found. Construct validated replacements rather than using
`model_copy(update=...)`, which bypasses validation.

The case boundary exposes latest snapshots only. Prior-version history, real retention/deletion
and incomplete-input handling remain future work. Synthetic conversations, audit and request journals
are implemented separately below. Cases
preserve missing/uncertain nonblocking geography and website creation without invented
WASEL submission history. A case alone lacks the full original creation request, exact
translated company parameters and dispatch evidence needed for safe restart recovery.
These record constructors execute no I/O. Original contract tests use a non-durable double;
additional integration tests verify actual synthetic SQLite atomicity, restart and failures.
No recovery workflow or real company/LLM call executes.

## Geographic operation contract

`GeographicResolutionPort.resolve_geography(request)` defines one asynchronous shared operation
returning the existing `GeoResolution`. No concrete resolver, LLM or evidence-provider integration
exists yet. Both WhatsApp and company website entry can use the same interface.

`GeoResolutionRequest` contains the complete order, explicit nullable country context and optional
`CompanyGeoSnapshot`. Trusted callers apply merchant/company country defaults before calling;
the reusable core adds none. Missing company mappings are different from failed retrieval: `None`
means genuinely absent mappings, while a loading failure must be reported before invocation.
Invalid input records fail validation without invalidating the merchant's order.

`CompanyGeoSnapshot` records source references, an explicit scope description, strict boolean
`coverage_complete`, optional mapping version and company areas. Each `CompanyGeoArea` has a unique
source-entry reference, name, optional description/aliases and zero or more `CompanyGeoAssignment`
combinations. Names may repeat and need not equal the resolved locality. Assignments preserve one
or more supplied branch/route/zone identifiers. Missing identifiers are unknown, not wildcards.
An empty available snapshot is valid; no mappings or company identifiers are invented.

`request.accepts_result(result)` checks the existing address/context binding, supplied mapping
version, referenced permitted assignment combinations and resolved-country consistency. It rejects
outside-coverage claims without a declared complete scope and coverage source reference. Resolved
results require evidence references; supplied routing must be supported together by one referenced
area assignment, including on partial/failed results. These checks validate supplied consistency,
not geographic truth, source authority, actual exclusion, snapshot applicability or freshness.
The integration establishes applicability to this order, including any verified merchant, origin,
service or date dependencies. An address fingerprint does not bind company definitions; reevaluate
after relevant mapping/context/evidence changes even if `accepts_result` still passes.

The future reasoning implementation must consider address text, evidence and company definitions
together. Missing/unusable map links alone do not prevent resolution when other information is
clear. Intake owns destination clarification and address edits. Uncertain company routing remains
nonblocking. Model/provider selection, provider integration, execution limits,
real LLM evaluation, company integration and operations review delivery remain unimplemented/open.
These records and deterministic checks perform no LLM, lookup, messaging or company operation.

## Geographic evidence contract

`GeographicEvidenceProviderPort.lookup_evidence(request)` defines one asynchronous evidence
lookup, separate from `GeographicResolutionPort` and company mapping configuration. It has no
concrete adapter, network calls, retries or reasoning implementation. Both entry channels will
use the shared resolver, which reasons over address text, evidence and company definitions together.

`GeoEvidenceRequest` accepts exactly one nonblank text query or HTTP(S) map link, explicit nullable
`country_context`, and strict positive `result_limit`. The resolver considers both address and link
when supplied, using separate requests. Missing/unusable links alone need not prevent resolution.
Known country restricts lookup; it is not a search preference. No country default is hardcoded.
The request contains no full order, customer identity, price or credentials. Stored query text and
link are retained. URL validation checks syntax only; future adapters must fetch URLs safely.

`GeoEvidenceFinding` holds a source `reference`, label, optional source address/locality/country,
map link and paired finite coordinates. These are intermediate observations, not company areas,
routing assignments or accepted destinations. Coordinates remain internal evidence, outside the
order and final `GeoResolution`. Multiple findings expose ambiguity for the resolver to assess;
intake owns necessary customer clarification. The final geographic result remains one conclusion.

`GeoEvidenceResult` records provider identity, request fingerprint, actual timezone-aware
`retrieved_at` normalized to UTC, findings and outcome. `completed` may have zero findings and no
failure reason. `incomplete` requires reliable partial findings and a safe explanation. Other
outcomes (`unsupported_input`, `temporarily_unavailable`, `invalid_provider_data`) require a reason
and no findings. References must be distinct within a report. Empty search does not establish
nonexistence or company coverage. Translated text/reasons must exclude secrets and raw payloads;
validation alone cannot establish text safety, source truth or freshness.

Before consuming a report, call `result.matches_request(request)`. It checks the full stored input
fingerprint, result limit and country restriction. Findings with foreign or unknown country fail a
known-country request. Adapters must establish country support, never copy the requested country
onto findings without evidence or silently replace a conflicting link with a domestic destination.
Unsupported scope is an explicit unsupported outcome. These checks do not prove geographic truth.
Evidence references may support the existing `GeoResolution.evidence_references`; no case/order
schema changes or automatic routing conclusions are added.

Accepted future ownership: the provider adapter owns brief bounded retries of the same temporary
read-only transport failure, within the resolver's configured overall budget. The resolver chooses
additional/different evidence searches. The calling workflow owns full geographic reevaluation.
Numeric limits, budget propagation, provider choice and live capabilities remain open. Company
adapters/configuration must supply authoritative applicable routing definitions separately.
Missing, unresolved or failed geography stays nonblocking in WASEL; company compatibility remains
unverified. Actual reasoning will require real LLM verification when implemented.

## Geographic evidence record example

Synthetic observations only; this example does not inspect a real address or map link:

```python
from datetime import UTC, datetime
from wasel_core.domain import GeoEvidenceRequest, GeoEvidenceFinding, GeoEvidenceResult

text_lookup = GeoEvidenceRequest(
    query="Example landmark, area A", country_context="LB", result_limit=2
)
link_lookup = GeoEvidenceRequest(
    map_link="https://maps.example/pin-a", country_context="LB", result_limit=2
)
text_evidence = GeoEvidenceResult(
    provider="synthetic-source",
    input_fingerprint=text_lookup.fingerprint(),
    retrieved_at=datetime(2026, 10, 26, 12, tzinfo=UTC),
    status="completed",
    findings=(
        GeoEvidenceFinding(reference="source:place-a", label="Example place A", country_code="LB"),
        GeoEvidenceFinding(reference="source:place-b", label="Example place B", country_code="LB"),
    ),
)
assert text_evidence.matches_request(text_lookup)
assert not text_evidence.matches_request(link_lookup)
# Separate link evidence and reasoning are still needed; no destination is selected here.
```

## Account-context contract

`AccountContextPort` defines one asynchronous operation, `resolve_account_context(request)`, for future company integrations. It has no live company adapter; the synthetic implementation is described below. The input is an `AccountContextRequest` with a non-secret actor reference from a trusted channel integration, source channel, and optional selected merchant ID. Website/warehouse requests require the merchant already selected by the company. A reference is not authentication evidence; the integration must establish a trusted backend handoff or map a verified WhatsApp sender to company records.

`AccountContext` records actor ID, selected merchant ID/name, merchant-versus-staff entry mode, explicit order defaults, and the actual check time normalized to UTC. Staff retain their own actor ID and use the selected merchant's defaults. `AccountOrderDefaults` contains optional currency, national-phone region, and delivery country; each supplied value requires its merchant/company source. Unknown defaults remain `None`. There are no built-in USD/Lebanon fallbacks: future deployment configuration supplies those values. Phone region must be supported by phone metadata; delivery country checks two-letter syntax, not coverage.

`AccountContextResult` distinguishes `ready`, `merchant_selection_required`, `unrecognized_sender`, `access_denied`, `temporarily_unavailable`, and `invalid_company_data`. Ready requires context only. Selection requires at least two choices with unique merchant IDs and display names. Each failure requires a safe text reason and cannot include context or merchant choices. Records are immutable and reject extra fields. These checks do not authenticate actors, establish company permissions, verify text is secret-free, or execute lookups.

The interface documents future adapter obligations: automatically resolve a single authorized WhatsApp merchant, support choices or explicit identifiers, check access again after selection, prefer merchant defaults to company fallbacks, distinguish failed retrieval from missing settings, and make brief bounded retries for temporary lookup failures. Website login/selection and session renewal stay company-owned. No actual lookup, retry, company configuration loader, menu, messaging, or profile cache is implemented. Unrecognized WhatsApp senders must receive no agent reply in the later workflow. Current authorization must still be enforced at the company action.

## Company order-validation contract

`CompanyOrderValidationPort` defines one asynchronous operation, `validate_order(request)`.
There is no live company validator; the simulator supplies explicit synthetic check outcomes. `CompanyOrderValidationRequest` requires a complete
order, the existing trusted account-context snapshot, and explicit nullable country context.
Optional geography must match the order/address and country context. Missing, unresolved, or failed
geography does not itself block checking. Merchant, actor, and entry mode must match account context;
these checks do not authenticate anyone or enforce current company permissions.

`CompanyOrderValidationResult` records the draft ID, input fingerprint, actual UTC evaluation time,
status, detected issues, unavailable checks, and an optional safe failure reason. Statuses are
`completed`, `incomplete`, `access_denied`, `temporarily_unavailable`, and `invalid_company_data`.
Completed means all applicable checks ran, not that the order passed. Incomplete requires named
unavailable checks. Whole-operation failures require a reason; technical failures may retain reliable
findings, while denied access cannot include order findings.

Each `CompanyValidationIssue` has an adapter-defined code, safe message, `error` or `warning`
severity, and optional affected fields. Field names use the canonical order names, `country_context`,
or `geo_resolution.<field>`; leave fields empty for an order-wide problem or an unknown mapping.
Each `UnavailableCompanyCheck` requires a code, safe explanation, and an explicit boolean `required`
from verified company rules. Required unavailable checks, errors, and whole-operation failures set
`blocks_submission`; warnings and unavailable optional checks alone do not. This property is only
the company-check gate, not approval to create an order.

`request.fingerprint()` and `result.matches_request(request)` bind the report to all exact stored
request inputs, including account/geographic snapshots and metadata. This is deliberately conservative:
even timestamp-only changes invalidate matching. Fingerprints survive JSON round trips, but do not
prove check completeness, current authorization, or company-rule freshness. Records are immutable,
reject extra fields, and remain separate from `OrderCaseFile`. Use validated replacements for edits.

The future adapter must check without creating or reserving an order, preserve reliable partial
findings, translate company fields/results, and own brief bounded retries of verified safe temporary
validation failures. Retry limits/timing remain open. Company-owned merchant restrictions remain with
the company. WhatsApp needs company checks alongside WASEL checks; company website entry already
performs company checks and requests WASEL checks/geography without repeating this operation.
Warning presentation is future conversation behavior. No suggested replacement values or extra
approval flow are added. Passing checks does not guarantee creation. Talabetak validation-only
support, exact rules, and website/backend handoff remain unverified.

## Setup and checks

Requires Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). From this repository:

```sh
uv sync --locked
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The current suite has 653 tests covering complete-case storage contracts, order,
geographic result and operation inputs/checks,
geographic evidence contracts,
case/confirmation/submission, account-context, company-validation, company-creation, and company-lookup contracts. Small synthetic adapters demonstrate account
selection/access changes and validation with multiple problems plus unavailable checks. Examples
use synthetic company identifiers and findings; no real company rules, identity checks, permissions,
provider calls, retries, or company routing are exercised.

For a checkout inside iCloud Drive, keep the virtual environment outside the synced directory. On this workspace, synced files acquired macOS hidden flags that caused Python to skip editable-install path files. Set this before the commands above:

```sh
export UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/wasel-venv"
```

The temporary environment can be recreated with `uv sync --locked` if removed.

## Example

```python
from wasel_core.domain import CanonicalOrderDraft

order = CanonicalOrderDraft.model_validate(
    {
        "merchant_id": "00127",
        "created_by": "merchant-account-127",
        "entry_mode": "merchant",
        "source_channel": "whatsapp",
        "customer_name": "Maya Hassan",
        "customer_phone": "70 123 456",
        "original_address": "Hamra, building A, floor 2",
        "order_price": "20.00",
        "parcel_count": 2,
    },
    context={"phone_region": "LB", "default_currency": "USD"},
)

print(order.draft_id)  # Internal WASEL reference, not a company order number
print(order.customer_phone)  # +96170123456
```

Supply `currency` explicitly when available; it takes precedence over the default. Constructing the model performs local validation only. The intended later workflow requests confirmation from the merchant for merchant entry or from staff for data entry, then submits to the company's create-order API and stores the returned official reference.

## Geographic result example

Using `order` from the example above, record an unresolved outcome without changing the draft:

```python
from datetime import UTC, datetime

from wasel_core.domain import GeoResolution

geo = GeoResolution(
    draft_id=order.draft_id,
    input_fingerprint=GeoResolution.fingerprint_for(order, country_code="LB"),
    status="unresolved",
    locality="Hamra",  # Illustrative conclusion, not an actual resolver call
    reasons=("missing_mapping",),
    evaluated_at=datetime.now(UTC),
)

assert geo.needs_operations_review
assert geo.matches_order(order, country_code="LB")
```

`fingerprint_for` hashes the exact stored original/clarified address text, map URL as represented by the order model, and explicit country context. It does not normalize address spelling or whitespace or extract coordinates. `matches_order` checks draft identity and those inputs. Pass current country context explicitly, including `None` if unknown; do not copy an inferred country from the result as context. Address/context changes invalidate the match; unrelated edits such as parcel count do not. The fingerprint survives JSON round trips and does not prove accuracy or authenticity.

The matching helper does not check company mappings or policy freshness. A future caller must separately compare an available mapping version and account for other routing-policy inputs. Neither this example nor model construction performs an LLM call, lookup, submission, or operations notification.

## Geographic operation record example

Using `order` above, describe supplied synthetic company facts and check an illustrative result.
No geographic reasoning or provider call occurs:

```python
from wasel_core.domain import (
    CompanyGeoArea,
    CompanyGeoAssignment,
    CompanyGeoSnapshot,
    GeoResolutionRequest,
)

company_geography = CompanyGeoSnapshot(
    source_references=("example-company-map",),
    scope_description="Synthetic applicable area definitions for this example order",
    coverage_complete=False,
    areas=(
        CompanyGeoArea(
            reference="example-company-entry",
            name="Example company operational area",
            description="Illustrative definition, not an actual Talabetak mapping",
            aliases=("Hamra",),
            assignments=(
                CompanyGeoAssignment(branch_id="example-branch", route_id="example-route"),
            ),
        ),
    ),
)
geo_request = GeoResolutionRequest(
    order=order, country_context="LB", company_geography=company_geography
)
supplied_geo = GeoResolution(
    draft_id=order.draft_id,
    input_fingerprint=GeoResolution.fingerprint_for(order, country_code="LB"),
    status="resolved",  # Supplied synthetic conclusion, not model output
    locality="Hamra",
    branch_id="example-branch",
    route_id="example-route",
    evidence_references=("example-company-entry",),
    evaluated_at=datetime.now(UTC),
)
assert geo_request.accepts_result(supplied_geo)
```

A future caller would await `resolver.resolve_geography(geo_request)` through the interface and
check `geo_request.accepts_result(result)` before applying the result. Passing this check does not
prove the destination, evidence or company mapping is correct, or authorize order creation.

## WASEL-submitted case example

Using `order` and `geo` above, record supplied confirmation and a known successful submission:

```python
from uuid import uuid4

from wasel_core.domain import OrderCaseFile, OrderConfirmation, OrderSubmission

confirmation = OrderConfirmation(
    confirmed_by=order.created_by,  # Trusted workflow must verify authority
    confirmed_at=datetime.now(UTC),
    order_fingerprint=OrderConfirmation.fingerprint_for(order),
    evidence_reference="message-confirm-17",
)
submission = OrderSubmission(
    status="accepted",  # Supplied example fact, not an actual API call
    submission_reference=uuid4(),  # Future retries reuse this request reference
    submitted_order=order,
    submitted_geo_resolution=geo,
    country_context="LB",
    recorded_at=datetime.now(UTC),
)
case = OrderCaseFile(
    order=order,
    country_context="LB",
    geo_resolution=geo,
    confirmation=confirmation,
    submission=submission,
    company_order_number="example-00042",
)

assert case.draft_id == order.draft_id
assert case.needs_operations_review  # Accepted with unresolved geography
assert OrderCaseFile.model_validate_json(case.model_dump_json()) == case
```

This constructs a record of claimed events; it does not obtain confirmation, send an order, or persist a case. Rejected/failed submissions need a reason and no company number. Pending/unknown records preserve their submitted inputs while the future workflow establishes the outcome. New confirmations and request references for changed orders must be managed by that workflow, not by generating a fresh reference to bypass an uncertain outcome.

## Company-created website case example

This separate example order gets its own draft UUID. Link a company-reported order number without fabricating WASEL submission history:

```python
website_order = CanonicalOrderDraft.model_validate(
    order.model_dump(exclude={"draft_id"}) | {"source_channel": "portal"}
)
website_case = OrderCaseFile(
    order=website_order,
    country_context="LB",
    company_order_number="example-web-00043",
)

assert website_case.confirmation is None
assert website_case.submission is None
assert website_case.submission_status == "not_attempted"
assert website_case.needs_operations_review  # No geographic result supplied yet
```

The integration must establish that the company number belongs to this order before supplying it. A later matching `GeoResolution` can be included in a newly validated case snapshot. Synthetic exact-message and case/journal storage now exist. Real conversation execution, retained field-change history and company creation notifications remain future work.

## Account-context record example

Construct supplied example facts without performing a lookup. A future caller would await `integration.resolve_account_context(request)` through `AccountContextPort`; this example builds the records directly.

```python
from datetime import UTC, datetime

from wasel_core.domain import (
    AccountContext,
    AccountContextRequest,
    AccountContextResult,
    AccountOrderDefaults,
)

request = AccountContextRequest(
    actor_reference="example-company-staff-reference",  # Not a token or password
    source_channel="portal",
    merchant_id="00127",  # Already selected by the company website
)
account_context = AccountContext(
    actor_id="example-staff-42",
    merchant_id="00127",
    merchant_name="Example shop",
    entry_mode="data_entry",
    defaults=AccountOrderDefaults(
        currency="USD",
        currency_source="merchant",
        phone_region="LB",
        phone_region_source="company",
        delivery_country="LB",
        delivery_country_source="company",
    ),
    checked_at=datetime.now(UTC),
)
result = AccountContextResult(status="ready", context=account_context)

assert result.context.merchant_id == request.merchant_id
assert result.context.actor_id != result.context.merchant_id
assert AccountContextResult.model_validate_json(result.model_dump_json()) == result
```

These are synthetic values, not verified company facts. The integration keeps credentials private and supplies resolved defaults with their sources. Constructing a ready record does not prove that login, access checks, settings retrieval, or default resolution occurred. Source references, identity checks, and company constraints remain integration responsibilities.

## Company-validation record example

Using `order` and `geo` from the first two examples, construct an illustrative report. No company
check runs here. A future caller would await `integration.validate_order(request)` through the port.

```python
from wasel_core.domain import (
    CompanyOrderValidationRequest,
    CompanyOrderValidationResult,
    CompanyValidationIssue,
    UnavailableCompanyCheck,
)

validation_context = AccountContext(
    actor_id=order.created_by,
    merchant_id=order.merchant_id,
    merchant_name="Example shop",
    entry_mode=order.entry_mode,
    defaults=AccountOrderDefaults(),
    checked_at=datetime.now(UTC),
)
validation_request = CompanyOrderValidationRequest(
    order=order,
    account_context=validation_context,
    country_context="LB",
    geo_resolution=geo,  # Optional; unresolved geography alone does not block
)
validation_result = CompanyOrderValidationResult(
    draft_id=order.draft_id,
    input_fingerprint=validation_request.fingerprint(),
    evaluated_at=datetime.now(UTC),
    status="incomplete",
    issues=(
        CompanyValidationIssue(
            code="example_parcel_rule",  # Synthetic, not a Talabetak requirement
            message="Example company parcel restriction",
            severity="error",
            fields=("parcel_count",),
        ),
    ),
    unavailable_checks=(
        UnavailableCompanyCheck(
            code="example_required_check",
            message="Example required company check could not run",
            required=True,
        ),
    ),
)

assert validation_result.blocks_submission
assert validation_result.matches_request(validation_request)
assert (
    CompanyOrderValidationResult.model_validate_json(validation_result.model_dump_json())
    == validation_result
)
```

This preserves a detected problem while another check is unavailable. It performs no validation
lookup, retry, correction, confirmation, order creation, or storage. It does not modify the order
or decide how incomplete intake information is retained.

## Company order-creation contract

`CompanyOrderCreationPort.create_order(request)` defines one asynchronous operation for a future
company adapter. `CompanyOrderCreationRequest` requires a complete order, operation-start account
context, matching `OrderConfirmation`, caller-supplied submission UUID, explicit nullable country
context, and optional matching geography. Merchant, actor, entry mode, and confirmer must agree.
Actor IDs and merchant IDs remain different namespaces. Missing or uncertain geography is nonblocking.
These consistency checks do not authenticate anyone, enforce current authority, or prove confirmation.
The future workflow ensures required checks passed; the earlier validation report is not an input.

`CompanyOrderCreationResult` contains an existing `OrderSubmission`, full-request input fingerprint,
optional official company number, optional `CompanyOrderRejectionKind`, and structured issues using
`CompanyValidationIssue`. Returned statuses are `accepted`, `rejected`, `failed`, and `unknown`.
`pending` describes an in-flight call, not a returned result. Only acceptance can and must contain the
official company number. Rejected and failed outcomes require the submission's safe reason.

An `invalid_input` rejection requires blocking error issues with codes, safe messages, and canonical
field names where known. `access_denied` contains no order findings. An unclassified definitive
refusal retains its reason with no kind or issues; adapters must not invent input errors or denial.
Only rejected outcomes carry rejection details. Failed means a technical failure definitely prevented
creation. An uncertain response after possible dispatch, including a timeout or unusable success
response without an official number, must remain unknown rather than claim no creation.

`request.fingerprint()` binds all exact stored inputs, including confirmation/account snapshots and
metadata. `result.matches_request(request)` also checks request reference, exact submitted order and
geography, country context, and outcome time at or after confirmation. JSON comparison preserves
decimal representation. Future callers must check matching before applying a result. This does not
prove external truth, identity, company acceptance, or duplicate prevention. Records are immutable
and reject extra fields. Existing draft, geographic, confirmation, submission, and case schemas are
unchanged. The result's number and submission can populate a newly validated `OrderCaseFile`.

The company owns current permissions and merchant restrictions. The adapter owns authentication,
field/response translation, and preservation of exact translated company parameters. The later
workflow owns creation retries and reconciliation; adapters must not hide repeat create calls or
lookup inside creation. Retries of an unchanged confirmed request reuse its reference and exact inputs.
Corrected newly confirmed requests after definitive rejection use a new reference. Unknown outcomes
require separate company lookup before any potentially duplicate create. The lookup contract below
can later be exposed as an agent tool; real-company lookup execution is unimplemented; a synthetic lookup runs in the simulator. Retry limits/timing and Talabetak's idempotency, correlation,
lookup, and safe retry support remain unverified. Company-owned website creation stays in its own path.

These constructors execute no I/O. Separate synthetic SQLite and simulator implementations are
described below; real adapters, agent tools and intake/recovery workflows remain absent; the Stage 1 live sample evidence is documented separately. Authentication and raw company payloads remain outside these records.

## Company-creation record example

Using `order`, `geo`, `confirmation`, and `validation_context` from earlier examples, construct a
synthetic accepted result. No company operation runs:

```python
from wasel_core.domain import CompanyOrderCreationRequest, CompanyOrderCreationResult

creation_request = CompanyOrderCreationRequest(
    order=order,
    account_context=validation_context,
    confirmation=confirmation,
    submission_reference=uuid4(),
    country_context="LB",
    geo_resolution=geo,
)
creation_result = CompanyOrderCreationResult(
    input_fingerprint=creation_request.fingerprint(),
    submission=OrderSubmission(
        status="accepted",  # Synthetic fact, not a company response
        submission_reference=creation_request.submission_reference,
        submitted_order=creation_request.order,
        submitted_geo_resolution=creation_request.geo_resolution,
        country_context=creation_request.country_context,
        recorded_at=datetime.now(UTC),
    ),
    company_order_number="example-created-00044",
)

assert creation_result.matches_request(creation_request)
created_case = OrderCaseFile(
    order=creation_request.order,
    country_context=creation_request.country_context,
    geo_resolution=creation_request.geo_resolution,
    confirmation=creation_request.confirmation,
    submission=creation_result.submission,
    company_order_number=creation_result.company_order_number,
)
assert created_case.submission_status == "accepted"
assert (
    CompanyOrderCreationResult.model_validate_json(creation_result.model_dump_json())
    == creation_result
)
```

A future caller would await `integration.create_order(creation_request)` through
`CompanyOrderCreationPort`. This example records supplied facts only; it sends and stores nothing.

## Company order-lookup contract

`CompanyOrderLookupPort.lookup_order(request)` defines one asynchronous, read-only operation to
establish the outcome of one specific WASEL creation request. No live lookup adapter exists; the local synthetic adapter is separate.
`CompanyOrderLookupRequest` reuses the original immutable `CompanyOrderCreationRequest` and an
`AccountContext` for the lookup operation. Reuse operation-start context during that operation;
a later operation supplies its own context without changing the original request. The merchant must
match. The company determines the lookup actor's current authorization; these records do not enforce it.

No creation result is required. The accepted future workflow triggers lookup after creation returns
`unknown`, or when resuming an interrupted unfinished submission that may have reached the company
but has no result. A prepared request alone is insufficient. A pending record while the creation call
is still running is not a lookup trigger. Reliable request/attempt retention, triggers and resumption
are future persistence/workflow work, not behavior implemented by these records.

`CompanyOrderLookupResult` contains the submission reference, full lookup-input fingerprint, actual
UTC evaluation time, status, optional official company number and optional safe reason. Statuses are:

- `found`: company evidence establishes a created order for this specific request. Requires its
  usable official number and no failure reason. Similar customer/address/price details are insufficient
  to establish identity; the adapter needs a verified company correlation mechanism.
- `not_created`: definitive company evidence establishes noncreation. Requires a safe explanation
  of that evidence. A negative search alone cannot rule out incomplete coverage, delayed visibility,
  or later completion of the original request. The relevant company guarantees remain unverified.
- `inconclusive`: the available evidence cannot settle creation, including an empty lookup without
  sufficient guarantees or an inability to correlate this request reliably.
- `access_denied`, `temporarily_unavailable`, `invalid_company_data`: distinct failures to perform
  lookup reliably. Denied access discloses no company order details. An unusable claimed match cannot
  become `found` or `not_created`.

Every status except `found` requires a reason and forbids a company order number. Records are
immutable and reject extra fields. Validation checks structure, not safe text or company truth.
`request.fingerprint()` binds the exact original request and lookup context, preserving decimal
strings. `result.matches_request(request)` checks the submission reference, that fingerprint and
evaluation time at or after original confirmation and lookup-context establishment. It does not
prove dispatch, current permission, company correlation, noncreation or duplicate prevention.

Lookup results remain separate from creation results, submissions and cases. The bounded reconciler
uses a matching `found` result and the saved inputs to construct an accepted `OrderSubmission` and
new validated case snapshot, retaining original history separately. A lookup failure does not mean
creation failed, and `not_created` does not invent a rejected or technically failed creation result.
No result automatically authorizes another create.

The adapter owns authentication, translation and interpreting company evidence. Configuration supplies
verified shared rules. The later workflow owns repeated lookup attempts, waits and limits; adapters
may perform company calls needed for one lookup but must not hide polling, repeated-lookup retries
or any create call. This does not change adapter-owned account/validation retries. Retry limits/timing,
unavailable/inconclusive recovery and the suggested operations fallback remain open. Talabetak lookup,
correlation, completeness, visibility, idempotency and safe retry support remain unverified under T007.

A future agent tool can accept a saved submission reference; trusted code obtains the exact request
and operation context before calling the port. The model does not reconstruct confirmed inputs or
receive credentials. The contract itself performs no execution; the bounded reconciler above adds
synthetic lookup/persistence. Agent tools, real authentication, retries, general search and
amendments remain incomplete. Website-created orders without a WASEL
submission stay outside this operation and must not acquire fabricated WASEL history. No LLM-powered
behavior is added, so these contract checks require no LLM calls.

## Company-lookup record example

Using the saved `creation_request` and `validation_context` above, construct an independent
illustrative lookup report. No creation result is an input, and no real uncertain attempt or lookup occurs:

```python
from wasel_core.domain import CompanyOrderLookupRequest, CompanyOrderLookupResult

lookup_request = CompanyOrderLookupRequest(
    creation_request=creation_request,  # Original exact snapshot, not a rebuilt draft
    account_context=validation_context,  # Reused within the same operation
)
lookup_result = CompanyOrderLookupResult(
    submission_reference=creation_request.submission_reference,
    input_fingerprint=lookup_request.fingerprint(),
    evaluated_at=datetime.now(UTC),
    status="inconclusive",
    reason="Synthetic empty lookup; completeness and visibility are unverified",
)

assert lookup_result.matches_request(lookup_request)
assert lookup_result.company_order_number is None
assert (
    CompanyOrderLookupResult.model_validate_json(lookup_result.model_dump_json()) == lookup_result
)
```

A future caller would await `integration.lookup_order(lookup_request)` through
`CompanyOrderLookupPort`. This example sends, retries, changes and stores nothing.

## Complete-case storage record example

Using the illustrative `case` above, construct a supplied save acknowledgment and
replacement request. No storage operation runs:

```python
from wasel_core.domain import (
    OrderCaseKey,
    OrderCaseReplacement,
    OrderCaseWriteResult,
    StoredOrderCase,
)

stored_case = StoredOrderCase(case=case, revision=1)
save_result = OrderCaseWriteResult(
    key=OrderCaseKey.for_case(case),
    input_fingerprint=OrderCaseWriteResult.fingerprint_for_create(case),
    status="saved",  # Synthetic supplied fact, not an actual write
    stored=stored_case,
)
assert save_result.matches_create(case)
replacement = OrderCaseReplacement(case=case, expected_revision=stored_case.revision)
assert replacement.key == save_result.key
assert StoredOrderCase.model_validate_json(stored_case.model_dump_json()) == stored_case
```

A future caller would await the storage port and check matching before consuming a report.
The replacement request alone changes nothing, proves no authority and runs no retry/recovery.

## Synthetic SQLite memory and administration

Use only invented data. Stage 0 commands reject real mode and real-data saving. The dataset label is supplied by the operator; it cannot prove that arbitrary text is synthetic. T001 and real retention durations remain unresolved. Local admin commands require filesystem access; they are not a remote authentication system.

```bash
python -m wasel_runtime --settings examples/simulator.toml config-check
python -m wasel_runtime --settings examples/simulator.toml db-init
python -m wasel_runtime --settings examples/simulator.toml db-upgrade
python -m wasel_runtime --settings examples/simulator.toml history-delete --merchant MERCHANT --conversation CONVERSATION_UUID --actor ADMIN_REFERENCE
python -m wasel_runtime --settings examples/simulator.toml journal-inspect --merchant MERCHANT --reference SUBMISSION_UUID
```

`db-init` explicitly creates a new application database and refuses to overwrite an existing file. Normal opening uses SQLite read/write-existing mode. `db-upgrade` upgrades a recognized application database in a transaction, retaining existing cases. Database identities prevent treating a simulator file as an application file. `SQLiteDatabase(path, dataset="synthetic")` opens the file; `SQLiteCaseStorage(database)` provides the existing async case port. `SQLiteOperationMemory(database)` implements the operation-memory port synchronously for local trusted callers; future async workflows can offload these local operations. The one-second default lock wait is a local bound, not company retry guidance.

Case identity is globally unique, reads/replacements are merchant-scoped, and revisions are compared under a SQLite write transaction. A write and its audit entry commit together. An uncertain commit acknowledgment returns `unknown`; callers must not blindly repeat writes. Stored input is revalidated on load. There is no business-transition or authorization enforcement in storage.

Operation memory retains exact caller-selected messages associated with an open conversation. It does not classify unrelated messages or execute intake. Call `append_message` and use its Boolean receipt result, or use `claim_message` for a body-free receipt path; do not preclaim an ID and then expect `append_message` to store it. Identity scope includes channel, integration, sender and message ID. Receipt claims alone are not exactly-once execution of an external action. Deleting message bodies keeps receipt tombstones, order records and metadata audit entries.

Save `SubmissionJournal` before recording `SubmissionAttempt` events. Original request/translated parameter JSON remain immutable; never supply credentials. Journals preserve claims and inputs, not proof that bytes reached a company. The separate submission workflow above atomically adds dispatch ownership and executes one initial call; these general journal methods alone grant no execution authority. Creation retry and automatic deletion scheduling remain unimplemented; bounded reconciliation is implemented separately above. Individual order deletion and delivery-problem persistence are outside Stage 0.

## Local synthetic company simulator

The simulator implements account lookup, validation, creation and specific-submission lookup through the same existing ports. It is a local development fixture, not Talabetak's API. Fake accounts have no real login credentials. Actor references and permission controls are synthetic claims, not production authentication.

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-init
python -m wasel_runtime --settings examples/simulator.toml sim-scenarios
python -m wasel_runtime --settings examples/simulator.toml sim-serve
```

The server binds only the configured literal loopback address (`127.0.0.1` by default, port 8765). Run these commands in another terminal while it serves:

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-advance --seconds 60
python -m wasel_runtime --settings examples/simulator.toml sim-permissions --actor fixture-merchant-actor --merchants --no-enabled
python -m wasel_runtime --settings examples/simulator.toml sim-permissions --actor fixture-merchant-actor --merchants fixture-merchant --enabled
python -m wasel_runtime --settings examples/simulator.toml sim-reset
```

Reset clears fake company orders/permission overrides/finality and resets simulated time; it changes the `SIM-<namespace>-<sequence>` order-number namespace. It never touches WASEL's application database. Reset is not a way to resolve a real uncertain submission. Both database files are ignored by Git. Accounts/scenarios are startup snapshots; edit the separate JSON resources and restart to load changes. Permission overrides and forward clock changes can be applied while running and survive restart. No browser control page, live-company connector or channel webhook exists. Geographic reasoning is available separately through the Stage 1 tools.

Use `SimulatorHTTPClient("http://127.0.0.1:8765", scenario="normal")` from `wasel_runtime.simulator.client`. Await its existing `resolve_account_context`, `validate_order`, `create_order` and `lookup_order` methods with the corresponding existing domain requests. HTTP paths are `/v1/accounts/resolve`, `/v1/orders/validate`, `/v1/orders/create` and `/v1/orders/lookup`; requests use JSON, and responses explicitly contain `simulated: true` plus `data` or an error with stable `code`/`message`. `/health` reports readiness. Non-loopback origins, proxies and redirects are excluded. Request/response bodies are limited to one MiB; this is a local implementation limit, not a company rule.

Choose profiles from `examples/scenarios.json`: normal, lost reply, delayed visibility, unprotected duplicates, rejection, unavailable/invalid data, definite failure, partial validation and validation errors. `X-Wasel-Scenario` selects a configured profile per HTTP call. A lost-reply profile commits the fake order and actually closes the connection without a result. The client reports `unknown`, never retries creation, and leaves reconciliation to its caller. Empty/hidden/mismatched/multiple lookup results stay inconclusive. Only recorded final synthetic noncreation permits the simulator's `not_created` report; it grants no real retry authority.

In the protected profile identical requests reuse a fake order number; changing the full request under the same reference is rejected. The unprotected profile deliberately allows duplicates. These are alternative fake behaviors, not company guarantees. Lookup and creation have no hidden retries. Only account/validation reads use the caller-configured bounded retry limit (default zero); the configured timeout applies per transport attempt, not as a verified end-to-end workflow budget. When testing failures with an advanced synthetic clock, pass `clock=company.state.now` to a local client so fallback report times use the same test clock.

Extension points: add scenario data without changing transport, add capabilities in separate `wasel_runtime/simulator/` modules, and add a route/client method for a new port. Keep source-backed real-company adapters separate. Large-traffic throughput, PostgreSQL support and production hosting are not tested or implemented.

## Verification and continuous checks

The offline Talabetak candidate baseline adds 96 sanitized operational/negative
cases in `tests/fixtures/talabetak_candidate_baseline.json`. Standard pytest uses
only its 11-area / 14-assignment slice and asserts explicit current expectations
plus contract invariants. Historical `observed_baseline` values stay unchanged;
twelve reviewed cases add `current_baseline`. Desired outcomes remain separate:
a passing suite does not mean all operational targets pass.
From this application directory, run
`uv run --offline python scripts/talabetak_candidate_baseline.py`
to print disaggregated JSON measurements, including historical gaps, resolved
historical gaps, remaining gaps and any unexpected baseline differences.
An explicit `--full-reference PATH` opts into a separately reported local
2,525-area catalog; CI never reads it automatically. Evaluation blocks sockets
and DNS and calls no model/provider. Sources are labelled owner-curated v7 draft
test reference, never verified production authority. Bounded grounding now accepts
`الطرد قابل للكسر` and `السعر النهائي 21$`, and rejects `ممنوع`/`عدم` clips or
positive rewrites of fully cited prohibitions. F2 progresses from 1/2 to 2/2,
F3 from 4/8 to 8/8, and M3 from 1/3 to 2/3. The bounded phone follow-up improves
P2 from 5/10 to 10/10 using five reviewed bare-digit expectations. The bounded
price-context check improves M3 from 2/3 to 3/3: intake blocks a selected price
when another supported merchant price clause conflicts, even without a price
proposal. The report labels SYN-ORD-064 as citation validation plus supplied price
context; its historical citation-only acceptance remains unchanged. A supported
plain-text `تصحيح السعر ...` can supersede earlier context; a model correction
flag alone cannot. Raw evidence and independent valid changes are preserved.
General price-language/correction interpretation and partial/extra routing remain
open. No price is inferred from unrelated numbers; see
[supported forms and guards](docs/intake-grounding.md). No private source workbook is required.
The phone follow-up passes 1,630 offline tests, including 45 new model/intake cases,
Ruff lint/format and all eleven README Python examples. Validation uses no external
network, LLM or Google calls; existing synthetic HTTP tests use local loopback.
The price-context increment passes 1,673 tests, including 43 focused additions
(33 fail against pre-increment code), Ruff lint/format and all eleven examples.
Complete supported corrections with explicit units can repair earlier ambiguous clauses.

On Windows, set `$env:PYTHONUTF8 = "1"` before verification so existing Arabic
fixtures and source files are read as UTF-8. The consolidated checkpoint passes
1,364 offline tests, including 27 intake-to-submission integration cases; eleven
README Python examples and Ruff lint/format checks pass.

The GitHub workflow in `.github/workflows/checks.yml` runs on pushes and pull requests, with read-only repository permissions, Python 3.12/3.13, pinned action revisions, uv 0.11.24 and locked dependencies. It runs lint, formatting, tests, README examples and a package build. It uses invented data and loopback HTTP, with no company, WhatsApp or LLM credentials. Workflow configuration does not prove a successful run; inspect the actual GitHub check result.

```bash
uv sync --locked --all-groups
uv run --no-sync ruff check src tests scripts
uv run --no-sync ruff format --check src tests scripts
uv run --no-sync pytest -q
uv run --no-sync python scripts/check_readme_examples.py
uv build --offline
```

For iCloud checkouts, use the external environment setup described earlier rather than relying on an in-tree environment. Local verification passed 710 tests, eleven README examples, lint/format checks, an offline locked clean install, an sdist/wheel build and imports/tests from the installed wheel. Local socket tests require loopback socket permission. Do not skip these tests and claim HTTP compatibility.

Pass a trusted `actor_reference` when constructing either SQLite storage adapter to attribute storage audit actions. If omitted, the explicit value is `storage:unattributed`; the order creator is not assumed to be the person writing memory. Supplied actor references are audit claims, not authentication. A real deployment still needs verified integrations, permission enforcement, retention/T001 decisions and actual workflow/LLM evaluation.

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
