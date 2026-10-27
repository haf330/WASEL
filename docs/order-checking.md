# Shared complete-order checking

`OrderChecker.check_order(request)` is an executable, asynchronous Stage 2 increment.
It accepts one complete structured order and established context, runs geography,
then runs applicable company validation. It collects findings without editing the
order, collecting messages, saving a case, confirming or creating a company order.

## Inputs and ownership

Import `OrderChecker` from `wasel_core.checking` and `OrderCheckRequest` /
`OrderCheckResult` from `wasel_core.domain`. Construct the checker with an existing
`GeographicResolutionPort` and, for WhatsApp, `CompanyOrderValidationPort`.
The existing `GeographicResolver`, `SimulatedCompany` and `SimulatorHTTPClient`
implement those interfaces. No new framework or company rules are introduced.

The immutable request contains `order`, `account_context`, required nullable
`country_context` and optional `company_geography`. Merchant, actor and entry mode
must agree with account context. The caller establishes trusted identity, applies
defaults before constructing the complete order, and supplies applicable company
geography. `None` means genuinely absent/unknown context, never a disguised loading
failure. This operation does no authentication, account lookup or mapping loading.

Geography runs first. Its matching result, including unresolved or failed partial
findings, is supplied to company validation on WhatsApp. Portal and warehouse entry
use company-owned company checks; WASEL does not invoke company validation there.
`result.request.company_checks_owner` is `wasel` for WhatsApp and `company` for the
other two channels. Company-owned results have `company_validation=None`; this
does not attest that the company checks ran or passed.

## Findings and failures

The result retains the exact request snapshot, `geo_resolution` and optional
`company_validation`. Call `result.matches_request(current_request)` before using
findings. Matching includes every supplied field, exact decimal strings, metadata,
account snapshot, country and the complete company geography snapshot. Changed
definitions invalidate the aggregate even if the older geographic address
fingerprint still matches. Fingerprints establish content binding, not truth,
freshness, authorization, validation completeness or external acceptance.

`blocks_submission` is the WASEL checking gate only. Company errors, unavailable
required checks, access denial and whole-company-operation failures block.
Warnings and unavailable optional checks alone do not. `needs_operations_review`
is independent: unresolved/failed geography needs review and stays nonblocking.
Neither flag grants confirmation or creation authority; company-owned checks and
all later workflow responsibilities still apply.

Matching reliable partial geography and company findings survive reported
dependency failures. A malformed or mismatched returned geographic record is
discarded and replaced with a bound `failed/lookup_error` result without copied
findings. WhatsApp checking still runs using that failure result. A malformed or
mismatched company report becomes bound `invalid_company_data`, which blocks,
while usable geography survives. The coordinator revalidates returned snapshots,
including records constructed with validation-bypassing copy helpers.

Adapters use existing result records for expected dependency failures and own
their existing bounded retries. This coordinator adds no retry, polling, timeout
policy or background task. Cancellation and programming exceptions from executing
ports propagate. Missing WhatsApp validation wiring fails before geography runs.
Invalid caller input fails validation rather than becoming an order finding.

## Run the synthetic demonstration

From the application repository after the README setup:

```bash
uv run python -m wasel_runtime.order_checking --settings examples/simulator.toml --request examples/order-checking/request.json --geography-report examples/order-checking/unresolved.json
```

The demo replays a supplied invented geographic report and calls the existing
company simulator over actual loopback HTTP. It creates fresh temporary simulator
state and removes it afterward; it does not initialize or change the configured
application/simulator databases. The request's account context is a synthetic
established snapshot, not an account lookup or authentication result.

Expected summary: `simulated=true`, `matches_request=true`,
`company_checks_owner=wasel`, `blocks_submission=false`,
`needs_operations_review=true`. The full bound result is also returned as JSON.
All JSON inputs use UTF-8; console JSON escapes non-ASCII characters.

Replace `unresolved.json` with `resolved.json` to remove geographic review, or
`failed.json` to exercise nonblocking failure with supported partial information.
Append `--scenario partial_validation` for a blocking synthetic company error plus
an unavailable required check; the geographic findings remain available.
Other existing simulator profiles include `validation_error`, `unavailable` and
`invalid_data`. Real connection mode is rejected. Use invented data only.

These fixtures replay predetermined conclusions; they perform no geographic
reasoning and establish no live provider, company or authentication capability.
Integration tests also compose the existing geographic executor with a scripted
model and the HTTP company adapter. Scripted model output is synthetic evidence
of orchestration only. Stage 1 live verification remains separately incomplete.

## Verification and limits

`uv run pytest -q tests/integration/test_order_checking.py` runs 50 checks covering
channels, binding, partial results, failure gates, invalid records, cancellation,
existing executor/HTTP composition and the runnable demo. The full suite passes
890 tests, lint/formatting and eleven README Python examples locally.

No channel endpoint, message collection, parsing, incomplete-input storage,
correction conversation, confirmation, company creation, recovery, general search,
new LLM behavior or live-company connector is added. T001 and company contract
questions remain unresolved. Actual company checks, trusted website handoff and
delivery of review context to operations require their own verified integrations.
