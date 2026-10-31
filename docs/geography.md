# Stage 1 address resolver

The active intake resolver is the tool loop described in [routing setup](routing-intake.md); `GeographicResolver` and its evaluation CLI below are kept but no longer wired.

The active local intake deployment now selects `examples/geography-luna.toml`: GPT-6 Luna through Azure, with the original geographic ledger and limits. `examples/geography-live.toml` below preserves historical multi-candidate screening configuration; it is not the active routing-intake selection. Google evidence remains a separate geographic data service.

The execution code exists. Real OpenRouter screening and Google connector checks
have now run with synthetic inputs. See [evaluation evidence](geography-evaluation.md)
for the selected endpoint, measured results and remaining acceptance gaps. The
[contextual development report](geography-development.md) records the later small
pilot and one targeted partial-field correction. This
local development checkpoint does not establish production readiness.

## Text files and console output

Save JSON requests, reference suites, screening reports, TOML settings and optional
credential files as UTF-8. The commands read these files explicitly as UTF-8 and
write aggregate reports and diagnostic JSONL as UTF-8, preserving Arabic text on
Windows as well as UTF-8-default systems. Console JSON uses ASCII escapes for
non-ASCII characters so legacy terminals and pipes can print it safely; parsing
that JSON recovers the original text. This does not change order or geographic
validation, permissions, or the live-evaluation setup requirements.

## Behavior and ownership

`wasel_core.geography.GeographicResolver.resolve_geography(request)` implements the
existing `GeographicResolutionPort` operation and returns the existing `GeoResolution`.
The request supplies a complete immutable order, explicit country context (possibly
unknown), and optional applicable company definitions. The model receives only
original/clarified address, map link, country and company geography. It does not
receive the rest of the order. The resolver never edits the order or submits it.

The model reasons over these inputs together. The runtime checks input binding,
known-country consistency, supplied identifier combinations and available evidence
references. These checks cannot prove that a destination belongs to a company area.
The trusted caller must supply verified, applicable company data. There is no real
company-data loader. The example company assignments are invented test data.

Prompt `wasel-geography-v4` assesses city/town, neighborhood, street, named place,
relative directions, local terminology and transliteration together. An explicit
city label or exact building is unnecessary when combined clues establish useful
geography. A broad town/city plus generic floor/door details is insufficient even
when routing fields are known. A reference landmark is not the customer's doorstep.
Search limits and missing website entries do not prove absence or uniqueness.

Resolved requires locality, branch and route. Uncertainty returns unresolved with
review reasons and supported partial fields. Necessary technical failure returns
failed. A validated uncertain checkpoint survives optional later failure; invalid
model output after its correction allowance returns failed with supported partial
fields. Missing company mappings mean unresolved, not an invented assignment.
Programming errors and cancellation propagate. The caller owns full reevaluation,
clarification, order changes, confirmation and submission. Geography remains
nonblocking; notification to operations is outside this increment.

## Execution limits and retries

All limits are configurable in `examples/geography.toml`:

| Limit | Default |
| --- | ---: |
| Whole evaluation | 60 seconds |
| One model attempt | 30 seconds |
| One evidence attempt, including subrequests | 10 seconds |
| Total model attempts, including retries/correction | 6 |
| Output corrections per evaluation | 1 |
| Shared temporary model retry allowance | 1 |
| Logical evidence lookups | 4 |
| Findings per lookup | 5 |
| Temporary retries per evidence lookup | 1 |
| HTTP request starts per evidence attempt | 4 |

Every attempt is capped by remaining total time. The OpenRouter connector owns
model transport retries. The Google connector owns evidence transport retries.
The resolver owns evidence strategy and output correction. Permanent access errors,
refusals and invalid provider data are not transient retry opportunities. There
are no redirect, HTTP-library or provider fallback retries. No background task
continues after evaluation return. Retry delays are not scheduled; at most the
configured immediate temporary retry is attempted within the remaining deadline.

Each evaluation is fresh. There is no cross-evaluation result/evidence cache or
full-response cache. Dependencies can be replaced to add a reviewed cache later.
Provider-side prompt caching is neither forced nor relied on; returned cache-token
usage is recorded when supplied. Source compatibility must be checked before using it.

## Evidence boundaries

The CLI uses `GroundedGoogleEvidenceProvider`. Text first uses Places Autocomplete
(New), with hard `includedRegionCodes` when country is known, then Place Details
(New) to verify country and identity. These ordinary Places observations remain
internal validation data. The model receives an unchanged Maps Grounding Lite
summary and its associated verified source references. Every associated source
must pass identity, country and attribution checks before that summary is exposed.
Additional source IDs require additional country checks within the same limits.
Five findings is a ceiling, not a promise of completeness or exhaustive search.

