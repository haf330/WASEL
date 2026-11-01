# Pickup coordination (Stage 3, first increment)

Local synthetic workflow, not production. Deterministic code only: no language
model, no merchant-facing reply, no WhatsApp, company or geography connection.

## What it does

`PickupCoordinator.request_pickup(context, pickup_reference)` handles one pickup
request for a recognized merchant (`AccountContext`; merchant accounts and
data-entry staff with current access):

1. Reads the merchant's pickup profile (pickup address and pickup branch) from the
   company through `CompanyPickupPort.read_pickup_profile`.
2. Reads the merchant's orders awaiting pickup through
   `CompanyPickupPort.list_orders_awaiting_pickup`. The company decides which orders
   count, including orders entered outside WASEL. WASEL cases are never used to fill
   an empty or failed read.
3. Chooses the recipient configured for the pickup branch, or the fallback.
4. Saves a claimed `PickupRequest` before sending, then sends one fixed English
   notice through the messaging port and records the outcome (`sent`, `failed` or
   `unknown`).

If a read fails (access denied, unavailable, invalid data, mismatched result), no
orders await pickup, or no recipient applies, the request is saved as `held` with a
reason and nothing is sent. A reference that already exists is returned unchanged:
a claimed, failed or unknown send is never resent automatically. A held request is
not retried; a later merchant request uses a new reference.

The notice lists the reference, merchant, pickup branch, pickup address and the
company order numbers, and starts with `SIMULATED - no real pickup` when the
policy is simulated. It makes no timing or scheduling promise.

## Configuration

Strict TOML settings map a pickup branch to one recipient, with an optional
fallback (see `examples/simulator.toml`). Duplicate branch mappings are rejected.

```toml
pickup_fallback_recipient = { channel = "whatsapp", recipient_reference = "synthetic:customer-service" }

[[pickup_recipients]]
branch_id = "fixture-branch"
recipient = { channel = "whatsapp", recipient_reference = "synthetic:fixture-branch-manager" }
```

## Storage

Application database schema version 6 adds `pickup_requests`
(`wasel_core.memory.pickups.SQLitePickupRequests`). Run `db-upgrade` for an older
synthetic database. Each save writes a metadata audit entry (`pickup.saved`).

## Simulator

Merchant fixtures in `examples/accounts.json` carry an invented `pickup` address and
branch. Simulator schema version 2 adds a synthetic entry source and pickup status
(`awaiting_pickup` or `collected`) to fake orders; older simulator files upgrade on
open and their orders become `awaiting_pickup`. These are simulator values, not
Talabetak statuses or rules.

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-portal-order --merchant fixture-merchant
python -m wasel_runtime --settings examples/simulator.toml sim-pickup-status --number SIM-NAMESPACE-000001 --status collected
```

HTTP paths `/v1/pickup/profile` and `/v1/pickup/orders` take a `PickupReadRequest`;
`SimulatorHTTPClient` offers `read_pickup_profile` and
`list_orders_awaiting_pickup` with the same failure mapping as other reads.

## Not implemented

Recognizing a pickup request in a merchant message, the merchant conversation and
its wording, extra packages, repeat-request policy, several pickup locations, and
any real company or WhatsApp adapter. No real Talabetak operation for either read is
known.
