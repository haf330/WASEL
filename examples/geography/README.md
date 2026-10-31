# Unreviewed geographic evaluation starters

> These suites belong to the previous resolver's evaluation commands, removed 2026-11-01 (last in application commit `25ccb09`). They are kept as historical reference data.

## Current contextual development pilot

`development.json` is a separate five-case reviewed development suite. Use `pilot`
with one explicit candidate to run each case once. Exact customer inputs, reference
limits and invented company assignments are documented in
[DEVELOPMENT_REVIEW.md](DEVELOPMENT_REVIEW.md). It is not a final acceptance suite.
The historical starter/reviewed suites below are preserved; they have not been
replaced, silently rescored or rerun by this increment.

`request.json` is one synthetic request. `screening.json` has three cases and
`final.json` has 32 distinct geographic inputs. Company areas, identifiers and
assignments are invented test policy, not Talabetak data. Landmark/locality facts
link to independent public sources; the evaluated model did not create expectations.
Addresses and customer details are synthetic. No provider response is stored here.

These fixtures have not completed independent reference review. Both review flags
remain false and block live suite execution. Review expected locality aliases and
reason specificity, then expand final coverage for real landmark evidence, links,
conflicting pins, partial/overlapping mappings, coverage and necessary failures.
Do not set the review flags merely to bypass setup. Sources establish geographic
facts only, never company authority or operational coverage.

Two optional-failure cases deliberately inject unavailable/invalid-bound evidence.
They still use a real model during a live run. They do not establish real Google
failure behavior, and a model may legitimately need no evidence lookup for the
explicit city. Provider fault handling is tested separately with controlled HTTP.

See [the setup and acceptance guide](../../docs/geography.md). Keep live reports
under ignored `output/`, not beside these versioned fixtures. After screening,
select an endpoint before using held-out final results. These original starter suites remain unreviewed.


## Reviewed live suites

`screening-reviewed.json` supplies six reviewed screening cases. The separate
`final-reviewed.json` supplies 35 held-out cases, three fresh runs each. Both use
invented company policy. See [reference review](REFERENCE_REVIEW.md) for primary
geographic sources and expected-outcome rationale, and
[live evaluation evidence](../../docs/geography-evaluation.md) for observed failures
and results. The reviewed final inputs are now observed; future use is regression
testing, not a new untouched hold-out evaluation. The original starters above
remain unchanged with review flags false.
