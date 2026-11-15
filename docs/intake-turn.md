# Order-message turn (CR-4b step 2)

`wasel_runtime.intake_turn.run_turn(host, session, text)` runs one merchant message
through the order-entry model, proposal tools, semantic review, at most one repair,
and a final reply. The host supplies an `Intake` session, `conversation(session)`
returning its `SingleOrderConversation`, `view(session)`, `endpoint`, `intake_only`
and `routing_runtime`. This is the existing playground loop moved into the application;
it is not yet a standalone channel host or the application front-door task (step 3).

`Endpoint` checks the configured provider, price and zero-retention route before
model generation. At most six intake calls run per message. Geography has its own
12-call allowance. Output is capped at 2,400 tokens, request context at 48 KB.
Existing local guards and errors remain in place; exceeding a limit does not grant
permission to accept unchecked order data.

`IntakeUsage(path, ledger=None)` stores each attempt before dispatch and records the
provider's reported cost and token counts when it returns. Missing cost remains unknown;
an interrupted call stays reserved. There is no USD 2 spending limit (owner CR12).
With a `wasel_runtime.geography.usage.UsageLedger`, each attempt also reserves USD 0.06
before dispatch. Reservations are conservative cumulative bounds, not actual billed cost;
reported costs stay in the separate per-call record. Existing history is preserved.

The workspace playground uses an unlimited application ledger in live mode, separate
from geography and pickup ledgers. Its `--usage-ledger PATH` selects the file (default
`WASEL/data/intake-usage.sqlite3` from the workspace root); `--init-usage-ledger` explicitly
creates it once and refuses an existing file. Later starts omit the initialization flag.
An absent ledger or a ledger with a different limit stops startup before generation.
The per-call history remains at `scratch/intake-playground/usage.sqlite3`.
These files are local runtime data and must stay out of version control.

The pre-move loop was live-checked through the playground. After the move, the
existing offline playground tests and application tests pass; a short real-model replay
still needs its separate owner go-ahead under CR12. Real company and channel integrations
remain unverified. Draft restoration is implemented separately through
`SingleOrderConversation.save()/load()`; application task composition and timer are step 3.
