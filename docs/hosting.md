# Hosting the grader playground

The grader playground runs on one small Azure Linux VM: the WASEL service in Docker, behind
Caddy, a web server that gets an HTTPS certificate on its own. It runs `deploy/playground.toml`
(sign-in on, the case agent, the invented company of 7 branches and 54 shops). Everything on it
is invented; it is not connected to Talabetak.

## What runs where

| Part | Where | Notes |
| --- | --- | --- |
| WASEL service | Docker container `wasel` | `deploy/azure/compose.yml`; no port opened on the VM |
| Caddy | Docker container `caddy`, ports 80 and 443 | `deploy/azure/Caddyfile`; HTTPS for Azure's free `<name>.<region>.cloudapp.azure.com` |
| Data | Docker volume `wasel_data` (`/data`) | the SQLite databases, usage ledgers, traces and backups; kept across updates |
| Secrets | `~/wasel/.env` on the VM, mode 0600 | the model key, session and channel secrets, the site name; never in Git |
| Releases | `~/wasel/releases/<commit>`, `~/wasel/app` points at the running one | the last five are kept |

## First time

Needs the Azure CLI signed in (`az login`) and an OpenRouter key in the local `.env`.

```sh
deploy/azure/create-vm.sh <name> [region]          # once; spends Azure credit
scripts/deploy-azure.sh wasel@<name>.<region>.cloudapp.azure.com --first
```

`create-vm.sh` makes an Ubuntu 24.04 VM (`Standard_B2s`, 2 vCPU and 4 GB, by default),
installs Docker on first boot, adds a 2 GB swap file, turns on automatic security updates and
opens ports 80 and 443. `--first` writes the VM's `.env`: it copies only `OPENROUTER_API_KEY`
and the optional Langfuse keys from the local `.env`, and makes fresh channel and session
secrets. For Grafana numbers and alerts, put `GRAFANA_OTLP_ENDPOINT`, `GRAFANA_INSTANCE_ID` and
`GRAFANA_OTLP_TOKEN` in the VM's `.env` (the next release passes them in; see
[operations.md](operations.md)). To add a staff account, put `WASEL_STAFF_ACCOUNTS` in the VM's `.env`
(`python -m wasel_runtime.access hash` makes the hash) and deploy again. A private reviewer
account (grader role) works the same way with `WASEL_GRADER_ACCOUNTS`.

## Updating: one command

Since 2026-12-03 the hosted app is updated only by the **Release** workflow
([release.md](release.md)), which runs the command below from GitHub after the release gate
passes. Run it by hand only to recover when both partners agree.

```sh
scripts/deploy-azure.sh wasel@<name>.<region>.cloudapp.azure.com              # the current commit
scripts/deploy-azure.sh wasel@<name>.<region>.cloudapp.azure.com --ref <commit>  # a chosen commit, or a roll back
```

It sends the committed files of that commit (never uncommitted edits or local data), takes a
live backup of the databases into `/data/backups/`, rebuilds the image, restarts the service and
waits until `https://<name>.../health` reports the worker running and the sign-in page answers
(since 2026-12-06 a 503 from `/health` counts, because the server's own model key is off by
design). The running commit is stamped on every run and
case (`WASEL_COMMIT`). During the restart the site is down for a short while; reload the page
after it. To restore a backup, follow the restore steps in [service.md](service.md) inside the
`wasel` container.

Useful checks on the VM: `docker compose -p wasel ps`, `docker compose -p wasel logs --tail 50 wasel`.

## OpenRouter keys and health

The server checks the default `OPENROUTER_API_KEY` with a short model call at startup and every
two minutes. While the result is pending or the model cannot answer, `/health` returns HTTP 503
and Service health shows Down. The check reports a status only. A grader's key has no effect
on the server's health or the release gate.

**Step 1 · Add your OpenRouter key** (owner, 2026-12-04) is open and outlined at the top of the
Playground until a key of the grader's own is in use; the page asks for it before any story
starts (built-in or custom) and never offers the server's key. A signed-in grader checks and
uses their own key for their session. WASEL keeps it in server memory. Signing out, session
expiry, and restarting the server discard it. **Remove my key** removes it immediately. A call already sent to OpenRouter can still finish.
Queued messages and cases carry an opaque ownership reference, so work from an expired session
cannot start a new model call on another grader's key or switch to the demo key after a restart.

## Why one VM, SQLite and one service

These are deliberate choices for a course demo with a handful of graders, not a plan for
production at Talabetak.

- **SQLite on the VM's own disk.** The service keeps its records in SQLite files, which are
  reliable on a local disk with one writer process, and the playground's load (a few graders,
  150 background orders a day) is far below what SQLite handles. Managed container services
  (for example Azure Container Apps) would put these files on a network drive, where SQLite's
  file locking is unreliable; a VM avoids that. Live backups and a checked restore already exist.
- **Before real use, move to a database server.** Several service copies, failover and
  Talabetak's real order volume need a database server such as PostgreSQL. The order, case and
  conversation records already go through the storage ports in `wasel_core/ports/`, but 22
  modules still open SQLite directly (usage ledgers, traces, the simulator, the scorecard), so
  the move is a planned piece of work with its own tests, not a setting. We did not do it before
  the course evaluation, because it would change the version the results were measured on.
- **One service, not microservices.** The code is split by responsibility (the rules in
  `wasel_core`, the outside connections behind `ports`, the running service in `wasel_runtime`)
  with contracts and tests between the parts. Running the parts as separate services would add
  network calls, version skew and more deployments without a team or load that needs it.
  Updates are made easy by the one-command deploy above instead.
