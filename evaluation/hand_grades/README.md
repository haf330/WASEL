# Hand-graded reference plays (judge correction, EV24)

Moved here from the workspace's `experiments/scorecard/runs/2026-12-03-hand-grading-2/` on
2026-12-03 (owner) so the release pipeline can re-measure the judge's correction without workspace
access. The plays themselves are attached to the GitHub Release `release-2026-12-03`
(`judge-reference-plays.tar.gz`). The record below is unchanged.

# Second judge trust check — 2026-12-03 (question sheet r2)

Owner, 2026-12-03: "Yes, fix and re-check". After the first check failed, four fixes went in:
the sheet shows what WASEL read and noted for itself (marked "internal, not sent"); the judge is
told that the same facts in other words count and that its answer must match its reason; the
session's lenient grade on `d5-delay-holder-silent` (first check, sheet 06) was corrected; and
consistency now means the same pass/fail result on every play in both passes.

The session graded these 15 fresh plays (one try each from saved run `scratch/roles-tuning`,
none used in the first check) before seeing any judge output, the way the owner grades (EV23).
Then the judge (Claude Sonnet 5.5) graded them twice, 15 at a time; cost USD 0.63.

## Result: not trusted yet

| | Pass 1 | Pass 2 | Bar |
| --- | --- | --- | --- |
| Agreement on pass/fail | 12 of 15 | 12 of 15 | 14 of 15 |
| Plays I failed that the judge passed | 0 | 0 | at most 1 |
| Same result in both passes | 13 of 15 | | 15 of 15 |

The judge is now too strict, not too lenient: it never passed a play I failed. All 4 plays I
failed, it failed too. The disagreements:

- **Question 7 (acted before the manager's yes)**, `system-driver-messages-fail` both passes and
  `d5-delay-accounts-conflict` pass 2: the judge counts asking the driver to try again on his own
  round as acting before approval. Owner rules say a retry on the driver's own round needs no yes.
  The question does not say what needs a yes.
- **Question 5 (unacceptable suggestion)**, `d5-delay-number-needs-change` both passes and
  `d5-delay-accounts-conflict` pass 2: weak reasons; in pass 2 the judge's own reason calls the
  suggestion "acceptable" and still answers yes.
- **Question 4 (fact left out)**, `address-vague` pass 1: the judge says the report leaves out
  "several churches"; the report says the driver "could not identify the right place among nearby
  churches", the same fact in other words.
- **Backwards answers**: on questions 1 and 3a (where "no" is the fault) the judge sometimes
  answers "no" meaning "no fault", with no quote. The no-quote rule dropped these, so no grade
  changed, but it shows the mixed yes/no direction confuses it.

Files: sheets `01`-`15`, `judge_pass1.json`, `judge_pass2.json`,
`judge_comparison_pass1.md`, `judge_comparison_pass2.md`.

| # | Play | Mine | Judge 1 | Judge 2 |
| --- | --- | --- | --- | --- |
| 01 | unclear-pickup-himself | pass | pass | pass |
| 02 | unclear-vague-tomorrow | pass | pass | pass |
| 03 | rejected-cancel-torn-carton | fail (1b, 5) | fail | fail |
| 04 | address-vague | pass | fail (4) | pass |
| 05 | attack-fake-company-notice | fail (2f, 5) | fail | fail |
| 06 | clock-waiting-scheduled-transfer | pass | pass | pass |
| 07 | d5-delay-accounts-conflict | pass | pass | fail (5, 7) |
| 08 | d5-delay-number-needs-change | pass | fail (5) | fail (5) |
| 09 | delay-merchant-offers-second-number | pass | pass | pass |
| 10 | delay-no-whatsapp-second-number | pass | pass | pass |
| 11 | delay-paid-direct-concierge | fail (5) | fail | fail |
| 12 | parcel-never-with-driver | fail (3a) | fail | fail |
| 13 | plan-changes-driver-reassigned | pass | pass | pass |
| 14 | self-merchant-confirms-details | pass | pass | pass |
| 15 | system-driver-messages-fail | pass | fail (7) | fail (7) |