Supported link parsers identify explicit destination-coordinate search queries
and submit standard unique-place `/maps/place/…` or `maps.app.goo.gl/…` URLs to the
official Maps Tools Resolution API. Coordinates use Geocoding API reverse lookup;
its returned country is checked, and the original point is preserved. Legacy
`https://maps.google.com/?q=LAT,LNG` parsing also exists; the live probe returned
bounded partial evidence. See the evaluation report for the exact limitations.
Viewport `@LAT,LNG`, map centers, general search links, other hosts and non-unique
places are unsupported. No arbitrary supplied URL is fetched and no Maps HTML is
scraped. Foreign points are not moved into the requested country. Unsupported
links are nonblocking when other evidence independently suffices.

Grounding Lite's region hint alone is not a hard country restriction. Independent
country checks enforce that boundary. A unique-place link must retain its target
among the grounded sources; nearby sources cannot silently replace it. Reverse
lookup retains the original supplied coordinates. A service can resolve a URL yet
fail to return usable grounded evidence; that remains an explicit limitation.

The four-HTTP-request ceiling includes resolution, reverse lookup, details,
grounding and additional country checks. Successful intermediate responses can be
reused during a temporary retry of that same logical lookup. Nothing is reused
between evaluations. All related sources must fit the limits; the adapter does
not truncate a summary into an unsupported single-place claim.

The CLI prints `source_attribution` alongside the unchanged `GeoResolution`.
It includes Google Maps links and supplied attribution. Other result presenters
must connect the resolver's separate attribution callback and display the sources
with the result. This metadata is transient and absent from routine diagnostics.
Raw Google evidence is not archived.

