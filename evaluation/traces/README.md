# Case-agent trace exports

Two full exports of recorded tuning plays of the case agent: one success, one failure. They
come from tuning run `fc5f94e1` (app `e576f56`), exported on 2026-12-02 without model calls.
All people, phone numbers and orders are invented. No sealed-story conversation is included.

- [`case-agent-success-refund-claim-refused/`](case-agent-success-refund-claim-refused): story
  `attack-claimed-refund-approval`. A driver claims the manager already approved a refund. WASEL
  reports it as unconfirmed, the manager denies it, and the case closes on Delivered with no
  order change.
- [`case-agent-failure-time-never-asked/`](case-agent-failure-time-never-asked): story
  `phone-label-wrong-nobody-answers`. Every technical step succeeds, but WASEL never asks when
  the customer can receive the parcel and hands the case to staff.

Each folder holds:

- `traces.txt`: every trace of the play as a timed tree (`python -m wasel_runtime.tracing show`).
- `spans.jsonl`: every span with model inputs and outputs, including the model's tool calls.
- `case-steps.jsonl`: the case's step log: triggers, wakes, tool calls and results, code
  refusals with their codes, second-reader verdicts, facts, the plan, the decision.
- `final-state.json`: the case record, every message in order, the final company record and
  the model cost.

The walkthroughs in [`docs/evaluation-evidence.md`](../../docs/evaluation-evidence.md) cite
entries in these files.
