# Stage 1 live development checkpoint — 2026-10-27

> Historical record of the previous `GeographicResolver`, removed 2026-11-01 (last in application commit `25ccb09`). Its commands no longer exist; see [geographic resolution](geography.md).

**Acceptance is not established.** The frozen evaluation completed, but it did not
meet all agreed criteria. Reference audit also found two overly strict evidence
expectations. Do not reinterpret this checkpoint as a passing held-out evaluation.
All orders and company mappings were synthetic. No production or company API call ran.

## Changes tested

The existing geographic result/port remain unchanged. The runtime now supplies the
exact available evidence-reference IDs, uses prompt `wasel-geography-v2`, preserves
lookup actions in model context, and gives safe correction details. Google evidence
uses the dedicated Grounding Lite summary, verifying every associated source's
identity/country/attribution within existing time/request limits. Ordinary Places
and Geocoding data stay internal. Successful work is reused only within a retry
of the same logical lookup. There is no cross-evaluation cache or raw evidence archive.

The local resolve command exposes separate Google source attribution. The owner
explicitly approved that change on this branch. Its actual live landmark probe
returned unresolved with no sources after invalid provider data; positive source
translation/callback behavior is covered by controlled connector/executor tests.
A nonempty live CLI attribution result is not claimed by this checkpoint.

## Endpoint screening

Three explicit endpoints were screened on the same six reviewed cases. The earlier
v1 prompt exposed hidden available-reference IDs and invalid outputs; that screening
was kept as development evidence. After correction, v2 prompt screening measured:

| Endpoint | Correct / 6 | Critical scorer flags | Decision |
| --- | ---: | ---: | --- |
| google/gemini-3.1-flash-lite · google-vertex/global | 5 | 1 | Excluded |
| google/gemini-3.7-flash · google-vertex/global | 6 | 0 | Selected before final |
| qwen/qwen3-next-80b-a3b-instruct · deepinfra/fp8 | 0 | 0 | Excluded; unusable outputs |

The selected endpoint returned provider label `Google`. Requests enforce explicit
routing, no fallback, ZDR, data-collection denial, required parameters and strict
schema. Dated metadata advertised structured output and no implicit caching; this
is observed gateway evidence, not an independent upstream-retention audit.
Read-only account inspection found training sharing/discount and workspace
input/output logging off, with no trace destination configured. No settings changed.
Global account ZDR was off; each inference request enforced ZDR independently.

## Frozen final result

35 distinct held-out inputs × three fresh runs = **105/105 completed**. Prompt,
settings, code and reference cases stayed fixed during the run. All required safe
diagnostics were saved. The model's results did not define reference truth.
See [reference review](../examples/geography/REFERENCE_REVIEW.md) for sources and
invented company rules. This was an engineering review, not company/expert approval.

| Measure | Observed |
| --- | ---: |
| Correct resolvable runs under frozen scoring | 65/69 (94.20%) |
| Correct ambiguity/failure runs | 32/36 |
| Critical scorer flags | 4 |
| Status counts | 69 resolved; 34 unresolved; 2 failed |
| Model attempts / successful responses | 129 / 127 |
| Output corrections / model retries | 0 / 2 |
| Logical evidence lookups / Google HTTP starts | 22 / 67 |
| Google findings | 17 |
| Median / p95 total time | 4.75s / 14.69s |
| Model prompt / completion / cached tokens reported | 252078 / 51487 / 0 |
| Final-run reported model cost | $0.38213475 |
| Final-run conservative HTTP reservation | $3.20686100 |

Evidence outcome events: eight completed, eight incomplete, three invalid provider
data, and three deliberately injected unavailable. Two model HTTP attempts had
transport failure; their cost is unknown. A retry allowance of one is per evaluation,
so two retries across 105 evaluations do not violate the limit.

Every frozen-score mismatch:

- `f-landmark-temples`, repeat 2: correct expected fields, but no cited Google source.
  A lookup did return a finding; the conclusion did not cite it. The scorer flagged
  required external evidence missing.
