# Contextual development pilot — 2026-10-28

> Historical record of the previous `GeographicResolver`, removed 2026-11-01 (last in application commit `25ccb09`). Its commands no longer exist; see [geographic resolution](geography.md).

Prompt v3 and the five reference expectations were fixed before observing these
runs. One selected endpoint (`google/gemini-3.7-flash`, `google-vertex/global`)
ran once per case. Five inputs are unchanged from the development pool; all
company definitions and identifiers are invented. See the
[reference review](../examples/geography/DEVELOPMENT_REVIEW.md).

| Prompt | Case | Returned status | Locality | Branch | Route | Full match |
| --- | --- | --- | --- | --- | --- | --- |
| v3 | dev-01 | resolved | Hamra | TEST-P-BEIRUT | TEST-P-BLISS | yes |
| v3 | dev-02 | unresolved | — | — | — | yes |
| v3 | dev-06 | unresolved | Mansourieh | — | — | no |
| v3 | dev-17 | unresolved | Haret Hreik | TEST-P-DAHIEH | — | yes |
| v3 | dev-19 | resolved | Sin el Fil | TEST-P-METN | TEST-P-HORSH | yes |
| v4 targeted | dev-06 | unresolved | Mansourieh | TEST-P-METN | TEST-P-MANSOURIEH | yes |

The initial v3 pilot matched **4/5** references: **2/2** resolvable and **2/3**
uncertain cases. All five statuses matched. Zero scorer critical flags were
observed. The specific mismatch: dev-06 correctly retained Mansourieh and unresolved
status but dropped the branch/route assigned to the whole area by the invented
snapshot. The frozen report is preserved; it is not rescored as a passing pilot.

Prompt v4 explicitly distinguishes vague destination geography from independently
supported whole-area assignments. A single additional run of the exact same
dev-06 geographic/company input retained both IDs and remained unresolved.
Its case fingerprint matches the v3 dev-06 fingerprint. This is one development
regression, not a fresh five-case pass. The other four cases were not rerun under
v4, and no repeat-stability claim is made.

All six real model calls completed with saved diagnostics, no retry or correction,
and no Google lookup. These runs therefore add no live Google, source-presentation
or necessary-failure classification evidence. No full test suite, historical
35-case evaluation or reserved 30 final cases was run. Public name recognition
and supplied definitions are not proof of real company assignment accuracy.

## Usage

- This increment's known OpenRouter reported cost: **US$0.03015675**.
- Additional local conservative reservation: **US$0.10306650**.
- Same cumulative campaign reservation: **US$5.35321983 / US$10**.
- Remaining local allowance: **US$4.64678017**. No ledger reset/top-up occurred.
- New Google API calls: zero. Earlier Google invoice remains unknown/separate.

A local reservation is bookkeeping, not a debit or authorization hold on OpenRouter
credit. The initial five-case worst-case reservation projection was US$4.427570,
which fit the then remaining US$4.74984667; only actual dispatch upper bounds were
reserved. The one-case recheck also fit the remaining allowance.

Selected endpoint metadata and Google pricing were rechecked on 2026-10-28:
[OpenRouter endpoint metadata](https://openrouter.ai/api/v1/models/google/gemini-3.7-flash/endpoints),
[Google pricing](https://developers.google.com/maps/billing-and-pricing/pricing),
[OpenRouter ZDR controls](https://openrouter.ai/docs/guides/features/zdr).
The selected configured input/output ceilings remain US$0.75/US$3.75 per million;
Google's conservative per-request upper bound remains US$0.017. Other candidates
were not screened again. Existing explicit provider/no-fallback/ZDR/deny-collection
settings remain enforced. These checks do not establish company processing permission.

## Verification and remaining work

Focused CLI/evaluation/resolver tests: **64 passed**. Changed Python files pass Ruff
lint and formatting. Both fixture suites validate and preserve original customer
text. Tests cover development-only pilot selection, rejection of final/screening
inputs before resolver calls, legacy text I/O and actual returned-field reporting.
Existing runtime/check tests cover controlled failures; no new deterministic
failure-classification rule was introduced. No dependency change or full-suite
rerun was needed for this increment.

Still incomplete: other development references; independent review of final30;
final-prompt screening; final minimum/repetitions/thresholds; necessary technical
failure live regression; positive live source presentation; real T006 company
mappings/permission and T001 retention. The engine remains an incomplete Stage 1
acceptance item. Pilot output cannot pass final acceptance by construction.

## Local evidence

Aggregate and JSONL run files remain ignored under `output/`; diagnostic events and
shared usage database remain ignored under `logs/` and `data/`. Each new run stores
the actual GeoResolution, not raw model output or Google evidence summaries. The
public sanitized fixture expectations above are not provider-response archives.

- `geography-development-v3.json` SHA-256 `7e1350eb5e790d6b86e5c156f53cc9e894f3dea3ccf9e1d2ec7995fe89dc9584`
- `geography-development-partial-v4.json` SHA-256 `3bd76eb8e8f41b23e24c36de8963d866180022aa37723cc7a8f6cc2c46358bb1`
