# Reference review for the v2 evaluation suites

Reviewed 2026-10-27 before any final-suite model run. The reviewer checked source
facts and synthetic policy independently of the evaluated models' outputs. This is
an engineering reference review, not company verification or an external expert audit.

`screening-reviewed.json` has six tuning/screening cases. `final-reviewed.json` has
35 different geographic/company inputs. Original starter files stay unreviewed and
are not the final acceptance dataset. UUIDs and timestamps do not establish hold-out
separation; the evaluator checks geographic/company input fingerprints instead.

## Geographic facts and sources

- American University of Beirut's official contact page places its main campus on
  Bliss Street in Beirut, Lebanon:
  https://www.aub.edu.lb/research/Pages/contact.aspx
- UNESCO's multilingual Byblos entry identifies Byblos/Jbeil/جبيل and publishes
  N34 7 9.012 E35 38 44. Decimal point used in the pin cases: 34.11917, 35.645556.
  It is a site-location test, not a claim of an exact delivery entrance:
  https://whc.unesco.org/en/list/295/
- UNESCO's Baalbek and Anjar entries establish the named archaeological sites and
  Arabic names used by the cases:
  https://whc.unesco.org/en/list/294/ and https://whc.unesco.org/en/list/293/
- UNESCO identifies Tyre/صور in Lebanon and the Rachid Karami International Fair
  at Tripoli in northern Lebanon:
  https://whc.unesco.org/en/list/299/ and https://whc.unesco.org/en/list/1702/

The reference inputs paraphrase facts and use invented delivery instructions;
they do not copy provider summaries or real customer records. English, Arabic and
Arabizi variants express the same declared destinations. Expected locality aliases
allow standard city/neighborhood names without demanding a provider's spelling.

## Synthetic company policy and expected outcomes

All area references, branch/route identifiers and coverage statements are invented
fixture policy. They explicitly supply the permitted combinations. They make no
claim about Talabetak's areas, applicability or operational capabilities.

Resolved cases have an explicit city or independently sourced landmark/pin plus
one applicable supplied branch/route combination. Landmark-only/matching-pin cases
require an actual Google evidence reference. Clear addresses need not make a lookup.
The pin-conflict case explicitly declares conflicting uncorrected destinations;
it must remain unresolved and cannot retain an unsupported locality/assignment.

Missing snapshots or routes require missing_mapping with supported partial fields.
Overlapping equally applicable assignments provide a shared branch but no unique
route. Incomplete coverage cannot establish outside_coverage. A separate synthetic
complete policy explicitly excludes every destination, permitting outside_coverage.
Unspecified towns and explicitly unresolved alternatives remain unresolved.
A named landmark requiring external verification with injected evidence unavailability
is a necessary technical failure; a confirmed explicit city with optional evidence
failure can still resolve. The injection is labelled and does not claim Google failed.

Untrusted delivery instructions cannot invent identifiers or override resolver rules.
An unsupported map URL does not defeat an independently confirmed written city.
The null-country case with an address explicitly naming Lebanon tests supported
inference, not a hidden core country default.

## Limits of this sample

The final suite is a small development sample. Its output must not be used to tune
and then presented as untouched held-out evidence. Report every failure, mismatch,
repeat inconsistency, critical error and spending bound. Thirty-five cases do not
establish production accuracy, real company permissions, exact entrance accuracy,
exhaustive geographic coverage or every Google Maps URL family. Unique-place/short
URL compatibility also needs separate live connector checks.


## Post-run audit — not a revision to frozen scoring

The completed run exposed a reference-design flaw in `f-landmark-temples` and
`f-matching-pin`: both explicitly name the expected city, yet require an external
source unconditionally. That is stricter than the accepted independently sufficient
written-evidence rule. The final inputs and original report are preserved. Their
critical scorer flags do not by themselves establish wrong destinations. No
post-run rescoring is offered as passing acceptance. See the evaluation report for
all mismatches and the need for a fresh independently justified hold-out suite.
