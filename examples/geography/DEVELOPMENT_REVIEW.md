# Contextual development pilot v1

Reviewed 2026-10-28 before resolver observations. `development.json` contains five
synthetic customer inputs from the reviewed development pool. They are development
cases, not held-out final acceptance. All have explicit caller country LB, no
clarification and no link. No customer wording contains instructions to the model.
All company areas, assignments, references and IDs are **invented test data**.
They do not establish Talabetak routes, coverage, definitions or permission.

| Case | Expected behavior and basis |
| --- | --- |
| dev-01 | Resolve Hamra/Ras Beirut using the combined Bliss Street/AUB Main Gate clues and the supplied TEST-P-BEIRUT / TEST-P-BLISS assignment. Exact bank building is unnecessary. [AUB directions](https://www.aub.edu/aboutus/Pages/campus.aspx) establish the gate/street/Beirut relationship. Do not move delivery inside AUB. |
| dev-02 | Unresolved: unnamed station, white corner building and floor supply no geographic anchor under this context. Locality/branch/route must remain unknown. This is input inspection, not a failed search. |
| dev-06 | Unresolved: Mansourieh alone is too broad to identify the intended place. Keep the supported town and its supplied TEST-P-METN / TEST-P-MANSOURIEH assignment as partial information. Routing certainty does not settle destination specificity. [ISF notice](https://isf.gov.lb/news/traffic-measures-in-mansourieh-on-the-coastal-road-in-dbayeh-and-along-the-waterfront-antelias-naqqach/) supports the area reference. |
| dev-17 | Unresolved route: the artificial applicable company definition supplies two route alternatives around Bahman sharing TEST-P-DAHIEH. Keep Haret Hreik and that branch; route remains unknown. This overlap is invented, not a real boundary. [MOPH Bahman record](https://moph.gov.lb/en/HealthFacilities/view/3/8/84572/bahman-hospital?facility_type=8) supports hospital/town relationship. Do not claim the Al Hadi building or `3arje` was independently located. |
| dev-19 | Resolve Sin el Fil/Horsh Tabet using the Habtoor vicinity and TEST-P-METN / TEST-P-HORSH definition. [Hotel owner](https://www.habtoor.com/en/10/divisions/hospitality) and [historical ESCWA hotel list](https://archive.unescwa.org/sites/www.unescwa.org/files/events/files/hotels-list-0417_0.pdf) support that reference. Exact Karam building is unnecessary; do not move delivery into a hotel. |

Accepted locality aliases are explicitly listed in the fixture. References require
correct status and specified fields but do not force a particular uncertainty
reason when several accepted reasons can accurately express it. They do not
unconditionally require a Google citation. Runtime claims still need supporting
information under the resolver rules. Returned source IDs must be genuine and
available; the evaluator does not independently prove every geographic claim.

The pilot makes one fresh run per input using one explicitly selected endpoint.
No provider fault is injected here. It does not verify the previous necessary-failure
mismatch, repeat consistency, all 20 development inputs, or the 30 final candidates.
Original prior suites/reports remain historical evidence. Freeze a separate reviewed
final set and screen with the final prompt/configuration before acceptance.

Current independent source limitations are real: exact buildings/directions are
customer statements. This pilot judges useful geography and the invented
assignments, not doorstep accuracy or real delivery-company performance.

`development-partial.json` selects the exact same dev-06 request/expectation for a
targeted regression after the v3 pilot exposed dropped supported fields. Its
request and geographic/company fingerprint are unchanged. Prompt v4 was checked
only on this one-case rerun; see [observed results](../../docs/geography-development.md).
