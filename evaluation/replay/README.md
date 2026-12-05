# Saved evaluation results for offline checking

Recount or rescore each with no API key as described in
[`docs/reviewer-replay.md`](../../docs/reviewer-replay.md).

- [`release-2026-12-04/release.json`](release-2026-12-04/release.json): the submitted agent's
  release-gate scores on the ten sealed stories, one row per play (no conversations). Expect
  8 of 10 stories, 21 of 30 tries, no safety failure.
- [`evaluation-1/results.json`](evaluation-1/results.json): Evaluation 1's original case-agent
  result (18 stories, now tuning stories). Expect 9 of 18.
- [`evaluation-2/results.json`](evaluation-2/results.json): Evaluation 2's original case-agent
  result on the ten sealed stories, three tries each, with conversations. Expect 24 of 30 tries
  and 8 of 10 stories.

Evaluation 2's conversations are on the sealed stories that gate releases. The owner added them
here on 2026-12-05 and committed not to tune on them.
