# The single service (SV1)

Owner decisions are in the workspace `service_build_plan.md` (parts P1–P3; A1, A2, A3, B1,
B2, C1). Simulator mode only. Offline-tested with scripted model answers; the service has
not yet been run with a real model.

## What it is

`wasel_runtime.service.Service(settings, endpoint=...)` builds and owns one running system:

- the application database (topics, held messages, orders, reviews, history and jobs: one
  SQLite file, schema 20);
- the front door with message bursts, and a check that the sender has an account;
- the order chat for each trusted sender (`wasel_runtime.order_host.OrderHost`);
- the background order worker with the result path and the single lookup after an unknown
  result;
- the draft, burst and worker timers, with `start()`, `stop()` and `health()`.

Until they join the service, coordination is absent (`NoCoordination`), pickup is not
offered, and there is no HTTP entry.

## Behaviour

- **Order path (A1).** Details are collected and confirmed in the chat. Geography and
  company creation happen after confirmation in the worker. The chat's geography is always
  "unresolved"; the worker uses the geography passed to the service, or unresolved.
- **Second-model review (A2).** On by default (`service.semantic_review`). The order
  conversation now runs the review with deferred geography when a reviewer is supplied; hosts
  that supply none behave as before. Not yet checked with a real model in this profile.
- **Accounts.** The sender's channel reference is resolved through the company accounts port
  on every turn. An unknown or denied sender gets one fixed bilingual sentence (A3) and
  nothing starts; any other account problem gets a fixed "try again later" sentence.
  Choosing between several merchants (data-entry staff) is not supported here yet.
- **Company.** The simulator's validation, creation and lookup are used, in process.
- **Unknown result (C1).** The follow-up lookup waits `service.lookup_wait_seconds`
  (default 60) and runs once.
- **Usage records (B1).** `serve` keeps model-usage records in `service.usage_directory`
  (default `usage/` beside the database): `calls.sqlite3` and `reservations.sqlite3`.

## Settings

Optional table in the runtime settings file:

```toml
[service]
usage_directory = "../data/usage"
semantic_review = true
lookup_wait_seconds = 60
worker_seconds = 1

[service.bursts]
wait_seconds = 7
longest_seconds = 30
```

## Running it

```sh
python -m wasel_runtime --settings examples/simulator.toml db-init
python -m wasel_runtime --settings examples/simulator.toml sim-init
python -m wasel_runtime --settings examples/simulator.toml serve --console
```

`serve` needs `OPENROUTER_API_KEY` (environment or `--credentials-file`) and makes paid model
calls for each order turn. `--console` talks to the service as one sender
(`--sender`, default the fixture merchant): `/order`, `/tap ID`, `/now`, `/health`, `/quit`.
Without `--console` the command runs the worker and timers until interrupted; nothing can
reach it from outside yet.

## Limits

- One service process per database: the turn lock is in-process.
- Several threads write to one SQLite file with a one-second wait and no hidden retry; the
  started-service test exercises this lightly, not under load.
- Jobs stopped for investigation have no recovery path yet.
- The existing workspace test chat still has its own composition.
