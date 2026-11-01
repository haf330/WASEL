# Pickup coordination (Stage 3)

Local synthetic workflow, not production. The company menu selects pickup; WASEL
does not detect pickup in free text. A language model reads the merchant's replies
in the confirmation conversation; deterministic code decides what is sent. No
WhatsApp, company or geography connection.

## What it does

`PickupCoordinator.prepare(context, pickup_reference)` handles one pickup request for
a recognized merchant (`AccountContext`; merchant accounts and data-entry staff with
current access). `send(draft, confirmation=..., notes=...)` sends it only after the
merchant confirms; `request_pickup` does both for a confirmation already obtained.

1. Reads the merchant's pickup profile (pickup address and pickup branch) from the
   company through `CompanyPickupPort.read_pickup_profile`.
2. Reads the merchant's orders awaiting pickup through
   `CompanyPickupPort.list_orders_awaiting_pickup`. The company decides which orders
   count, including orders entered outside WASEL. WASEL cases are never used to fill
   an empty or failed read.
3. Chooses the recipient configured for the pickup branch, or the fallback, and
   returns an unsaved `PickupDraft`. Nothing is saved or sent yet.
4. After confirmation, saves a claimed `PickupRequest` (with the confirming message
   and merchant notes) before sending, then sends one fixed English notice through
   the messaging port and records the outcome (`sent`, `failed` or `unknown`). A
   request without a confirmation cannot be claimed.

If a read fails (access denied, unavailable, invalid data, mismatched result), no
orders await pickup, or no recipient applies, the request is saved as `held` with a
reason and nothing is sent. A reference that already exists is returned unchanged:
a claimed, failed or unknown send is never resent automatically. A held request is
not retried; a later merchant request uses a new reference.

The notice lists the reference, merchant, pickup branch, pickup address and the
company order numbers, and starts with `SIMULATED - no real pickup` when the
policy is simulated. It makes no timing or scheduling promise. Merchant notes follow
under `Merchant notes (merchant statements, not in company records):`, quoted exactly
as the merchant wrote them.

## Merchant conversation

`wasel_core.pickup.conversation.PickupConversation` runs one conversation:

1. `start(context, reference)` prepares the request. A held request gets a fixed
   reply with the reason and closes. Otherwise WASEL shows a bilingual (English,
   Arabic) summary of the company records: order numbers and pickup address.
2. Each `receive(text)` asks the model for one proposal: `confirm`, `cancel`,
   `add_notes`, `unclear` or `off_topic`, with the merchant's language and a reply.
   Note kinds are `extra_packages`, `ready_time`, `different_location` and `other`.
3. Code checks the proposal before applying it. It must cite the merchant's latest
   message. `confirm` and `cancel` must quote words from that message. Every note
   must be an exact excerpt of it. Cancel, unclear and off-topic carry no notes.
   The reply's language is a preference only: a correct proposal is never rejected
   because its reply uses another language or script. Fixed replies follow the
   model's language label, except that a message written only in Arabic letters
   always gets them in Arabic. A conditional "yes" is kept as a note and asked again;
   a question WASEL cannot answer is pointed to customer service (instructions,
   checked live, not enforced by code).
   A rejected proposal is returned to the model with the problem, up to the
   configured correction limit; then WASEL replies that nothing was sent and asks
   again. A model or provider failure gets the same reply.
4. `confirm` sends through the coordinator; confirm and add notes in one message is
   allowed. Confirm, cancel and failure replies are fixed templates in English,
   Arabic or Arabizi; other replies are the model's, in the merchant's language.
   After confirm or cancel the conversation is closed and makes no model call.

Cancelling or not replying sends nothing; there is no timeout. An unconfirmed
conversation exists only in memory: a restart forgets it, and the merchant starts
again from the menu.

`wasel_runtime.pickup_conversation.live_conversation(coordinator, settings_path)`
uses the model in `examples/pickup-luna.toml` through OpenRouter. It has its own
usage ledger and diagnostics file and no spending limit; every call's upper bound and
every merchant turn are still recorded. It needs `OPENROUTER_API_KEY`. Initialize the
ledger once:

```bash
uv run python -m wasel_runtime.geography --settings examples/pickup-luna.toml budget-init
```

Live checks on invented conversations in English, Arabic and Arabizi × 3 runs
(2026-11-01) are recorded in the workspace; it is evidence for these cases, not a
production guarantee.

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

The company menu itself, the playground, saving unconfirmed conversations, expiry of
unconfirmed requests, final merchant wording and timing (P4), repeat-request policy,
several pickup locations, and any real company or WhatsApp adapter. No real Talabetak
operation for either read is known; how the company should handle a merchant's
different location is a question for Talabetak.
