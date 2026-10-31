# Local geographic routing in intake

Candidate lookups use an existing company area reference and combine its name with
the identified useful address context. The resolver can request one follow-up for an
uncertain uninvestigated candidate before returning an unresolved result; the model
may request additional distinct candidates within existing limits. Traces include
lookup-to-candidate binding and model assessments; source references and company
assignment consistency are checks, not proof of geographic equivalence. An optional
follow-up failure retains an already validated unresolved checkpoint.


The resolver can discard a premature lookup/finish plan appended after an initial
valid clue action. It validates and executes only the clues; subsequent evidence and
company checks run normally. Other malformed or conflicting outputs remain failures.


## Relationship evidence and gate inspection

Background traces include area clue candidate references and the relationship gate
decision. Geographic findings can support a model-proposed same-area or broader
relationship; their existence and citation do not prove the claim. Conflicting or
unsupported clues prevent resolved status. A single cited company area with one
complete applicable assignment can supply missing branch and route in a model's
resolved conclusion. Supported partial unresolved conclusions retain fields. Google
text searches request geographic context and landmark location; source, country,
attribution and existing provider budgets remain enforced. Model output, location
evidence and company-reference coverage can still be insufficient.


`wasel_runtime.routing_reference.RoutingReference` loads the independent JSON
test reference prepared from the supplied routing workbook. The source workbook
is never read or edited by intake. Private reference data is not distributed in
this repository. The local workspace's curation tools retain exclusions, selected
conflict overrides, original source hash and source rows.

`IntakeGeography` composes that reference with the existing geographic resolver,
OpenRouter adapter, Google evidence provider and existing geographic usage ledger.
Importing the module makes no network calls. Startup validates files, settings,
approval and credentials; requests invoke the configured endpoint. Company order
validation remains simulated in the workspace host. No submission runs.

## Test rules

- Require valid positive total order weight in kilograms for every order. Ask
  when missing or invalid; reuse already supplied valid weight.
- For areas with two assignments, positive weight up to and including 10 kg uses
  the normal assignment; above 10 kg uses bulky. The threshold is configurable.
- A sole assignment covers every weight, including the 27 Beirut-group areas
  with no bulky row. Use the legacy Beirut group as the explicit test scope.
- These are owner-approved test assumptions, not verified Talabetak thresholds,
  production boundaries or proof that reference codes are API identifiers.

Service selection belongs to trusted code. The geographic model receives only
address/map/country context and eligible area assignments. It receives neither
weight nor customer name, phone or price. It must still judge whether the address
supports a candidate; being shortlisted is not geographic proof.

## Evidence before completion

The active host lets the conversational model call read-only Google evidence
through `IntakeGeography.lookup_evidence`. Unsearched unresolved source clues now
trigger a required lookup before further generic locating questions; repeated
unchanged context does not force another attempt. It uses the existing ledger, limits and
country/source guards, without an inner reasoning call. Actual findings are
presented as candidate information; selection requires current merchant evidence
and an exact prior presentation. Selection never advances completion or approval.
Complete-order routing remains a separate operation after explicit completion.
The older partial-address assessor remains optional for other callers.
See [tools and limits](address-assessment.md).

## Inspecting background geographic runs

When the local synthetic playground enables tracing, the resolver sends bounded
per-evaluation events to an optional in-memory inspection callback. The host binds
those events to the confirmed order and exposes the actual model actions, company
candidates, Google response shape and lookup outcomes, and the final result. It
shows validated Google summaries during the active session with their source links.
The explicit conversation export keeps trace metadata and source references, but
omits Google finding content. No raw provider payload, prompt, credentials or raw
model response is added to routine diagnostics. Traces cannot be reconstructed
for earlier runs or after process restart. Trace-sink failures do not change routing.

## Source-bound clues and Google context

