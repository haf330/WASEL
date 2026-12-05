# Geographic resolution

Intake resolves an order's company area with the tool-loop resolver
(`wasel_core.geography.ToolLoopResolver`), composed by `IntakeGeography`. How it
works, its rules and its measured accuracy are in [routing setup](routing-intake.md).
The active settings are `examples/geography-luna.toml`: GPT-6 Luna through Azure,
Google Places for landmarks, and one shared usage ledger. This local development
setup does not establish production readiness.

Company search retains vowel positions in Latin spelling variants, supports
bounded cross-script matching, and keeps specific address-named candidates within
the searched company group. Written bilingual aliases take precedence over
transliteration; fallback supplies a missing script. Search results remain candidates, not geographic
evidence. The optional Google-off resolver comparison and its unchanged production
default are described in [routing setup](routing-intake.md).

Search compares the requested name without fuzzy fragments of multiword streets,
surnames or civic queries, and excludes standalone digits from aliases. Exact alias
mentions remain visible with their matched name and a distinct match type, for the
model to interpret. Embedded context matching retains specific areas within the
searched town/group without fuzzy or short-consonant Latin fragments, while whole-name
skeleton matching preserves group towns. The service-aware specificity
guard directs the model toward those destinations. Road relationships are assessed
with address clues and Google evidence, without a punctuation-dependent hard block.
Google lookups accept a model-selected locality separately from the locating clue;
observations distinguish that context from an unscoped search and remote namesakes.
Both tools can display the clue and locality's company assignments together, so
the model compares routing context with geographic evidence. Independent company
matches beside Google findings do not assert geographic identity or replace the
explicit company search required before finishing.

## Text files and console output

Save TOML settings and optional credential files as UTF-8. The commands read these files explicitly as UTF-8 and
write aggregate reports and diagnostic JSONL as UTF-8, preserving Arabic text on
Windows as well as UTF-8-default systems. Console JSON uses ASCII escapes for
non-ASCII characters so legacy terminals and pipes can print it safely; parsing
that JSON recovers the original text. This does not change order or geographic
validation, permissions, or the live-evaluation setup requirements.

## Execution limits and retries

Limits are configured in `examples/geography-luna.toml` and shared with address
assessment:

| Limit | Value |
| --- | ---: |
| Whole evaluation | 180 seconds |
| One model attempt | 30 seconds |
| One Google attempt | 10 seconds |
| Total model attempts, including retries | 12 |
| Invalid model outputs tolerated | 2 |
| Temporary model retries | 2 |
| Google searches per address | 3 |

The loop stops after 10 steps (unresolved, evaluation_incomplete). The OpenRouter
connector retries temporary failures after pausing 2 s, then 6 s, within the
remaining time. Permanent access errors, refusals and invalid provider data are not
retried. A Google failure is reported to the model, which may still decide from the
company list. Each evaluation is fresh; nothing is cached between evaluations.

## Evidence boundaries

The tool loop's `google_place` tool is a Places API (New) text search restricted to
Lebanon. It returns each place's name, address and the neighbourhood, town and
district names Google assigns, and records Google Maps attribution for display.
A place shows where a landmark is, not the customer's door; company areas and routes
come only from the curated reference.

### Grounded evidence for address assessment and lookup

`IntakeGeography.assess_address` and `lookup_evidence` use
`GroundedGoogleEvidenceProvider`. Text first uses Places Autocomplete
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

Presenters connect the separate attribution callback and display the sources with
the result. This metadata is transient and absent from routine diagnostics. Raw
Google evidence is not archived.

Verified examples and remaining URL limitations are listed in the evaluation
evidence. Official endpoint references:
[Autocomplete](https://developers.google.com/maps/documentation/places/web-service/place-autocomplete),
[Place Details](https://developers.google.com/maps/documentation/places/web-service/place-details),
[reverse geocoding](https://developers.google.com/maps/documentation/geocoding/requests-reverse-geocoding),
[Maps Tools Resolution](https://developers.google.com/maps/ai/grounding-lite/resolution-api).

## Setup

Run commands from the application checkout. Use Python 3.12+ and `uv sync --locked`.

1. Put `OPENROUTER_API_KEY` and `GOOGLE_MAPS_API_KEY` in ignored `.env`, using
   `.env.example` as the template. Do not commit keys or paste them into chat.
2. The Google key's project needs billing and **Places API (New)**; address
   assessment also uses **Geocoding API** and **Maps Grounding Lite API**.
3. Recheck model prices, Google SKU upper bounds and provider privacy settings
   before setting `pricing_checked_at` and `provider_terms_checked=true`.

These commands make no network calls:

```sh
uv run python -m wasel_runtime.geography --settings examples/geography-luna.toml config-check
uv run python -m wasel_runtime.geography --settings examples/geography-luna.toml --credentials-file .env doctor
uv run python -m wasel_runtime.geography --settings examples/geography-luna.toml budget-init
uv run python -m wasel_runtime.geography --settings examples/geography-luna.toml budget-status
uv run python -m wasel_runtime.geography --settings examples/geography-luna.toml budget-set-limit
```

`budget-init` creates the shared usage ledger once and refuses to overwrite an
existing one. The ledger reserves conservative upper bounds before every HTTP
dispatch, including retries and uncertain outcomes, and never refunds them. The
spending limit is optional; since 2026-11-01 the active settings set none (the
former $10 cap was a far overestimate of actual spend), so reservations are
recorded but no call is refused. To restore a limit, set `total_usage_usd` and run
`budget-set-limit`, which keeps the recorded total. A
reservation is local bookkeeping; it does not hold or deduct money at OpenRouter or
Google. Do not initialize another ledger to evade the allowance.

## Diagnostics

Separate JSONL diagnostics record IDs, prompt/config versions, endpoint identity,
limits, elapsed time, attempts, failures, Google request counts, reported
token/cache/cost usage and spending reservations. They omit raw addresses, queries,
prompts, completions, provider bodies and credentials. The optional trace callback
receives each loop step for local inspection only. Keep `.env`, `data/`, `logs/`
and `output/` local and ignored.

## Local verification

```sh
uv run pytest -q
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
uv run python scripts/check_readme_examples.py
```

Connector tests use controlled HTTP responses, not live API calls. Accuracy is
measured live against the workspace answer key ([`experiments/agentic-resolver/`](https://github.com/haf330/WASEL-workspace/tree/b0ad89d1673981a2429afcba3bca177e98bdc8e9/experiments/agentic-resolver)).

## History

The previous `GeographicResolver`, its prompt (`wasel-geography-v4`), its
`resolve`/`screen`/`pilot`/`evaluate` commands, evaluation suites, campaign settings
and reports were removed on 2026-11-01; they are in git history up to application
commit `25ccb09`.
