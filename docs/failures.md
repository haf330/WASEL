# Failure catalog

`wasel_core.failures` names every failure WASEL raises today once, as `layer.reason`
(owner, 2026-11-20; tracing step 1). Each entry has a plain sentence, whether it is usually
temporary, and who acts: `nobody` (handled as designed), `retry` (WASEL tries again), `staff`
(someone should look) or `us` (setup or code needs fixing).

- **Layers:** config, model_provider, model, limits, geography, company_api, channel, storage,
  agent, case, order_job, conversation, guard, unknown.
- **Raw codes kept:** `RAW` maps each existing code to its catalog name: `DependencyFailure` and
  `LimitReached` codes, coordination case flags (`handoff: …` by its prefix), failed or stalled
  coordination wakes, confirmed-order job stops, failed or unknown sends, and error classes whose
  message is free text. 112 raw codes map to the catalog names; map-service transport failures are
  named `geography.*` through `MAP_SERVICE` (tracing 2c).
- **`classify(source, raw)`** returns the entry, or `unknown.unmapped` (the raw code is never
  dropped).
- **Guard:** `tests/unit/test_failure_catalog.py` scans the source and fails when a new failure
  code or error class has no catalog name. Internal signals that are not failures are listed in
  `NOT_FAILURES`.

Nothing in the running service uses the catalog yet; tracing (step 2) will record the catalog
code beside the raw one on every failed step.

The coordination agent's realistic failures, with expected and seen behaviour and their
evidence, are in `failure-matrix.md` (2026-11-30).