For background orders, the model proposes exact excerpts from the original or
clarified address, classifying area, street, landmark or other details. Code checks
source membership, searches area clues individually and keeps candidates bounded.
The Google text query joins the selected geographic excerpts; classified other
details are omitted, and common floor expressions are rejected from geographic
excerpts. This is not a guarantee against omitted clues or every floor spelling.
The full saved address remains unchanged. A specific clue that is unsupported or
introduces a new candidate triggers bounded geographic evidence; if a broad
assignment still ignores it, code returns unresolved. Exact and fuzzy candidates
are evidence for consideration, not proof of destination. Google sources must pass
identity, country and attribution checks and cannot invent company assignments.

## Background evidence-assisted re-search

In the confirmed-order background composition, the resolver may request Google
when candidates are missing or a more-specific place is unexplained. Returned,
validated finding text is used to search the same local reference again; initial
candidates remain available. Each search is bounded by the configured candidate
limit and existing geographic lookup limits. Only eligible assignments from the
reference can be used. The expanded snapshot accompanies the result through checking
and durable review, so a newly found route remains subject to the same validation.
Google text and candidate matches do not prove the intended destination. Model
selection is not deterministic; a failed or ambiguous lookup can leave the order
unresolved. Successful live evidence-to-new-area retrieval is not yet verified.

## Candidate retrieval and freshness

The local loader validates partial coverage, counts, source references and service
uniqueness. It retrieves up to eight area candidates using normalized bilingual
names, optional written articles and bounded spelling similarity. It does not
load the complete catalogue into the model. Area labels are not verified polygons
or boundaries. Landmark-only, map-only and unfamiliar transliterated addresses
can miss applicable candidates. No match cannot establish outside coverage.

Snapshots bind reference contents and test policy to a mapping version, preserve
source-row references and expose only the selected service per area. Checking
also binds the entire order, including weight. Weight/address edits require new
checks, a new summary and new confirmation; invalid weight cannot reuse approval.
Geographic uncertainty, missing mapping, provider failure and exhausted limits
remain nonblocking operations-review results under the existing checker contract.
Destination-detail questions remain the intake's separate responsibility.

## Local configuration

The active intake, reply, semantic audit and geographic flows use
`openai/gpt-6-luna` through the fixed `azure` route. Geographic endpoint settings
select `max_completion_tokens` and reasoning effort `none`. Historical
`geography-live.toml` screening candidates and reports are preserved; they are
not the active routing-intake configuration. No Gemini fallback is selected.


Use `examples/routing-intake.toml`. Paths resolve relative to that file. It points
to the ignored local JSON and active `geography-luna.toml`; the latter retains
the original US$10 ledger. The example records the owner's report of Talabetak's
external-processing approval dated 2026-10-29. This does not settle customer-data
retention. Use invented customer inputs only. A missing reference, approval or
credential stops startup; there is no silent simulated geographic fallback.

From the parent workspace, with its existing environment:

```bash
uv run --project WASEL python experiments/intake-playground/server.py --live --routing-settings WASEL/examples/routing-intake.toml --port 8779
```

The host retains its separate US$2 intake ledger and six model HTTP starts per
merchant turn, including geographic retries and semantic repair/backup. The last
slot is reserved for a model reply when needed; code-owned collection replies
make no final model call. Geographic time/evidence/usage ceilings
also apply. Manual rechecking can make paid geographic calls under those limits;
it is a separate operation, not another six-call merchant turn. Existing supplied
mode remains available without `--routing-settings`.

The inspector distinguishes actual geography from simulated company checks,
shows current results and safe diagnostics, and renders returned Google Maps
source/attribution links when used. Prior result sources are hidden after edits.
Diagnostics persist no address, prompt or source content. Browser exports are an
explicit local action and can include reference candidates and source links.

Offline tests cover boundary weights, sole assignments, bilingual retrieval,
invalid/stale contexts, provider failures and parent request limits. Bounded live
probes on preserved development inputs establish wiring only. Full geographic
acceptance, broad language quality, verified production mappings, company API
integration, actual customer retention and channel delivery remain incomplete.
