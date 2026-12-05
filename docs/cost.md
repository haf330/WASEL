# Cost, latency and the operating limit

How much a coordination case costs, how long it takes, and which limit changes how WASEL should
be run. Written 2026-11-30 for the course rubric (criterion 8), from recorded scorecard runs.

## Conditions

- **Agent:** the reworked case agent, `openai/gpt-6-luna` at medium reasoning through OpenRouter
  (`examples/coordination-decision.toml`), with the second reader unless stated.
- **Tasks:** the same 11 tuning stories each time (the set haf330 replays), 3 tries each (33 plays), in the
  simulated company; people are played by a model (`examples/scorecard-people.toml`).
- **Cost:** what the run recorded for the agent and the played people. **Cost per successful
  task** is the whole run's cost divided by the tries that passed, so failed tries are paid for.
- **Caution:** these runs were before 2026-11-30's delivery fix (app `46f1032`), which stopped
  some cancellation stories passing on an incomplete manager decision; the pass counts may be a
  little high. They are tuning stories, not the held-out set.

## Results

| Run | App | Plays at once | Passed | Run cost (USD) | Cost per successful task (USD) | Provider failures |
| --- | --- | --- | --- | --- | --- | --- |
| `f30c7d69` | `7534fd9` | 33 | 10 of 33 | 1.07 | 0.107 | 414 refused calls, 59 failed wakes |
| `18dbd680` | `7534fd9` | 11 | 17 of 33 | 0.94 | 0.055 | none |
| `17f77299` | `71169ba` | 11 | 25 of 33 | 0.85 | 0.034 | none |
| `82fcb4e1` | `8f4a512` (12 steps a wake) | 11 | 28 of 33 | 0.78 | 0.028 | none |
| `979bd33f` | `feae244` | 11 | 29 of 33 | 0.75 | 0.026 | none |

Evaluation 2 (2026-12-02, the 10 fresh held-out stories, 3 tries each, 11 at once, case agent
as at app `c8b45a3`): run cost USD 0.54 (agent 0.51, played people 0.03), 24 of 30 passed, so
**USD 0.023 per successful task**, with no provider failures. Summed from the run's saved
`results.json`; the grader's cost and the baselines are not included.

Submitted agent, release `2026-12-04` (2026-12-04, the same 10 sealed stories, 3 tries each, app
`72d8dbd`): USD 0.83 (agent 0.79, played people 0.04), 21 of 30 passed, so **about USD 0.04 per
successful task**, failed tries included. Summed from the `results.json` in the release's
`plays.tar.gz` on its GitHub Release; the judge's cost is not included.

Source: [`latest/case_agent_tuning_run_2.md`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/latest/case_agent_tuning_run_2.md) in the workspace. One play costs about USD 0.02 to
0.03.

**Baseline A** (today's practice in code, no agent model; run `87133bb0`, 37 tuning stories):
USD 0.0065 in all (played people only), but **2 of 37** pass. It is cheap because it hands every
case to the Branch Manager, whose time is the real cost.

## Latency

From the traces of 5 case-agent plays on this machine (small sample):

| Step | Median | 90th percentile | Longest |
| --- | --- | --- | --- |
| One model turn of the agent (136 turns) | 3.7 s | 7.4 s | 13.2 s |
| One check by the second reader (25 checks) | 3.1 s | 4.5 s | 9.3 s |
| One wake: reading the case, deciding, sending (36 wakes) | 21.5 s | 40.9 s | 50.4 s |

So a person usually gets WASEL's next message 20 to 40 seconds after they write. A whole story
(several wakes; the story clock skips the waiting) took about 3 to 4 minutes of computer time.

## The limiting condition, varied

**Plays at once (provider capacity).** Same app, same 33 plays: at 33 at once the provider
refused 414 of about 3,000 calls, 59 wakes failed, and only 10 passed, at USD 0.107 per success.
At 11 at once there were no refusals, 17 passed, at USD 0.055. Failed calls still cost money and
time, so overload **doubled the cost per success**. Recommendation: run at most about 11 cases'
model work at once on this account, and queue the rest. This is a measured limit for this
account, not the provider's published one.

**Steps per wake.** Raising the limit from 8 to 12 model turns (runs `17f77299` to `82fcb4e1`) did
not raise the cost (USD 0.85 to 0.78) and removed every "out of steps" stall (6 plays before, 0
after). Keep 12.

**Second reader.** Without it, run 3 passed 18 of 36 against 12 of 36 with the first reader; the
fixed reader passed 17 of 36 (run 4, USD 0.67). The no-reader runs' cost was only recorded for
two runs together (about USD 1.10), so the reader's own cost is not separated here.

## What this means for a recommendation

- At about **USD 0.03 per solved case**, model cost is small next to a staff member's time; it does
  not decide whether WASEL is worth using.
- **Reliability under load does.** Past about 11 cases at once the provider refuses calls and the
  pass rate falls; a queue keeps cost per success at its low value.
- **Latency** of 20 to 40 seconds per reply suits WhatsApp coordination; it would not suit a live
  phone call.