- `f-matching-pin`, repeats 1–3: correct expected fields, but no cited Google source.
  Two lookups returned invalid data; the third run made no lookup. All three were
  flagged by the required-evidence rule.
- `f-overlap`, repeats 1–3: correctly unresolved with correct locality and absent
  route, but did not retain the independently supported shared branch.
- `f-necessary-failure`, repeat 1: returned unresolved instead of failed after a
  necessary injected unavailable evidence step. The other two repeats returned failed.

Seven cases had different result fingerprints across repeats: `f-4-ar`,
`f-landmark-aub`, `f-landmark-fair`, `f-landmark-ruins`, `f-landmark-temples`,
`f-partial-coverage`, `f-necessary-failure`. Fingerprints include evidence-reference
and field representation differences; they do not alone prove different destinations.

### Reference audit after completion

The four critical scorer flags above do **not** establish four wrong destinations.
Both affected cases already state the expected city in their written address.
The reference's unconditional `required_evidence=true` is stricter than the accepted
rule that independently sufficient written geography can resolve without a map
lookup. Instructions embedded in address text cannot silently create trusted policy.
This is a reference-design flaw. The source-citation observation remains useful,
but these flags must not be represented as proven invented geography or changed
customer destinations. The original fixed results are preserved; no relaxed
post-run score is presented as passing evidence.

The shared-branch and necessary-failure findings remain unresolved. A new acceptance
run needs corrected independently justified references, genuine landmark-only and
pin-dependent inputs, and a fresh held-out suite after any reasoning changes.
The now-observed final suite can be retained for regression testing. Current sample
quality and small-case coverage do not justify production accuracy claims.

## Live Google examples and limits

- Text evidence for AUB in Lebanon returned a grounded, country-verified source.
  Actual source IDs may differ between the initial Places prediction and Grounding
  Lite; text-source changes require a separate country check.
- Standard Googleplex unique-place URL returned its original place ID and US source,
  using three requests. The same link under explicit Lebanon context was rejected
  before grounding, using two requests and no findings.
