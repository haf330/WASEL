# Single-order intake into checked review

This increment connects one transient WhatsApp-shaped order conversation to
`OrderChecker` and the existing `OrderReviewer`. It does not connect WhatsApp,
authenticate a sender, or establish company API support. An optional submitter
now connects confirmed intake to the existing company-creation coordinator.
The local host uses invented customer data, simulated company checks and
recording messaging. Its explicit routing mode connects actual geographic
reasoning to a local company-derived test reference; default mode still supplies
geographic results. See [routing setup](routing-intake.md).

## Application components

- `wasel_core.intake.state.Intake(account, require_weight=False, geography_context=None)` owns accepted partial details,
  source references, completion/cancellation, validation and unresolved holds.
  Account identity and defaults are supplied by trusted code, never the model.
  No currency, phone-region or delivery-country default is hardcoded here.
  `require_weight` remains a compatibility no-op; exact kilograms are optional.
  The local host injects the trusted reference callback in routing mode.
  `required_fields` is exposed in snapshots. The draft keeps optional positive
  `weight_kg` and explicit `parcel_service=normal|bulky_heavy|unknown`.
  Category absence means unclassified, never normal. It alone does not hold
  readiness; supplied invalid/conflicting facts still use the existing holds.
- `Proposal` and `TOOL` define one `propose_order_changes` operation. It reports
  details/corrections, issues/resolutions, intent, address adequacy and review
  interpretation together. The code validates source membership and permitted
  fields. Bounded price/fragility attribution and instruction-negation checks now
  refuse mismatches and hold ambiguity; broader interpretation remains unverified.
  See [supported forms, exact provenance and failure behavior](intake-grounding.md).
- `SingleOrderConversation(intake, checker, reviewer, recipient, conversation_id, semantic_reviewer=..., repair=...)`
  audits completed intake and every later reply after a summary exists, then
  invokes the checker and existing full-summary review when permitted. An optional
  `submitter=OrderSubmitter(...)` advances trusted confirmation to
  the existing one-attempt workflow. A submitter or background handler requires a durable
  `history_store=SQLiteOrderHistory(database)` before handoff; omitting them preserves
  review-only behavior. See [retained confirmation history](order-history.md).
- `instructions.md` is the runtime instruction source loaded by the local model
  host. No separate intent classifier or readiness tool exists.
- `TransientOrderReviews` implements the existing review-store protocol in process
  memory for invented-data development, with scoped reads, immutable copies and
  atomic expected-revision replacement. It provides no durability or restart
  recovery. The existing SQLite review adapter is unchanged.

## Host responsibilities and call sequence

The host establishes authorized actor/merchant context, recipient and conversation
identity. It must serialize turns for a conversation and allocate unique merchant
message IDs. Those are integration responsibilities, not authentication performed
by these classes. The local harness enforces serialization with its request lock.

1. Call `turn = conversation.begin_turn(message_id, text)` before model inference.
   This appends the message and gates previous ready/confirmation evidence.
   A trusted channel may supply timezone-aware `occurred_at`; omission records
   local receipt time. Confirmation uses that captured event time, not inference
   completion time. An event older than the summary cannot approve it.
2. Provide `conversation.snapshot()` and the full visible conversation to the model.
   The local host offers a read-only geographic lookup and the proposal tool in a
   bounded planning loop. Code validates a proposal before applying it once.
   Semantic review still runs when required; all normal replies use the model.
3. Validate the returned `Proposal`, then
   `await conversation.apply(proposal, turn=turn)`. A stale/already applied turn
   is refused. Independent valid details are retained; invalid explicit
   corrections hold the field even when an earlier valid value remains.
4. Display the exact `review.summary.text` when present. The local host also puts
   that full summary in the visible transcript. Send reports and model output do
   not prove a human viewed it. A real channel needs actual trusted provenance.
