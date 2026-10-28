# Single-order intake into checked review

This increment connects one transient WhatsApp-shaped order conversation to
`OrderChecker` and the existing `OrderReviewer`. It does not connect WhatsApp,
authenticate a sender, create a company order, or establish company API support.
The local host uses invented data, supplied geography/company results and
recording messaging. No geographic reasoning is run by that host.

## Application components

- `wasel_core.intake.state.Intake(account)` owns accepted partial details,
  source references, completion/cancellation, validation and unresolved holds.
  Account identity and defaults are supplied by trusted code, never the model.
  No currency, phone-region or delivery-country default is hardcoded here.
- `Proposal` and `TOOL` define one `propose_order_changes` operation. It reports
  details/corrections, issues/resolutions, intent, address adequacy and review
  interpretation together. The code validates source membership and permitted
  fields; quoted source evidence proves traceability, not correct interpretation.
- `SingleOrderConversation(intake, checker, reviewer, recipient, conversation_id)`
  invokes the injected checker automatically when intake is ready, then the
  existing full-summary review. It never has a creation dependency.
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
2. Provide `conversation.snapshot()` and the visible conversation to the model,
   with the runtime instructions and single proposal schema. The local host uses
   one forced proposal call and one subsequent natural-reply call.
3. Validate the returned `Proposal`, then
   `await conversation.apply(proposal, turn=turn)`. A stale/already applied turn
   is refused. Independent valid details are retained; invalid explicit
   corrections hold the field even when an earlier valid value remains.
4. Display the exact `review.summary.text` when present. The local host also puts
   that full summary in the visible transcript. Send reports and model output do
   not prove a human viewed it. A real channel needs actual trusted provenance.
5. Provide actual results to the model for its natural reply. Mark
   `intake.address_challenged = True` only after the host actually returns an
   address clarification opportunity. This marker alone does not prove the
   wording was a sufficient question.
6. On interpretation failure/cancellation call `conversation.fail_turn()`; failed
   coordinator execution also gates itself. Prepared/unknown summary sends and
   historical approval remain recorded while their use is gated; interpretation
   failure does not authorize an automatic resend. Never infer that no partial changes
   occurred. A failure of only the final natural reply does not undo an already
   applied proposal. Handle programmer/cancellation errors visibly; no automatic
   retry, resend or background recovery is supplied.
7. Read confirmation only through `conversation.confirmation_evidence()`, which
   requires ready intake and the existing current-check/approval gates.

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

## Verification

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
equivalence or merchant decimal-scale derivation; those remain broader intake
acceptance gaps. No new model call or prompt change is needed for this parser fix.
