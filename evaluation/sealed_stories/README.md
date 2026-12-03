# Sealed stories (evaluation 2 and the release gate)

Moved here from the workspace's `experiments/scorecard/fresh_held_out/` on 2026-12-03 (owner) so
the release pipeline (`docs/release.md`) needs no workspace access. Unchanged otherwise.

Ten stories written by Moustafa on 2026-11-30 from owner-approved outlines, for evaluation 2 of
the course claim (`latest/benchmark_dataset.md`, "Evaluation protocol for the course claim").

**Do not read these files while tuning the case agent.** Read only their names, labels and
scores. They are kept here, not in the app's stories folder, so they never enter
`--stories tuning`. Each was checked by one baseline A play only (no agent model).

Play them at evaluation 2 with:

```sh
uv run python -m wasel_runtime.evaluation final --live --story-folder evaluation/sealed_stories --stories all --tries 3 --parallel 11
```