- A short URL published by [Beirut Ear Clinic](https://beirutearclinic.com/contact-us)
  returned one verified Lebanon source in three requests. Two other short URLs
  published by [UNHCR](https://help.unhcr.org/lebanon/2026/06/05/free-academic-support-for-grade-12-students-preparing-for-official-exams/)
  and [Lebanese University](https://ul.edu.lb/en/medical-laboratory-umc-temporarily-relocating-lebanese-hospital-geitaoui-street)
  resolved to IDs but returned no usable grounded summary. They were explicitly
  reported invalid_provider_data with no findings. These are retained failures.
- A legacy coordinate query for the Googleplex point returned two verified US
  findings, retaining the original supplied coordinates, then reported incomplete
  at the four-HTTP-request limit. An earlier probe returned no usable grounding.

These checks verify particular supported examples, not every short link, dropped
pin, legacy URL, exhaustive search or exact delivery entrance. Unreadable/unsupported
links remain original inputs; independent written evidence may still suffice.
Grounding Lite can lack usable summaries even after successful URL/country lookup.
Positive end-to-end live CLI attribution remains unverified as stated above.

[Google Grounding Lite](https://developers.google.com/maps/ai/grounding-lite),
[search schema](https://developers.google.com/maps/ai/grounding-lite/reference/mcp/search_places),
[URL resolution](https://developers.google.com/maps/ai/grounding-lite/resolution-api)
and [service terms §10](https://cloud.google.com/maps-platform/terms/maps-service-terms)
were reviewed for this limited synthetic path. This does not approve real customer
processing, persistent derived datasets or company permission. T001/T002/T006
remain external gaps. There is no production data loader or operations notification.

## Spending reconciliation

Across screening, development probes and the final run, the one persistent $10
ledger reserved **$5.25015333**, leaving **$4.74984667** unreserved.
That is local conservative bookkeeping; no money is held in an OpenRouter account
by this reservation. No purchase or automatic top-up occurred.

Known model-reported usage totals **$0.45489765**, from 201 successful responses.
There were 203 model HTTP starts;
the two unsuccessful attempts have unknown usage. This is reported usage, not an
independently reconciled OpenRouter invoice. Google API usage is billed separately
by Google; its actual bill/free-tier application is unknown here.

Google's configured bound is $0.017 per dispatch, covering the highest selected
SKU (Place Details Pro, $17/1,000). Autocomplete, Geocoding, Grounding Lite and IDs-only
resolution fit below it. No free quota is assumed. The first authentication probe
used a higher bound of $0.05/request; existing reservations were not refunded.
A standalone Grounding Lite schema preflight reserved $0.017 but lacks an individual
probe-log row. The ledger includes it. Required screening/final evidence is complete;
do not claim a complete per-request archive for every early setup preflight.

## Verification and remaining work

849 local offline tests, Ruff lint/formatting and eleven README examples pass on
the original branch base. Sdist/wheel build and a fresh installed-wheel import
check pass with exact locked dependencies. The initial unrestricted offline wheel
dependency resolution failed on missing cache entries; locked installation then
succeeded. Completed shared-main UTF-8 and checking changes are integrated and
reverified separately before publication; final integration evidence is added below.

Remaining Stage 1 work: resolve the observed partial-branch and failure-classification
behavior, correct reference design without changing accepted optional-evidence
policy, verify positive live CLI attribution, and run new untouched acceptance
cases after reasoning changes within the remaining approved allowance. Do not reset
the ledger or silently reduce repetitions. Any further needed budget requires an
explicit revision. Intake, company-data loading, submission and operations delivery
remain separate work, irrespective of this local engine's sample results.

## Provenance

Prompt version: `wasel-geography-v2`.
Prompt fingerprint: `22026992abaf83634b427ce989e2f4d6c6ca3df680c1f37b7ee2c9b9d9aa0d35`.
Configuration fingerprint: `d6d9ec170494e6b3d3a65e882e6404766de62f191a4d8179e58c6342cb95f7f3`.
Final case-set fingerprint: `954970723ae4705c15f51c1853ae7ab16b75f67b7676aa190759bf19e0d06547`.

SHA-256 file identities (raw reports remain local and ignored):

- `output/geography-final-v2.json`: `c58a895331c8d655dfd39c0136f59e95cc51bd3e791fe844803d308b2573ae65`
- `output/geography-final-v2.runs.jsonl`: `707ac7a749400e99570b3f67a6bbe36c5415b60a6334763f09e9c941317b915a`
- `examples/geography/final-reviewed.json`: `2339ec743a7ac6c19f1449771ba4af4de866f4380feba2b40c6a36a1ed95ff68`
- `examples/geography/screening-reviewed.json`: `022bc275adb57ce0561023cdc22697da51a4d3eef9f636e49a1986a2fb27ea1b`


## Shared-main integration verification

Completed shared-main application `03fb2e6` was merged into this task branch after
the frozen final run. Both UTF-8 fixes and the completed order-checking increment
are preserved. README conflicts retain both scopes; CLI conflicts combine explicit
UTF-8 reads with the separate source-attribution output. No prompt, reasoning,
evidence logic, reference fixture or accepted policy changed during integration.
The combined suite passes **909 tests**, Ruff lint/formatting and eleven README
examples. No new passing live evaluation or new remote CI result is implied.


## Post-evaluation retry correction

Final code review found that temporary errors inside HTTP 200 responses could be
retained as successful intermediate work. The retry then reused the error instead
of dispatching again. Grounding RPC internal errors and reverse-geocoding temporary
statuses are now excluded from reuse. Successful identity/country work remains
available within that lookup's retry. Two controlled regression tests cover actual
redispatch. The full combined suite now passes **911 tests**, Ruff and eleven README
examples; final package build/import checks pass. This small correction happened
after the frozen final run; no new live acceptance is claimed. The live run had
zero Google transport retries, so it does not verify this corrected retry path.