5. Generate the natural reply from the actual accepted outcome, including
   `saved_changes`, missing fields and issues. The legacy `collection_reply`
   helper remains available but is not used by the active host. Mark
   `intake.address_challenged = True` only after returning an address clarification
   opportunity; the marker does not prove semantic quality.
6. On interpretation failure/cancellation call `conversation.fail_turn()`; failed
   coordinator execution also gates itself. Prepared/unknown summary sends and
   historical approval remain recorded while their use is gated; interpretation
   failure does not authorize an automatic resend. Never infer that no partial changes
   occurred. A failure of only the final natural reply does not undo an already
   applied proposal. Handle programmer/cancellation errors visibly; no automatic
   retry, resend or background recovery is supplied.
7. Read confirmation only through `conversation.confirmation_evidence()`, which
   requires ready intake and the existing current-check/approval gates.

## Optional automatic submission and merchant outcome

Configure the reviewer with `SQLiteOrderReviews(database)` and the submitter with
`SQLiteSubmissions(database)` using the **same** synthetic schema-v5 database.
Pass that submitter to `SingleOrderConversation(..., submitter=submitter)`.
The transient development review store remains appropriate only without submission;
there is no copying of transient reviews or second confirmation implementation.
Complete reviews persist in the existing table; incomplete intake/transcripts do not
become durable. Real-data storage stays disabled under the existing T001 boundary.

After a proposal establishes the full conversation-level confirmed state, `apply`
calls `confirmation_evidence()`, then `await submitter.submit(key)` without another
merchant command. Current-check, partial-input, pending interpretation/semantic and
correction holds remain required. SQLite owns the atomic claim and no-resend rules.
Beginning submission closes this intake to further turns; later instructions and
amendments remain outside this workflow. A submission exception is visible and
leaves this conversation closed for verification; it never authorizes replay.

`submission_reply(outcome, language="en" | "ar")` is pure formatting for
`SubmissionOutcome` or `ReconciliationOutcome`. Acceptance/found reports the official
number. Rejection includes the supplied safe company reasons. Other outcomes report
failure or outstanding verification without inventing a number. Authoritative
`not_created` is distinct from a negative/inconclusive search. Unconfirmed local
persistence and a found-result case revision conflict are disclosed separately from
the company evidence; they do not erase an observed official number.

`await conversation.report(outcome, language="en")` sends through the reviewer's
existing `MessagingPort` to this conversation's recipient. Automatic submission uses
the accepted proposal's response language. Reconciliation remains an explicit existing
operation; its returned outcome can be passed to `report`. Reporting never submits.
Each exact outcome is attempted once in this conversation instance, including when
sending fails, raises, or returns an unknown/mismatched acknowledgment. Send reports
are validated for message binding and do not prove delivery. This small seam adds no
durable reply outbox: channel deduplication/receipts across restart remain the host's
responsibility, and restart does not automatically report or resubmit.

The `review.submission_status` snapshot reports the returned execution status, or
`unfinished` while a submission is unresolved. `company_creation_attempted` becomes
unknown (`null`) once submission starts: entering the coordinator alone cannot prove
that an external call happened.

The focused `tests/integration/test_intake_submission.py` exercises invented merchant
messages, exact-source proposals, actual checking/review, SQLite confirmation/claim,
synthetic company creation, the official-number reply, and no-resend boundaries.
Scripted semantic verdicts establish wiring, not LLM extraction accuracy or real
WhatsApp/company delivery. The local preview host remains review-only unless its
composition explicitly supplies a submitter.

## Geographic understanding during collection

The active host uses model-selected read-only Google evidence, source-bound place
selection and a model-written reply. A selected prior finding can supply a map
link without the merchant typing its URL. Unsearched unresolved locating clues
require an evidence step before the final proposal. Luna forms the query; the host
does not infer a destination from the search. Unchanged attempts are reused for
this handoff, and exhausted planning fails visibly without an extra call.
Current merchant evidence and the exact prior presentation are required to select
a finding. The model must not treat a question as selection; the source/presentation
guard cannot prove affirmative meaning. Selection
cannot finish an order or approve its summary. Legacy optional `address_assessor`
and typed dialogue fields remain compatible but are not active host dependencies.
See [tools, limits and failure boundaries](address-assessment.md).

