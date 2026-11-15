# Geographic understanding during collection

The active local host gives the conversational model two tools: `lookup_address`
for read-only geographic evidence and `propose_order_changes` for source-evidenced
state changes. The model reads the visible conversation, decides whether a lookup
is needed, interprets questions and references, and writes the natural reply from
the actual accepted result. Code validates sources, values, country, presentation
binding, completion and approval. Model-written wording is not proof of a mutation
or of geographic accuracy; inspect `saved_changes` and current state.

`AddressLookup` accepts a necessary place query or a known map link with merchant
source excerpts. Trusted account context supplies the country. It cannot edit the
order, country or route. `IntakeGeography.lookup_evidence` uses the existing Google
provider, geographic ledger, deadline, evidence limits and source-country checks,
without an inner reasoning-model call. Its input excludes identity, phone, price,
weight and company assignments. Selecting relevant query text remains a model
responsibility; quoted source evidence alone does not prove relevance.

The host displays actual finding labels and map links, records their presentation
ID and exposes them to the model. The model must keep a place question separate from destination selection.
A positive reference can select a known finding only from a presentation visible
before that merchant message, with its matching ID, map link and current merchant
evidence. A lookup returned during the same turn cannot be affirmed retroactively.
The guard validates provenance, not affirmative meaning. A real probe selected a
place from a question, so this behavioral requirement is not reliably satisfied.
Selection stores the supported map link and provenance; it never finishes the
order or approves a summary. Repeated identification of the same selection does
not add address text. A later address change clears selected-place metadata.

Before another generic locating request, the host now requires an evidence attempt
when the current or proposed address needs detail, source clues exist, and no
supported place is selected. It checks the proposal on isolated state first.
If this locating context has no recorded attempt and no lookup ran this turn, the
host returns an unapplied handoff and forces `lookup_address` as the next tool.
Luna forms the necessary query from merchant context. Code neither invents a
query nor selects a result. The final proposal follows the returned evidence.

This uses the existing three planning steps: proposal, required lookup, final
proposal. It adds no step or transport retry. If prior correction used the space
needed for lookup plus final proposal, the turn fails visibly before application.
Shared six-start and all geographic/provider/context limits remain. A changed
country, address/map or distinct locating observation allows a new forced attempt;
unrelated order changes or repeated identical source wording do not. Empty or
unavailable evidence records an attempt, so unchanged context does not trigger an
automatic retry. An explicitly model-chosen later lookup is still possible.
Cancellation and already selected supported places do not trigger this handoff.

The bounded host plans at most three model steps, with at most two lookups. One
local proposal-validation correction may use a remaining planning step, without
another lookup. Structural failures stop before application. Exhausted field
source failures retain existing per-field holds and independent valid facts. All
reasoning, semantic review, repair and final reply share the existing six-model-
HTTP-start ceiling. A geographic model guard preserves the final reply slot.
Transport retry policy, output/time limits and original usage ledgers are unchanged.
Only `changes` is mandatory in the active proposal; unchanged metadata is omitted.
Hidden legacy dialogue fields are not accepted by the active decoder. Identical
complete validated proposal copies dispatch once; conflicting or malformed copies
fail. Conditional source requirements identify the missing evidence field.

Planning and replies receive the full visible conversation plus current state.
Their state projection keeps current semantic status, latest audit and evidence
for outstanding findings. Semantic review receives the full conversation, the current order,
a change history (each revision's changed values with evidence, not state copies), the latest
review and outstanding findings (2026-11-16); the intake instructions are no longer resent.
Replies receive the actual settled result.
Duplicate planning exchanges, nested repair snapshots and derived canonical-order /
company-check request payloads are excluded from this reply projection. Accepted
details, provenance, missing fields, issues, review and summary remain. The 48 KB
request ceiling still fails visibly; no merchant message is silently truncated.

Explicit merchant completion and all required facts still gate semantic review,
complete-order geographic routing, simulated company checking and the full summary.
Later approval must bind that exact prior summary. The preview has no submitter.
Unavailable Google evidence is not proof of an invalid address or noncoverage.

The optional `AddressAssessor.assess_address` port and older typed dialogue fields
remain available for existing callers. The active host no longer injects that
sidecar or calls fixed `collection_reply` templates. Its partial-assessment contract
remains separate from complete-order routing; legacy fixtures are compatibility
checks, not evidence of active model understanding.

The latest authorized seven-turn live probe **fails**: initial address omitted,
a question caused selection, and completion/approval exceeded the unchanged context
limit (57,110 / 66,274 bytes). Earlier focused runs correctly handled questions,
selection and repeated references, and one reached a full summary; none establishes
a passing full flow. Natural wording also incorrectly asked for extra address
detail or acknowledged unchanged fields as newly saved. These are unresolved
implementation/evaluation gaps, not company-policy blockers. Do not treat this
experimental wiring as a reliable intake release.

Offline checks establish boundaries and bounded real replays exercise contextual
questions/references. Broad language accuracy, production reference authority,
real customer retention, live channels and company integration remain incomplete.
See the workspace increment record for passing and failed live probes.
