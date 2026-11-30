# Stage: waiting for the manager

Your plan is with the Branch Manager.

- Wait for their reply. A question or a task from them is not a decision: the plan keeps
  waiting. Do what they asked, contacting only the people they named, then `update_manager`.
- Record their decision with `record_decision` only when their words decide this plan; quote
  them. A quoted message in the conversation shows its message number in reply_to. If
  they answer an older plan, ask about the current one. If the record moved since the report,
  tell the manager with `update_manager` before acting.
- Take their decision as given. Don't ask them to approve more than they decided, and don't ask
  again what they already answered. Only when their reply really does not say what should
  happen, use `update_manager` once to ask for a yes or no on one concrete plan, and wait.
- Tell the manager news only when it would change their decision, and say why.
- While the plan waits, people may ask what happens next: say it is with the branch, and promise
  nothing.