## Behavior and refusal boundaries

Input remains partial until required details are valid, blocking interpretations
are resolved and the merchant has naturally indicated completion. Silence is
not completion. Answers to requested missing/invalid details preserve completion;
explicitly resuming entry revokes it. Invalid corrections cannot silently fall
back to an older value. Original address text is preserved; fuller/corrected
address text belongs in `clarified_address`.

Question a destination too broad to identify the intended place, such as the
owner's `Beirut` example. A city/town/area plus useful landmark, street, building
or directions can be adequate for attempted checking. This is not evidence of
existence, deliverability or company acceptance. An explicit statement that no
more detail is available after questioning can proceed with unresolved-address
review; silence and arbitrary retry counts do not grant this fallback.

Successful acknowledgements retain the order revision/timestamp, accepted
provenance, exact checking request, summary and existing approval. Their proposals
still appear in the trace. Actual details, issues or completion changes advance
order state and invalidate review. Processing-pending is a separate temporary gate.

Natural approval uses `review_decision="approve"`, the current summary's
`message_reference`, and evidence quoting the current merchant message. Code
supplies actor/conversation identity and correlates the exact stored summary.
A completion turn cannot approve the summary it generates. Wrong/old references,
blocking checks, missing details or a mixed correction/approval cannot approve.
An uncertain interpretation asks a clarification; no exact phrase is required.
Repeated approval of an unchanged confirmed order retains the original evidence.

A correction request without specified changes holds review and asks what must
change. A supplied correction can resume review without a second completion.
An explicit restoration of prior details can use evidenced `finished`, causing
new presentation and subsequent approval. Company creation never runs, even after
merchant confirmation. Submission/recovery is a later increment.

## Read-only semantic review

`semantic.py` defines `AuditField`, `AuditReport`, `audit_request` and portable
`audit_schema`. The host injects an async `semantic_reviewer(request)` callback
and optional async `repair(request, report)` returning the existing `Proposal`.
A missing reviewer is a local error, not an implicit review bypass.
`semantic_instructions.md` is packaged runtime text; the reviewer has no tools.

Requests include the full ordered conversation, candidate/default provenance,
all proposal/results and business-state history, prior structured checks/review
and semantic findings. Repeated canonical/debug snapshots are not recursively
duplicated; original conversation and evidence are never silently shortened.
The result must match the exact input fingerprint, cover all business fields and
intent/address/approval judgments, and cite real source excerpts where applicable.
These guards validate correlation and traceability, not semantic truth.

Audit before a new summary or confirmation, including later apparent approvals
and no-op replies. A newer input defeats an in-flight result. Findings hold the
conversation and invalidate prior approval; intake may make one evidence-backed
repair and re-review, or ask the merchant. A later pass/omission alone cannot
erase an earlier finding without an explicit supported correction/resolution.
Unchanged acknowledgements do not churn business revision/timestamps.

The host owns one shared backup attempt per turn for timeout/service/unusable
review output. It raises `ReviewUnavailable` only after bounded technical failure.
That permits normal summary/merchant confirmation under all existing code guards
when no semantic finding remains. Preserve the unavailable outcome internally,
linked to input, checking request and exact summary; never fabricate a passed
review. Review mechanics stay out of merchant replies. Credential, budget and
full-context guards stop processing, without fallback or silent truncation.
A technical outage cannot erase a finding or waive company/blocking/input checks.
Company submission remains governed by the existing durable submission coordinator;
local confirmation grants no retry or recovery authority.

