# Evaluation evidence for the delivery-trigger fix

This walkthrough covers one scorecard fault found on tuning stories. All orders and people in the
evaluation are simulated.

## What went wrong

Baseline A sends the delivery problem straight to the branch manager. In run `ecaca926` on app
`d3b209b`, the tuning review recorded replies such as “Send it out once you tell me a time the
customer said works.” The reply left the delivery time unresolved. The run still showed the parcel
as Delivered because the story advanced on any recorded decision. Review identified seven false
passes among the nine passes on 37 tuning stories.

App `46f1032` changed the affected scripts to wait for the played manager's complete-decision
answer, identified by `used:<id>`. The scorecard can still record a decision when a reply is
incomplete. That alone no longer advances these scripts to Delivered. Baseline A's tuning replay
`87133bb0` passed 2 of 37. In a separate case-agent tuning replay (`7eb57f63`, app `e362ed6`), all
31 plays with a complete approval reached Delivered. One reply recorded as a changed decision,
“Then we still don't have an agreed attempt,” left the parcel undelivered.

These counts come from the team's recorded run summaries. The raw runs still need to be supplied
with the submission. The difference between 9 and 2 shows the effect of correcting the simulated
outcome for baseline A.

## Reproduce the check without model calls

From the app repository root, with Python 3.12 or newer and uv installed, run:

```sh
uv sync --locked
uv run pytest -q tests/integration/test_baselines.py -k 'delivers_nothing or reports_at_once'
uv run pytest -q tests/integration/test_evaluation_scorecard.py -k 'can_wait_for_either_of_two_answers'
```

The [baseline tests](../tests/integration/test_baselines.py) run the simulator with scripted
replies. With “Lift the cancel request. Send it once you have a time,” the summary records a
decision and the case remains open. With a complete, marked decision in the address-change story,
the case closes on Delivered. The [trigger test](../tests/integration/test_evaluation_scorecard.py)
also checks a story that accepts either of two complete answers and rejects an answer without a
time. These commands verify the state transitions independently of the saved run counts.