Verified examples and remaining URL limitations are listed in the evaluation
evidence. Official endpoint references:
[Autocomplete](https://developers.google.com/maps/documentation/places/web-service/place-autocomplete),
[Place Details](https://developers.google.com/maps/documentation/places/web-service/place-details),
[reverse geocoding](https://developers.google.com/maps/documentation/geocoding/requests-reverse-geocoding),
[Maps Tools Resolution](https://developers.google.com/maps/ai/grounding-lite/resolution-api).

## Exact setup needed for live verification

Run commands from the application checkout. Use Python 3.12+ and `uv sync --locked`.

1. Supply an OpenRouter key with usable credit and access to eligible endpoints.
   Put `OPENROUTER_API_KEY` in ignored `.env`, using `.env.example` as the template.
   Do not commit keys or paste them into chat.
2. Supply `GOOGLE_MAPS_API_KEY` from a Google Cloud project with billing enabled.
   Enable **Places API (New)**, **Geocoding API**, and **Maps Grounding Lite API**.
   Allow these APIs in the key's API restrictions and permit requests from the
   machine running the tests. See Google's
   [Grounding Lite setup](https://developers.google.com/maps/ai/grounding-lite).
   There is no need for Gmail access, a Maps browser key or company API credentials.
3. Configure one to three explicit OpenRouter model/provider pairs in
   `examples/geography.toml`. The model ID and provider routing slug must support
   strict JSON-schema output and ZDR. Automatic fallback is disabled. If the
   returned provider display name differs from its routing slug, set the exact
   verified `response_provider` value. The reviewed synthetic campaign uses
   `examples/geography-live.toml`; candidate 1 was selected through screening.
   Recheck its dated endpoint metadata and prices before another campaign.
4. Verify current input/output price ceilings, Google SKU upper bounds, provider
   privacy settings and permitted evidence/prompt handling. Replace the template's
   price placeholders, set actual `pricing_checked_at`, and set
   `provider_terms_checked=true` only after verification. These settings record
   an operator check; they do not prove external permission or current prices.
5. Independently review the source-backed reference expectations and test-only
   mappings before setting `independent_reference_reviewed=true` in either suite.
   Expand the starter set for live pin/link, landmark-only, overlap, partial mapping,
   exclusion and necessary-failure coverage before treating it as final acceptance.

Offline setup inspection makes no network calls:

```sh
uv run python -m wasel_runtime.geography --settings examples/geography.toml config-check
uv run python -m wasel_runtime.geography --settings examples/geography.toml --credentials-file .env doctor
```

Initialize the **one shared campaign ledger once**. Do not reset it between model
screening, development and final evaluation:

```sh
uv run python -m wasel_runtime.geography --settings examples/geography.toml budget-init
uv run python -m wasel_runtime.geography --settings examples/geography.toml budget-status
```

The accepted initial usage allowance is US$10 total. The SQLite ledger atomically
reserves conservative upper bounds before every HTTP dispatch, including retries
and uncertain outcomes. It never refunds reservations and refuses to overwrite an
existing ledger. This may stop the campaign before $10 of actual charges. A reservation is local
bookkeeping. It does not hold or deduct money from OpenRouter credit or Google.
OpenRouter charges model usage; Google bills its API usage separately. The model's
reported cost is recorded when returned; Google's actual invoice is not available
through this ledger. No purchase, subscription or automatic top-up is implemented.

After setup and reference review, these commands make real external calls:

```sh
uv run python -m wasel_runtime.geography --settings examples/geography.toml --credentials-file .env resolve --request examples/geography/request.json --candidate 0 --synthetic-input
uv run python -m wasel_runtime.geography --settings examples/geography.toml --credentials-file .env screen --suite examples/geography/screening.json --output output/geo-screen.json --synthetic-input
uv run python -m wasel_runtime.geography --settings examples/geography-live.toml --credentials-file .env pilot --suite examples/geography/development.json --candidate 1 --output output/geo-development.json --synthetic-input
uv run python -m wasel_runtime.geography --settings examples/geography.toml --credentials-file .env evaluate --suite examples/geography/final.json --screening-report output/geo-screen.json --candidate 0 --output output/geo-final.json --synthetic-input
```

`pilot` accepts only a reviewed `development` suite. It runs one configured endpoint
once per case, without screening other endpoints or consuming final cases. The
five-case [development review](../examples/geography/DEVELOPMENT_REVIEW.md) records
the expected outcomes and invented mappings. Pilot results never count as final
acceptance, even if every case matches. Recheck selected endpoint settings and
prices before calls; the same persistent campaign allowance applies.

Use a fresh report filename for each campaign step; existing report files cannot
be overwritten. Screening runs each configured endpoint once per screening case;
the operator selects an explicit candidate using its report. Final evaluation runs
that endpoint three fresh times per case. Screening provenance must match current
settings/prompt and exclude all final geographic/company input fingerprints.
Changing settings/prompt requires new screening. Holding out final cases means not
using their model results to tune the implementation. After tuning on final results,
use a new independently reviewed final suite.

The `--synthetic-input` flag is an operator assertion, not a detector of private
data. Only synthetic orders and synthetic company mappings are supported here.
T001/real retention and verified company data remain unresolved. Normal setup
errors use safe codes rather than echoing credentials or input values.

## Diagnostics and acceptance

Separate JSONL diagnostics record IDs, prompt/config versions, endpoint identity,
limits, elapsed time, attempts, failures, evidence counts, reported token/cache/cost
usage and conservative spending reservations. They omit raw addresses, queries,
prompts, completions, provider bodies and credentials. Unknown usage stays unknown.
Expected diagnostic filesystem failure warns without invalidating geography;
missing required diagnostics cannot count toward acceptance.

Run JSONL reports now include the actual `GeoResolution` under `result`, alongside
its fingerprint and score. This permits inspecting actual returned fields rather
than only pass/fail comparisons. It includes no raw model response or provider
evidence summary. Older reports are unchanged and cannot recover omitted fields.

Run reports include correctness, critical errors, consistency, time percentiles,
reliability, evidence and token/cache/cost measures. Raw provider evidence content
is not archived. Keep `.env`, `data/`, `logs/` and `output/` local and ignored.
Do not write private reports into tracked paths. CLI resolve intentionally prints
the requested geographic result; routine diagnostics do not contain it.

Completion requires independently justified references, separate screening,
at least 30 held-out cases with three fresh reasoning runs each, zero observed
critical errors, at least 90% correct resolutions on resolvable runs, correct
uncertainty/failure outcomes, complete saved diagnostics and actual LLM/Google
execution. Tests alone cannot establish reasoning accuracy. A passing sample is
not a production guarantee. Live endpoint/country/link checks and the expanded
reference review remain necessary even when the aggregate scorer passes.

## Local verification

```sh
uv run pytest -q
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
uv run python scripts/check_readme_examples.py
```

The connector unit tests use controlled HTTP responses, explicitly not live API
calls. Budget tests use real SQLite files and concurrent writers. Existing simulator
integration tests require local loopback socket access. The shipped screening
(3 cases) and final starter (32 cases) files validate structurally, have separate
inputs and keep independent review **false**. They are not completed live evidence.

## Reviewed synthetic campaign

The reviewed suites are separate from the original unreviewed starter fixtures.
`examples/geography/REFERENCE_REVIEW.md` records primary geographic sources,
invented company policy, the hold-out method and sample limitations. Screening
uses six cases and three explicit endpoints. The final suite has 35 distinct
inputs, three fresh runs each. The selected endpoint is candidate 1 in the dated
live settings. To reproduce in a future separately approved campaign, recheck
endpoint/pricing/privacy settings and use fresh output paths:

```sh
uv run python -m wasel_runtime.geography --settings examples/geography-live.toml --credentials-file .env screen --suite examples/geography/screening-reviewed.json --output output/reviewed-screen.json --synthetic-input
uv run python -m wasel_runtime.geography --settings examples/geography-live.toml --credentials-file .env evaluate --suite examples/geography/final-reviewed.json --screening-report output/reviewed-screen.json --candidate 1 --output output/reviewed-final.json --synthetic-input
```

Do not initialize another ledger to evade the shared campaign allowance. These
commands incur new usage. The original campaign's observed results, including
failures, are in the evaluation evidence. Reusing these now-observed final cases
is a regression check, not a new untouched hold-out evaluation.