The workspace host exposes configurable primary/backup model and route flags,
with current Gemini primary and provisional GPT-6 Luna/Azure backup. It verifies
public endpoint parameters, ZDR listing, prices and returned model/provider, then
enforces fixed routing, data_collection=deny and zdr=true per request. Reviewer
requests use structured outputs without tools. Different model reasoning/token
parameters are mapped from metadata; output remains capped at 2,400 tokens.
Six calls maximum (three normally): proposal, review, optional repair/re-review,
one shared backup and final reply. US$0.36 reservation headroom is required under
the unchanged separate US$2 ceiling; every call remains ledger-accounted. The
configured HTTP timeout is 35 seconds; it is a transport timeout, not an external
service latency guarantee. Model selection is experimental and replaceable.

## Verification

The semantic addition has 15 application regressions (40 connected intake tests
including the earlier 25), and the workspace host has 9 scripted boundary tests.
They cover findings, repair bounds, failures, exact/stale binding, source/field
coverage, explicit backend configuration, no-op stability and fixed-route schema
requests. Scripted verdicts are contract tests, not language accuracy.

Real reviewers were exercised on preserved c06/r06 reference controls: unchanged
reference, mismatched price and clipped fragility negation. Gemini and provisional
GPT-6 Luna/Azure each passed those three narrow controls. Connected owner-wording
primary approval, acknowledgement and city-only probes also passed. A connected
GPT backup approval probe passed with a scripted primary-review outage; this does
not demonstrate an actual provider outage. These use
existing sanitized fixtures/owner wording, not newly authored merchant data, and
do not establish broad Arabic/English/Arabizi performance. Cohere was tested and
failed to finish within the output cap; it is not the selected working backup.

Historical initial integration verification follows; it predates semantic review.

From the application repository with the README environment:

```bash
uv run pytest tests/integration/test_single_order_intake.py -q
uv run ruff check src/wasel_core/intake src/wasel_core/memory/transient_reviews.py tests/integration/test_single_order_intake.py
```

25 connected tests cover automatic checks/summary, ordinary approval proposals,
no-op stability, mixed/invalid corrections, fresh-summary binding, blocking checks,
failed/pending interpretation, interruption, current evidence, stale turns, missing
input, supplied defaults and memory-store isolation/revisions. Existing workspace
checks add 51 assertions on partial updates, address fallback and cost bookkeeping.

Actual selected-model tests used the owner's `proceed`, `perfect` and `Beirut`:
three proposal/reply pairs, six successful calls, US$0.02953950 reported new usage.
The first two use an existing invented complete fixture to isolate approval and
acknowledgement behavior; they do not test extraction of a whole conversation.
The third checks city-only intake and a returned clarification opportunity.
No transcript was written. This is wiring evidence, not held-out multilingual
accuracy or live delivery/company evidence. No geographic evaluation ran.

Real-data permission and incomplete-input retention under T001 remain unresolved.
The local host keeps transcripts/partial inputs in process memory and exports
only on explicit request; cost metadata is separate. These classes do not decide
retention periods. No batches, spreadsheets, account lookup, company creation,
recovery, deployment or channel adapter was added.

The selected-model portable tool schema currently exposes text values only. Typed
state proposals support nullable optional values, but conversational optional-field
deletion is not exposed yet. Do not describe that path as implemented or tested.

Decoder follow-up: strict proposal scalar types reject float-valued tool arguments,
including integral `1.0`, before an integer coercion can bypass exact-amount
validation. Three regressions for price, weight and parcel count fail before the
fix and pass afterward. This does not verify source-to-normalized semantic
equivalence or merchant decimal-scale derivation. The subsequent bounded
[grounding increment](intake-grounding.md) closes c06/r06 for its documented forms,
retains the first cited price scale and holds unsupported or ambiguous evidence.
Broader language acceptance remains open. Neither deterministic fix establishes
extractor accuracy or requires a new model call or prompt change.
