# Unreviewed geographic evaluation starters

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
select an endpoint before using held-out final results. No live calls have run.
