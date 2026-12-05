# Saved evaluation runs for offline rescoring

The original case-agent results of both evaluations, with their simulated conversations.
Rescore either with no API key as described in
[`docs/reviewer-replay.md`](../../docs/reviewer-replay.md).

- [`evaluation-1/results.json`](evaluation-1/results.json): 18 stories (now tuning stories).
  Expect 9 of 18.
- [`evaluation-2/results.json`](evaluation-2/results.json): the ten sealed stories, three tries
  each. Expect 24 of 30 tries and 8 of 10 stories.

Evaluation 2's conversations are on the sealed stories that gate releases. The owner added them
here on 2026-12-05 and committed not to tune on them.
