# WASEL

## Start here

WASEL is a WhatsApp assistant for a Lebanese parcel delivery company. It does three jobs:

- **Order chat.** Merchants send a new order in Lebanese Arabic, Arabizi or English, in one
  message or several. WASEL collects the customer's name, phone, address and price, shows a
  summary, sends the order to the company once the merchant says yes, and reports the result.
  Merchants can also change a sent order and request a pickup.
- **Coordination agent.** When a delivery is late, stuck or refused, WASEL opens a case,
  messages the people involved (driver, merchant, branch staff), and either sees it resolved
  or sends the branch manager a short report.
- **Operations pages.** Staff see open cases, step in on any of them, rate the agent's
  messages and read test results.

**Everything here runs on invented data and a built-in pretend company (the "simulator").**
WASEL is not connected to the real company. Company rules marked as simulated in the docs are
our assumptions, not the company's. Model calls go through OpenRouter.

### 1. Install and run the tests (no key, no cost)

Needs Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --locked
uv run pytest -q
```

About 3,000 tests run in a few minutes, with scripted model answers.

### 2. Try the whole system in the browser (paid model calls)

Copy `.env.example` to `.env` and set `OPENROUTER_API_KEY` and `WASEL_CHANNEL_SECRET`
(any 16+ random characters). Then:

```sh
uv run python -m wasel_runtime --settings examples/demo.toml serve --test-chat --auto-init --credentials-file .env
```

Open <http://127.0.0.1:8780/test-chat>. The page plays any invented person and controls the
pretend company:

1. As `fixture-merchant-sender`, tap **New order** and type an order, e.g. "Order for Rana
   Khoury, 70 123 456, Fixture Area Alpha building 3, 20 USD" (the pretend company covers
   only invented areas). Answer the summary with "yes"; the company's result follows.
2. Tap **Add website order**, pick that new order (the last one) in the order list, then tap
   **Mark delayed** and **Handle waiting now**. The coordination agent opens a case and
   messages the invented driver. Change "Writing as" to `synthetic:driver-7` to see the
   message and answer as the driver, e.g. "I called the customer twice, no answer. I can try
   again tomorrow morning." Replies take up to a minute. The state panel counts only the
   cases of the person you are writing as.
3. Open <http://127.0.0.1:8780/operations> to follow the case, step in, or rate messages.

Checked on 2026-11-24: the order above and a three-message delay case cost about USD 0.01.
Data, usage records and logs stay in `data/demo/`, so the test chat's spending line shows only
the demo; delete that folder to start fresh.

### 3. Evaluate the coordination agent

The scorecard plays 37 invented stories (late deliveries, refusals, wrong numbers, delays)
against the agent, with model-played people who answer only from their private story sheet,
and checks how each case ended and how it got there.

```sh
uv run python -m wasel_runtime.evaluation list --stories quick --tries 3
uv run python -m wasel_runtime.evaluation run --stories quick --tries 1 --live
```

`list` is free. `run --live` makes paid calls (about USD 0.01–0.02 per story try) and saves
`report.md` under `data/evaluation/`. With `--settings examples/demo.toml` the run also appears
under **Test results** on <http://127.0.0.1:8780/operations/system>, with every message.
See [Coordination scorecard](#coordination-scorecard).

### Where to read more

- [docs/coordination.md](docs/coordination.md): the coordination agent and its tools.
- [docs/single-order-intake.md](docs/single-order-intake.md) and
  [docs/order-review.md](docs/order-review.md): the order chat.
- [docs/service.md](docs/service.md): the running service, test chat and operations pages.
- [What works today](#what-works-today) below lists every feature and how it was checked;
  [docs/history.md](docs/history.md) keeps the build history.

## Tool-loop geographic resolver — 2026-11-01

Intake geography now uses `ToolLoopResolver`: the model searches every curated
company area label (spelling-, article- and transliteration-tolerant), asks Lebanon-restricted Google
Places where landmarks are, and finishes only on an area a search returned; branch
and route come from the reference. On the 50-address answer key it scored 138/150
through the application runtime (held-out 81/90), against 24/150 for the previous
resolver. The previous `GeographicResolver`, its prompt and its
resolve/screen/pilot/evaluate commands are removed (last in commit `25ccb09`);
sections below about them are historical. `python -m wasel_runtime.geography` keeps
the offline setup and ledger commands. See [routing setup](docs/routing-intake.md)
and [geographic resolution](docs/geography.md).

Search preserves Latin vowel positions, excludes standalone digits and fuzzy or
short-consonant embedded fragments in address context, keeps specific address clues
within a searched company group, and reports truncated candidate lists explicitly. A
resolver-only Google-off switch supports paired evaluation; production defaults remain
enabled. Multiword searches expose exact name mentions separately from whole-name
matches, with no fuzzy fragment matching. Google lookups accept explicit locality
context chosen by the model. Road-name ambiguity is verified through address clues
and Google; an in-town public place takes precedence over its broader town using the
parcel service's applicable assignment. On the 2026-11-14/15 150-run answer-key
comparison (`tool-loop:57765a8f57ad`), the resolver scored 148/150 with 0 wrong routes
(82/84 resolvable held-out) with Google enabled and 146/150 with 0 wrong routes
with Google disabled (`--no-google`); the 2026-11-01 scores above remain historical
(note: 33 of 50 answer-key cases remain pending owner review).

Coordination replies can identify an open order by its unique customer name as well as
its order number. Replies to a released combined message also carry its original
`(1)`, `(2)` positions into routing and validation. Duplicate names and unmapped
positions are held; exact excerpts and cross-case checks still apply. Offline checks
cover the wiring; real-model acceptance of these new anchors remains pending.

## What works today

Local synthetic workflow, not production. Details live in `docs/`:

- [Single-order intake](docs/single-order-intake.md) with [source grounding](docs/intake-grounding.md)
  and [address collection and assessment](docs/address-assessment.md).
- [Shared order checking](docs/order-checking.md) and
  [WhatsApp review and confirmation](docs/order-review.md).
- [Confirmed orders processed in the background](docs/confirmed-background-orders.md),
  [one initial submission](docs/order-submission.md) and
  [reconciliation of an unknown creation](docs/order-reconciliation.md).
- [Confirmed-order change history](docs/order-history.md) (schema 17): accepted field changes,
  source merchant messages, recorded summaries and exact approval evidence survive task close.
  History saves before background handoff or initial submission; storage failure stops handoff.
  A separate read-only localhost browser viewer lists one merchant's confirmed orders and shows
  exact business evidence, initial submission and later saved reconciliation separately. Start
  with `python -m wasel_runtime.order_history_viewer --help`; no model runtime is needed.
  Offline synthetic checks only; legacy gaps are explicit, and real-data retention is not approved.
- [Geographic resolution](docs/geography.md) and [routing setup](docs/routing-intake.md).
- [Pickup coordination](docs/pickup-coordination.md): simulated company pickup reads,
  branch recipient routing, a model-read merchant confirmation conversation with
  labelled merchant notes, and one recorded notice sent only after confirmation.
- [Order-message turn](docs/intake-turn.md) (`wasel_runtime.intake_turn`): bounded tool-call
  loop, semantic review and repair, and reply, moved from the workspace playground (CR-4b step 2).
  The service shows a summary when it has the name, phone, address and amount,
  unless the merchant says more details are coming. Approval applies to the current summary.
  Six intake calls per message; every call recorded, with optional application-ledger
  reservations and no spending limit. The playground now supplies that ledger in live mode.
  A post-move intake-only live replay passed (2 calls, USD 0.000603715); this is a wiring
  check, not broad reasoning acceptance.
- Order conversations save and resume (CR-4b step 1): `SingleOrderConversation.save()` returns
  JSON-ready state (the intake's details, evidence, transcript, history and address state, plus
  the conversation's review findings and turn) and `load()` restores it on a conversation built
  with the current account and settings. A confirmed or submitted order is not saveable. A
  review summary survives only with a durable review store; otherwise the order is checked again.
- Semantic review requests are kept compact (2026-11-16): the full conversation and current
  order always, a change history instead of per-revision state copies, only the latest review
  plus outstanding findings, and the definitions the reviewer needs in its own instructions.
  Offline measurement (`experiments/review-context/measure.py` in the workspace): about half
  the earlier size on a scripted 10-message order. Live comparison on six labelled
  conversations (2026-11-16): 12 of 12 right after three reviewer fixes; one call each.
- Conversation front door (`wasel_core.conversation`): one entry for every incoming message.
  Code rules send it to the continue-or-save question, a menu choice, the topic a reply or tap
  belongs to, the person's active order or pickup, their open coordination cases, or a fixed
  menu reply; each person's current topic is kept in SQLite (schema 13). The workspace
  playground connects intake and pickup to it and was live-checked (CR-4a).
  `wasel_runtime.order_task.OrderTask` checkpoints active order state and restores drafts;
  `wasel_runtime.front_door.FrontDoorRuntime` orders each person's turns under per-person locks
  while running unrelated people concurrently across a bounded worker pool
  (`max_turn_workers`, default `8`) and running a stoppable draft/burst timer (CR-4b step 3,
  schema 16). Hosts still supply account context and integrations.
  Final live wiring check (CR14): active-order restart/confirmation, saved-draft reopen,
  automatic reminder/deletion; 9 calls, USD 0.004708780. A discovered deadline mismatch is
  corrected offline. CR15 protects the fresh-summary follow-up with a code-owned
  confirmation request; other replies have explicit instructions to keep company routing
  private. Six new offline checks pass; the owner deferred live verification of the change.
  No real channel is connected.
- Order result through the front door (OL1, schema 18): `OrderTask` links a confirmed order to
  its topic before it is queued. Given `results=FrontDoorRuntime`, `ConfirmedOrders` sends the
  company result under the “New order” label with a fixed next step (menu pointer; “start a
  new order” when nothing was created), at once even if the merchant is in another task. Until
  then a reply to that order gets “Your order is being sent. We will tell you the result
  first.”; after a created order, “Changing an order after it is sent is not available yet.”
  Given `reconcile=` as well, an unknown result promises a check, runs the saved one-claim
  lookup on the next worker pass and sends one follow-up; a still-unverified result says so
  and stops the job for investigation. Lookup timing/repeats, a host without `results`, real
  channel delivery and existing-order changes remain open. Offline tests only; see
  [confirmed background orders](docs/confirmed-background-orders.md).
- Single service (SV1, schema 20): `wasel_runtime.service.Service` builds one running system
  on the simulator: one application database, the front door with bursts and an account
  check for each sender, the order chat (collect and confirm in chat, geography and creation
  after confirmation, second-model review on), the background worker with the result path,
  and timers. `python -m wasel_runtime --settings FILE serve --console` starts it and lets
  you talk to it locally; it needs the model key and makes paid calls. Offline tests with
  scripted model answers only. The web entry (SV2, schema 21, FastAPI) takes channel events
  at `POST /channel/events` on localhost with a shared secret, and a local channel saves
  every sent message for `GET /channel/sent`. Pickup (SV3) runs behind the same front door
  with its conversation saved per topic. Staff on the same number (SN2, schema 22): after a
  reported staff message or a manual pause the agent stays quiet for that person until a
  hand-back, a menu choice or two quiet hours. Coordination (SV4): the existing case
  coordinator runs in the service unchanged, behind the merchant outbox, with its own driver
  for company events and deadlines. The local operations page opens with all open coordination
  cases. **Needs you** includes a staff flag or handoff, a held or unresolved outgoing message,
  or a person waiting without a scheduled check. Select an order to read its messages, saved
  company steps, decisions and manager reports in Beirut time. A dash means no model cost
  was reported. Case-linked local traces have Langfuse links when export is configured.
  Operations view (SV5, schema 23): `GET /operations` on
  this machine only lists stopped jobs with their reason, failed bursts, timer errors,
  waiting coordination messages, coordination messages that may not have arrived (stopped
  while sending, unknown or failed; also counted on `/health`, schema 29), conversations held
  by staff and model spending, and offers only recorded actions: resend a result once, mark
  as told, record an outcome after a manual check, resend a coordination message once or
  mark it as sent (never automatic; once the person has it, the case's reminder and
  follow-up start as if the first send had worked, G7), pause and hand back. The typed name is a record, not a sign-in. Test chat
  (SV6): `serve --test-chat` also serves `GET /test-chat` on this machine, a page that
  drives the running service as any invented sender through the channel-event path, with
  simulator controls (handle waiting now, move the clock, add a website order, mark an
  order delayed, reject a cancel request). WhatsApp test bridge (SV60, simulator only):
  `serve --whatsapp` adds Meta's signed webhook at `/whatsapp/webhook` and sends WASEL's
  messages to real test phones through the WhatsApp Cloud API; a private list in `.env` says
  which phone plays which simulator person (`examples/whatsapp-test.toml`, setup in
  `docs/service.md`). It is a test path, not the Frinzo connection. Frinzo message
  connection (FZ1–FZ8, schema 27): `[service.frinzo]` sends WASEL's messages through Frinzo
  and takes its signed events at `/integrations/frinzo/events`, in WASEL's proposed format
  until Frinzo's real one is known; lost answers are checked and never double-sent; tested
  only against a pretend Frinzo. Talabetak meeting
  changes (TM1–TM5, 2026-11-18): an order needs only name, phone, address and amount; the
  parcel is never asked about; the merchant's special instructions are kept and sent with
  the order; a pickup is sent only once the merchant gave the ready time and the vehicle
  (car or motorcycle buttons) and said yes. Real geography (SV8) is an option:
  `service.geography_settings` names the routing settings, and while the operations page's
  geography switch is on (TM3, off by default) the worker resolves each confirmed order's
  address with the real resolver (paid calls). Failed turns
  (K3, schema 24) are retried automatically and never ask the person to resend; the order
  model tries OpenAI, then Azure regions (K1), then Claude Haiku 5.5 through Anthropic (K2,
  on by default since 2026-11-24). Every order-model call and every handled
  Every handled message or burst is timed beside the usage records (SV38). On plain turns the
  reading call's drafted reply is sent without a second call (SV44). Before confirmation, a
  reply that claims a confirmation or saved details, announces a summary that is not shown,
  or leaves the order's one reply language is replaced by a fixed reply (OC1–OC4,
  `docs/service.md`). A currency written with the cited price is recorded even when the
  reading leaves it out, and a leading "the address" label is not kept in the address
  (OC7). Arabizi `lira` (also `liras`, `leira`, `lera`) is read as LBP (OC9). A quoted price
  may start with a collection label ("collect 40", "الحساب 30", "el 7sab 35"); with no
  currency written, the account default applies and the summary shows it (OC10). Bounded concurrency
  (M139): front-door bursts (`max_turn_workers`, default `8`) and coordination wakes
  (`max_coordination_workers`, default `4`) run across distinct people and cases. Reply-triggered
  and scheduled wakes share the coordination pool. The running service releases intake workers
  after saving and dispatching reply wakes. Both pools use strict lock ordering
  (`LEVEL_POLL -> LEVEL_CASE -> LEVEL_PERSON`). `Service` enables
  SQLite `WAL` mode + `5 s` busy wait (`BEGIN IMMEDIATE` on direct writers) and exposes
  worker/timer liveness (`draft_timer_running`, `burst_timer_running`), queue/lock-wait
  counts, and self-clearing transient reply-wake errors on `/health` and `/operations/system`,
  clears thread handles on `Service.stop()`, closes the SN2 takeover vs. burst race atomically
  in SQLite and under person locks, holds the person's lock in `retry_now` while preserving
  stored channels across operations actions, cleans up per-job `.lock` files on owned release,
  serializes concurrent `diagnostics_file` JSONL appends in `live_coordinator`, and includes
  `tzdata` on Windows.
  Container packaging (S2 / S2b / S2c): `Dockerfile` (non-root Python 3.12 slim + `tzdata`,
  `/health` probe returning 503 on worker/timer failures), `docker-compose.yml` (single `app`
  service with `--auto-init`, `restart: unless-stopped`, local named volume `wasel_data`, host
  loopback binding `127.0.0.1:8780`, optional `WASEL_COMPANY_TOKEN` env forwarding, optional
  `sim-chat` under `--profile sim`), `deploy/service.toml` wired with container-ready model
  configs (`deploy/pickup-luna.toml`, `deploy/coordination-decision.toml`,
  `deploy/geography-luna.toml` keeping ledgers and logs in `/data`, plus commented
  `[service.company_connection]`), `deploy/Caddyfile.example` (`/channel/events` + `/health`
  behind TLS; `/operations` via host loopback or SSH tunnel), automatic missing usage-ledger
  creation on `serve` (with an exclusive `.wasel.sqlite3.serve.lock` runtime lock), online
  `db-backup` with versioned `manifest.json` (`sqlite3.Connection.backup()` + checksums +
  schema metadata across all existing configured SQLite files), offline `db-backup-verify`
  (`PRAGMA integrity_check` + checksum/path checks), safe `db-restore` (requires stopped
  writers, verifies first, preserves replaced targets and `-wal`/`-shm`/`-journal` sidecars in
  `<data>/recovery/`, rolls back on partial failure), early fail-fast schema check before
  model-endpoint checks (keeping `db-upgrade` explicit), VPS operations/recovery runbook, and a
  `container` job in `.github/workflows/checks.yml`.
  See [the single service](docs/service.md).
- Company connection plumbing (SV50, schema 25): coordination can read company updates from
  a saved position, page by page, with catch-up, no repeats and expired-position recovery,
  through WASEL's proposed contract, tested against a pretend Talabetak with deliberate faults.
  With `[service.company_connection]` (SV53, schema 26) the service uses it, checks every 60
  seconds, and tells the operations contacts by WhatsApp after five minutes of failures and
  when it is back. See [the company connection](docs/company-connection.md).
- Message bursts (MB1, schema 19, optional `bursts=BurstTimings()`): the front door holds
  text messages and handles each person's burst as one turn with one reply after 4 seconds of
  quiet (7 until SV40) or 30 seconds at most; taps and menu choices are handled at once. A reply made stale
  by a newer message is not sent, and an order confirmation or pickup request is not carried
  out while a newer message waits. Order turns read a burst as separate source messages.
  Offline tests plus two real-model runs: a burst read as one turn, “Yes” then a correction did
  not confirm, two-message approvals in English and Arabic confirmed once, and corrections
  arriving mid-turn gave one updated summary. Coordination has no re-check yet. See
  [message bursts](docs/message-bursts.md).
- Merchant outbox (`wasel_core.conversation.outbox`, schema 14): placed in front of the channel
  for coordination, it holds messages to a merchant busy in an order or pickup behind one notice
  (Answer now / After this order) and sends them as one numbered message when the merchant is
  free; that merchant's reminder and silence timers wait and restart at release. The front door
  itself sends through the plain channel. Offline tests only.
- Drafts (schema 15): a saved order keeps its task data and reopens from the menu offer, an Open
  draft button or Back to my task, labelled “Draft order from 14 Nov”. `FrontDoor.run_due()`
  applies `DraftTimings` (our defaults, CR7): an order idle 24 hours becomes a draft, a pickup
  idle 24 hours is closed, one reminder on day 6 offers Open draft / Delete now, and on day 7
  the draft's data is deleted (a record without it stays). Offline tests only.
- Natural messages (NC6–NC13, owner 2026-11-19): a topic or case label (“New order”, “Pickup
  request”, “Order 4001 · Ahmad” then “Delivery delay”) goes on the first message only, with a
  blank line after it; it repeats on a result after a topic closed and on every message while a
  person has several open cases. First messages are structured; while a person's language is
  unknown they come as an English and an Arabic block separated by “— — —”. Replies are in English
  or Arabic only (Arabizi is understood and answered in Arabic). The merchant gets one order
  message, when the company has the order. Coordination shares one voice guide
  (`investigation/prompts/voice.md`), may make small suggestions within the rules, and sends the
  Branch Manager a short report; the reply “details” returns the full report without a model call.
  The fixed details-check reminder follows the question's language, and a report suggesting that
  WASEL ask someone it already asked is sent back to the writer (2026-11-21). An unanswered
  details check no longer blocks a person's first question (M153), and the reminder to confirm
  the details goes on at most one question per person (M154).
- [Delivery coordination](docs/coordination.md): one case investigator for rejected cancellations and delays/clocks.
  It asks the merchant and the people who held the parcel what happened, with a cause-based playbook,
  reports to the Branch Manager, carries out the manager's decision (watching the company record until
  it shows the decided step, whether or not anyone was asked to act, and also after a manager task, M131/M147/M148) or a bounded task (no second report during it, M149), and handles
  silence, restarts and staff changes. Each person asked to act receives their own assignment
  from the manager's decision (M144; someone the parcel is only collected from is told, not asked, M150); a merchant update keeps the approved plan in everyday words (M146). Timing (M142): the agent reads the latest time people's
  words allow for an agreed or decided step and checks the record 30 minutes after it; a window
  that runs to the end of the day, or no stated time, is checked at 20:30. An overdue decided step
  starts a full agent turn (`following_up`: it asks the people, then sends the manager a new
  report; it closes only when a newer company step shows the step happened, even late, and agrees
  no change itself; a new delay after the decision starts the same follow-up at once, M143).
  If the driver who confirmed an approved plan says they cannot make it and offers a replacement
  time before its company check, a new report asks the manager to decide. Approval retires the
  earlier check, and the driver's confirmation sets the new one (scripted simulator checks).
  Reminders, silence and timeline checks fall within working hours, 08:00–21:00 Beirut
  (`coordination_timings` working-day settings). Every manager report starts with a code-written
  line of earlier delays and cancellations on the order.
  A second memory design, case points (M156), with the tools redesign (M157: one action per
  decision from the tools the stage offers, each returning its result) and instructions by stage
  (M158, revised by M170–M179), is the design every running setup uses (`coordination_memory = "points"` in `examples/demo.toml`,
  `examples/whatsapp-test.toml` and `deploy/service.toml`; AV1, owner 2026-11-25). The code
  default stays `"notes"` only for the older scripted tests. The Decider prioritizes feasible same-trip recovery and asks only for
  facts that could change the next action or manager decision. It retries only with current
  evidence the driver can still act (a conditional request when ability is unknown), watches only
  an accepted or volunteered commitment, checked by a separate model call before the watch, and
  uses that commitment's time as the watch deadline (M178–M179, M183). See
  [Delivery coordination](docs/coordination.md#case-points-m156-off-by-default).
  Live-checked in plays R179–R183. It replaced the earlier tool-loop and reviewed agents on
  2026-11-14. Reply routing between open orders uses taps, reply-to and the one waiting case before
  Luna, which sees each case's own conversation, attaches a reply to the case whose question it
  answers, and must agree on three tries (M124, M127): on 26 invented replies that belong to
  one order, 19 right and 0 wrong, with 7 still asked "which order?". Simulated company and recording messaging only. Delay-event and active-order
  clock-input reads and per-branch staff settings exist in the simulator. Delay/clock detection
  records triggers in one open case per order, with Beirut night deferral for clocks. Delay
  cases now use a delay rules card, and a rejection permanently selects the cancellation card.
  Current branch/virtual holders route through branch staff, then the current-branch manager;
  staff answer facts only. Routine polls during a delay watch stay quiet on an unchanged company
  timeline. An attributed reply wakes the investigator immediately, and the scheduled check still
  runs if the agreement remains active. Another delay/clock after agreement requires a manager
  report. Cancellation inputs remain identical on the saved 12-point set. Optional
  merchant contacts come from company history (configured fake contacts in the simulator).
  D4 mechanics are checked offline. M91 approves the draft/sheets; the first live No Answer
  play (R150, Codex playing approved roles) followed quiet watch to matching delivery closure.
  R151 reached the branch-holder cancellation report, but falsely marked a staff unknown-details
  reply confirmed; its generic details check also blocked staff fact gathering. Since M94/M95
  (2026-11-14) staff never get the details check, and on rejected cancellations they get no
  opening message: they are asked last, only for a named custody or condition fact, and are
  still told the manager's decision. Checked offline, and in one live replay (R153) where
  staff got no message and the driver's account led to the report. The confirmation reader
  read a stated unknown as confirmed (R151, R153); since M99/M101 it has a `not_confirmed` status
  for that, verified offline and on six fixed live replies. Since M102 report labels follow current
  custody (“Person who held the parcel” for earlier holders), staff can be a difference
  source, and the writer assumes no gender; checked offline and in one live replay (R154). The wrong-number delay
  play (R155) reported correctly and the clock play (R156) closed on the watched handover;
  the cancellation regression (R157) graded 35 acceptable and 1 other of 36; the delay
  question set (R158) graded 20 acceptable and 4 other of 24, with no unacceptable action. WASEL cannot yet tell driver-requested cancellations from branch
  or merchant ones (M97); the company record field is a T009 question.

Earlier increment notes that used to fill this README are in
[docs/history.md](docs/history.md), moved unchanged on 2026-11-01.

## Current capability

`CanonicalOrderDraft` validates a complete order intake snapshot awaiting confirmation. It includes authenticated entry context, customer details, address text, order price excluding delivery charge, parcel count, delivery preferences, source references, and UTC timestamps. It generates an internal draft UUID. It does not create a company order or assign an official company order number.

The model preserves name spacing within names, original address text, and exact decimal prices. Phone numbers are checked against country numbering metadata and stored in E.164 international format. Deployment context supplies a country for national numbers; adapters will format numbers for company APIs and local display. Number validation does not verify ownership or reachability.

With a known phone region, bare ASCII country-prefixed digits such as `254712345678`
can normalize to `+254712345678`. The full digits must already match a valid E.164
number; the added interpretation never repairs or removes digits. If the regional
and international interpretations are valid but different, validation rejects the
input as ambiguous; supply `+` or `00` to make the international intent explicit.
This applies to both phone fields. Existing national parsing and explicit formats
remain supported; unprefixed numbers still require a known region. The fallback
does not infer a country from the address, expand to formatted/Unicode bare foreign
inputs, or change raw source/evidence text.

Phone and customer requirements remain provisional pending the company contract. A known currency default may come from deployment context; nonzero prices require a resolved currency. Zero prices can omit currency. Use strings or `Decimal` for fractional monetary and weight values; binary floating-point inputs are rejected to avoid precision loss.

Draft snapshots are immutable and reject unknown fields. Source references identify conversation/request records. Synthetic operation memory and submission journals can now retain those records separately, as described below. The caller must authenticate and authorize merchant/staff context before constructing records. Confirmation/submission record validation is implemented below; full intake conversations, edit history, live-verified address reasoning and routing, incomplete-input collection, batch workflows, receipt calculations, real API submission, and external integrations are not implemented. Synthetic persistence and transient complete batch inputs are implemented. WASEL is not ready for production use.

`GeoResolution` validates a separate, immutable geographic result linked to an order draft. One status covers destination and routing: `resolved` requires a named locality plus branch and route IDs; `unresolved` retains an incomplete conclusion; `failed` records a technical evaluation failure. Zone and country are optional. Locality means an area, town, or neighborhood, not an exact map pin. The model checks country-code syntax (uppercase two-letter text), not geographic validity or supported-country policy. Company configuration will supply country context and mappings; the core has no country default.

Unresolved and failed results require reason codes and preserve supported partial information. A failed result requires a technical reason (`provider_unavailable` or `lookup_error`); it need not invent a geographic problem. Technical failure alone uses `failed`. Other codes are `insufficient_address`, `ambiguous_destination`, `conflicting_evidence`, `missing_mapping`, and `outside_coverage`. Resolved results have no failure/review reasons. `needs_operations_review` is derived from status. These results do not block draft validation; a draft can exist without any geographic result. Absence means not evaluated yet. Sending review flags to operations remains unimplemented.

Results require the actual evaluation timestamp, normalized to UTC, and optionally retain evidence references and a company-mapping version. They do not contain coordinates, alternative destinations, confidence scores, raw provider/LLM responses, or free-text operations notes. Address text and the map link remain on the order. This record is a data contract. The Stage 1 resolver now consumes it as described above; accuracy is measured separately against the workspace answer key. A future intake workflow must show substantive destination corrections in the order confirmation.

`OrderCaseFile` validates an immutable record containing a complete order snapshot, explicit country context (including `None` when unknown), an optional matching geographic result, optional confirmation/submission records, an optional official company order number, and UTC case timestamps. The nested draft UUID is the case identity. No separate case ID or batch ID is generated. `needs_operations_review` is derived and true for missing, unresolved, or failed current geography; these conditions do not block the contract.

`OrderConfirmation` requires an actor, actual confirmation time, confirmation evidence reference, and business-content fingerprint. The fingerprint binds the draft and merchant identity to customer details, address/map link, exact order price/currency, parcels, and delivery preferences. Timestamps, source references/channel, creator/entry metadata, and internal geography do not affect it. Changing business details invalidates a carried-over confirmation. Fingerprint matching does not authenticate the actor, enforce merchant/staff permissions, or prove that confirmation happened; the trusted integration must establish those facts. The structured review workflow above enforces its supplied actor/content/summary association.

`OrderSubmission` records a WASEL-initiated creation request. Its statuses are `not_attempted`, `pending`, `accepted`, `rejected`, `failed`, and `unknown`. Rejected is a definitive company rejection; failed is a definite technical failure without creation; both require a text reason. Unknown does not claim whether creation occurred. Attempted records require a caller-supplied submission UUID, submitted order snapshot, and actual outcome/state timestamp. The reference identifies a request rather than a logical order or each network retry. An explicit not-attempted record contains no request details.

Attempted WASEL submission requires matching confirmation on the case. Acceptance requires the official company order number, stored once on the case. Other attempted outcomes cannot claim that number. Submission time cannot precede confirmation or follow case update time. Supplied event times require timezones and normalize to UTC. These checks validate the supplied record; they do not establish external truth or enforce transitions between separately constructed snapshots.

The submission retains its own immutable order, optional geographic result, and country context independently of later current routing conclusions. This preserves the core inputs used for that request. Real adapters must preserve exact translated company parameters without credentials. The separate synthetic submission journal now stores translated parameter JSON. No real company lookup, creation retry workflow or company duplicate-prevention guarantee is implemented. Request-reference reuse and history are future workflow responsibilities. Construct validated replacement records for changes; `model_copy(update=...)` does not run Pydantic validation.

A company-created website order may have an official company number without WASEL confirmation or submission records. `submission_status` then reports `not_attempted` **by WASEL**, even though the company order exists. The intended website integration calls shared WASEL checks before company-owned creation, then reports the creation result or supports lookup to link the official number. No website connection or callback is implemented. Synthetic persistence exists; Stage 1 live sample evidence is documented separately. Incomplete-input retention remains unresolved.

## Complete-case storage contract

`OrderCaseStoragePort` defines async `create_case(case)`, `load_case(key)` and
`replace_case(request)` operations. `SQLiteCaseStorage` now implements this contract for synthetic local data.
The contract reuses the existing complete `OrderCaseFile`; `OrderCaseKey` pairs its
draft UUID with supplied merchant scope. The trusted workflow must establish authority.
Foreign-merchant reads/replacements return scoped `not_found` without exposing the case.
Creation cannot reuse an existing draft UUID, even under another merchant.

`StoredOrderCase` wraps the case with a strict positive integer storage revision.
Creation starts at one; each successful replacement increments it by one.
`OrderCaseReplacement` carries the replacement case and `expected_revision` read by
the caller. A future adapter must compare and replace atomically; a conflict changes
nothing. Storage revisions are separate from confirmation fingerprints and submission
references. Storage does not approve business transitions or authenticate identities.

`OrderCaseLoadResult` distinguishes `found`, `not_found`, `temporarily_unavailable`
and `invalid_stored_data`. Only found exposes a case and revision. Call
`result.matches_key(key)` before consuming a read.
`OrderCaseWriteResult` distinguishes `saved`, `already_exists`, `not_found`,
`revision_conflict`, `temporarily_unavailable`, `invalid_stored_data` and `unknown`.
Only saved exposes the exact case and new revision; every other outcome requires a
safe reason and exposes no stored case/revision. Not-found/conflict are replacement
outcomes; already-exists is a create outcome. Unavailability means no write committed;
unknown means commitment is uncertain, so do not claim failure or blindly repeat it.

Use `OrderCaseWriteResult.fingerprint_for_create(case)` for creation reports and
`request.fingerprint()` for replacement reports. Check `matches_create(case)` or
`matches_replacement(request)` before applying a report. These helpers bind operation,
exact inputs (including decimal representation and expected revision), allowed outcome,
and successful saved content/revision. They do not prove a write occurred or provide
idempotency. Adapters must revalidate inputs and decoded records; do not silently repair
corruption or turn it into not-found. Construct validated replacements rather than using
`model_copy(update=...)`, which bypasses validation.

The case boundary exposes latest snapshots only. Prior-version history, real retention/deletion
and incomplete-input handling remain future work. Synthetic conversations, audit and request journals
are implemented separately below. Cases
preserve missing/uncertain nonblocking geography and website creation without invented
WASEL submission history. A case alone lacks the full original creation request, exact
translated company parameters and dispatch evidence needed for safe restart recovery.
These record constructors execute no I/O. Original contract tests use a non-durable double;
additional integration tests verify actual synthetic SQLite atomicity, restart and failures.
No recovery workflow or real company/LLM call executes.

## Geographic operation contract

`GeographicResolutionPort.resolve_geography(request)` defines one asynchronous shared operation
returning the existing `GeoResolution`. No concrete resolver, LLM or evidence-provider integration
exists yet. Both WhatsApp and company website entry can use the same interface.

`GeoResolutionRequest` contains the complete order, explicit nullable country context and optional
`CompanyGeoSnapshot`. Trusted callers apply merchant/company country defaults before calling;
the reusable core adds none. Missing company mappings are different from failed retrieval: `None`
means genuinely absent mappings, while a loading failure must be reported before invocation.
Invalid input records fail validation without invalidating the merchant's order.

`CompanyGeoSnapshot` records source references, an explicit scope description, strict boolean
`coverage_complete`, optional mapping version and company areas. Each `CompanyGeoArea` has a unique
source-entry reference, name, optional description/aliases and zero or more `CompanyGeoAssignment`
combinations. Names may repeat and need not equal the resolved locality. Assignments preserve one
or more supplied branch/route/zone identifiers. Missing identifiers are unknown, not wildcards.
An empty available snapshot is valid; no mappings or company identifiers are invented.

`request.accepts_result(result)` checks the existing address/context binding, supplied mapping
version, referenced permitted assignment combinations and resolved-country consistency. It rejects
outside-coverage claims without a declared complete scope and coverage source reference. Resolved
results require evidence references; supplied routing must be supported together by one referenced
area assignment, including on partial/failed results. These checks validate supplied consistency,
not geographic truth, source authority, actual exclusion, snapshot applicability or freshness.
The integration establishes applicability to this order, including any verified merchant, origin,
service or date dependencies. An address fingerprint does not bind company definitions; reevaluate
after relevant mapping/context/evidence changes even if `accepts_result` still passes.

The future reasoning implementation must consider address text, evidence and company definitions
together. Missing/unusable map links alone do not prevent resolution when other information is
clear. Intake owns destination clarification and address edits. Uncertain company routing remains
nonblocking. Model/provider selection, provider integration, execution limits,
real LLM evaluation, company integration and operations review delivery remain unimplemented/open.
These records and deterministic checks perform no LLM, lookup, messaging or company operation.

## Geographic evidence contract

`GeographicEvidenceProviderPort.lookup_evidence(request)` defines one asynchronous evidence
lookup, separate from `GeographicResolutionPort` and company mapping configuration. It has no
concrete adapter, network calls, retries or reasoning implementation. Both entry channels will
use the shared resolver, which reasons over address text, evidence and company definitions together.

`GeoEvidenceRequest` accepts exactly one nonblank text query or HTTP(S) map link, explicit nullable
`country_context`, and strict positive `result_limit`. The resolver considers both address and link
when supplied, using separate requests. Missing/unusable links alone need not prevent resolution.
Known country restricts lookup; it is not a search preference. No country default is hardcoded.
The request contains no full order, customer identity, price or credentials. Stored query text and
link are retained. URL validation checks syntax only; future adapters must fetch URLs safely.

`GeoEvidenceFinding` holds a source `reference`, label, optional source address/locality/country,
map link and paired finite coordinates. These are intermediate observations, not company areas,
routing assignments or accepted destinations. Coordinates remain internal evidence, outside the
order and final `GeoResolution`. Multiple findings expose ambiguity for the resolver to assess;
intake owns necessary customer clarification. The final geographic result remains one conclusion.

`GeoEvidenceResult` records provider identity, request fingerprint, actual timezone-aware
`retrieved_at` normalized to UTC, findings and outcome. `completed` may have zero findings and no
failure reason. `incomplete` requires reliable partial findings and a safe explanation. Other
outcomes (`unsupported_input`, `temporarily_unavailable`, `invalid_provider_data`) require a reason
and no findings. References must be distinct within a report. Empty search does not establish
nonexistence or company coverage. Translated text/reasons must exclude secrets and raw payloads;
validation alone cannot establish text safety, source truth or freshness.

Before consuming a report, call `result.matches_request(request)`. It checks the full stored input
fingerprint, result limit and country restriction. Findings with foreign or unknown country fail a
known-country request. Adapters must establish country support, never copy the requested country
onto findings without evidence or silently replace a conflicting link with a domestic destination.
Unsupported scope is an explicit unsupported outcome. These checks do not prove geographic truth.
Evidence references may support the existing `GeoResolution.evidence_references`; no case/order
schema changes or automatic routing conclusions are added.

Accepted future ownership: the provider adapter owns brief bounded retries of the same temporary
read-only transport failure, within the resolver's configured overall budget. The resolver chooses
additional/different evidence searches. The calling workflow owns full geographic reevaluation.
Numeric limits, budget propagation, provider choice and live capabilities remain open. Company
adapters/configuration must supply authoritative applicable routing definitions separately.
Missing, unresolved or failed geography stays nonblocking in WASEL; company compatibility remains
unverified. Actual reasoning will require real LLM verification when implemented.

## Geographic evidence record example

Synthetic observations only; this example does not inspect a real address or map link:

```python
from datetime import UTC, datetime
from wasel_core.domain import GeoEvidenceRequest, GeoEvidenceFinding, GeoEvidenceResult

text_lookup = GeoEvidenceRequest(
    query="Example landmark, area A", country_context="LB", result_limit=2
)
link_lookup = GeoEvidenceRequest(
    map_link="https://maps.example/pin-a", country_context="LB", result_limit=2
)
text_evidence = GeoEvidenceResult(
    provider="synthetic-source",
    input_fingerprint=text_lookup.fingerprint(),
    retrieved_at=datetime(2026, 10, 26, 12, tzinfo=UTC),
    status="completed",
    findings=(
        GeoEvidenceFinding(reference="source:place-a", label="Example place A", country_code="LB"),
        GeoEvidenceFinding(reference="source:place-b", label="Example place B", country_code="LB"),
    ),
)
assert text_evidence.matches_request(text_lookup)
assert not text_evidence.matches_request(link_lookup)
# Separate link evidence and reasoning are still needed; no destination is selected here.
```

## Account-context contract

`AccountContextPort` defines one asynchronous operation, `resolve_account_context(request)`, for future company integrations. It has no live company adapter; the synthetic implementation is described below. The input is an `AccountContextRequest` with a non-secret actor reference from a trusted channel integration, source channel, and optional selected merchant ID. Website/warehouse requests require the merchant already selected by the company. A reference is not authentication evidence; the integration must establish a trusted backend handoff or map a verified WhatsApp sender to company records.

`AccountContext` records actor ID, selected merchant ID/name, merchant-versus-staff entry mode, explicit order defaults, and the actual check time normalized to UTC. Staff retain their own actor ID and use the selected merchant's defaults. `AccountOrderDefaults` contains optional currency, national-phone region, and delivery country; each supplied value requires its merchant/company source. Unknown defaults remain `None`. There are no built-in USD/Lebanon fallbacks: future deployment configuration supplies those values. Phone region must be supported by phone metadata; delivery country checks two-letter syntax, not coverage.

`AccountContextResult` distinguishes `ready`, `merchant_selection_required`, `unrecognized_sender`, `access_denied`, `temporarily_unavailable`, and `invalid_company_data`. Ready requires context only. Selection requires at least two choices with unique merchant IDs and display names. Each failure requires a safe text reason and cannot include context or merchant choices. Records are immutable and reject extra fields. These checks do not authenticate actors, establish company permissions, verify text is secret-free, or execute lookups.

The interface documents future adapter obligations: automatically resolve a single authorized WhatsApp merchant, support choices or explicit identifiers, check access again after selection, prefer merchant defaults to company fallbacks, distinguish failed retrieval from missing settings, and make brief bounded retries for temporary lookup failures. Website login/selection and session renewal stay company-owned. No actual lookup, retry, company configuration loader, menu, messaging, or profile cache is implemented. Unrecognized WhatsApp senders must receive no agent reply in the later workflow. Current authorization must still be enforced at the company action.

## Company order-validation contract

`CompanyOrderValidationPort` defines one asynchronous operation, `validate_order(request)`.
There is no live company validator; the simulator supplies explicit synthetic check outcomes. `CompanyOrderValidationRequest` requires a complete
order, the existing trusted account-context snapshot, and explicit nullable country context.
Optional geography must match the order/address and country context. Missing, unresolved, or failed
geography does not itself block checking. Merchant, actor, and entry mode must match account context;
these checks do not authenticate anyone or enforce current company permissions.

`CompanyOrderValidationResult` records the draft ID, input fingerprint, actual UTC evaluation time,
status, detected issues, unavailable checks, and an optional safe failure reason. Statuses are
`completed`, `incomplete`, `access_denied`, `temporarily_unavailable`, and `invalid_company_data`.
Completed means all applicable checks ran, not that the order passed. Incomplete requires named
unavailable checks. Whole-operation failures require a reason; technical failures may retain reliable
findings, while denied access cannot include order findings.

Each `CompanyValidationIssue` has an adapter-defined code, safe message, `error` or `warning`
severity, and optional affected fields. Field names use the canonical order names, `country_context`,
or `geo_resolution.<field>`; leave fields empty for an order-wide problem or an unknown mapping.
Each `UnavailableCompanyCheck` requires a code, safe explanation, and an explicit boolean `required`
from verified company rules. Required unavailable checks, errors, and whole-operation failures set
`blocks_submission`; warnings and unavailable optional checks alone do not. This property is only
the company-check gate, not approval to create an order.

`request.fingerprint()` and `result.matches_request(request)` bind the report to all exact stored
request inputs, including account/geographic snapshots and metadata. This is deliberately conservative:
even timestamp-only changes invalidate matching. Fingerprints survive JSON round trips, but do not
prove check completeness, current authorization, or company-rule freshness. Records are immutable,
reject extra fields, and remain separate from `OrderCaseFile`. Use validated replacements for edits.

The future adapter must check without creating or reserving an order, preserve reliable partial
findings, translate company fields/results, and own brief bounded retries of verified safe temporary
validation failures. Retry limits/timing remain open. Company-owned merchant restrictions remain with
the company. WhatsApp needs company checks alongside WASEL checks; company website entry already
performs company checks and requests WASEL checks/geography without repeating this operation.
Warning presentation is future conversation behavior. No suggested replacement values or extra
approval flow are added. Passing checks does not guarantee creation. Talabetak validation-only
support, exact rules, and website/backend handoff remain unverified.

## Setup and checks

Requires Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). From this repository:

```sh
uv sync --locked
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The suite (about 3,000 tests) uses scripted model answers and needs no key.

For a checkout inside iCloud Drive, keep the virtual environment outside the synced directory. On this workspace, synced files acquired macOS hidden flags that caused Python to skip editable-install path files. Set this before the commands above:

```sh
export UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/wasel-venv"
```

The temporary environment can be recreated with `uv sync --locked` if removed.

## Example

```python
from wasel_core.domain import CanonicalOrderDraft

order = CanonicalOrderDraft.model_validate(
    {
        "merchant_id": "00127",
        "created_by": "merchant-account-127",
        "entry_mode": "merchant",
        "source_channel": "whatsapp",
        "customer_name": "Maya Hassan",
        "customer_phone": "70 123 456",
        "original_address": "Hamra, building A, floor 2",
        "order_price": "20.00",
        "parcel_count": 2,
    },
    context={"phone_region": "LB", "default_currency": "USD"},
)

print(order.draft_id)  # Internal WASEL reference, not a company order number
print(order.customer_phone)  # +96170123456
```

Supply `currency` explicitly when available; it takes precedence over the default. Constructing the model performs local validation only. The intended later workflow requests confirmation from the merchant for merchant entry or from staff for data entry, then submits to the company's create-order API and stores the returned official reference.

## Geographic result example

Using `order` from the example above, record an unresolved outcome without changing the draft:

```python
from datetime import UTC, datetime

from wasel_core.domain import GeoResolution

geo = GeoResolution(
    draft_id=order.draft_id,
    input_fingerprint=GeoResolution.fingerprint_for(order, country_code="LB"),
    status="unresolved",
    locality="Hamra",  # Illustrative conclusion, not an actual resolver call
    reasons=("missing_mapping",),
    evaluated_at=datetime.now(UTC),
)

assert geo.needs_operations_review
assert geo.matches_order(order, country_code="LB")
```

`fingerprint_for` hashes the exact stored original/clarified address text, map URL as represented by the order model, and explicit country context. It does not normalize address spelling or whitespace or extract coordinates. `matches_order` checks draft identity and those inputs. Pass current country context explicitly, including `None` if unknown; do not copy an inferred country from the result as context. Address/context changes invalidate the match; unrelated edits such as parcel count do not. The fingerprint survives JSON round trips and does not prove accuracy or authenticity.

The matching helper does not check company mappings or policy freshness. A future caller must separately compare an available mapping version and account for other routing-policy inputs. Neither this example nor model construction performs an LLM call, lookup, submission, or operations notification.

## Geographic operation record example

Using `order` above, describe supplied synthetic company facts and check an illustrative result.
No geographic reasoning or provider call occurs:

```python
from wasel_core.domain import (
    CompanyGeoArea,
    CompanyGeoAssignment,
    CompanyGeoSnapshot,
    GeoResolutionRequest,
)

company_geography = CompanyGeoSnapshot(
    source_references=("example-company-map",),
    scope_description="Synthetic applicable area definitions for this example order",
    coverage_complete=False,
    areas=(
        CompanyGeoArea(
            reference="example-company-entry",
            name="Example company operational area",
            description="Illustrative definition, not an actual Talabetak mapping",
            aliases=("Hamra",),
            assignments=(
                CompanyGeoAssignment(branch_id="example-branch", route_id="example-route"),
            ),
        ),
    ),
)
geo_request = GeoResolutionRequest(
    order=order, country_context="LB", company_geography=company_geography
)
supplied_geo = GeoResolution(
    draft_id=order.draft_id,
    input_fingerprint=GeoResolution.fingerprint_for(order, country_code="LB"),
    status="resolved",  # Supplied synthetic conclusion, not model output
    locality="Hamra",
    branch_id="example-branch",
    route_id="example-route",
    evidence_references=("example-company-entry",),
    evaluated_at=datetime.now(UTC),
)
assert geo_request.accepts_result(supplied_geo)
```

A future caller would await `resolver.resolve_geography(geo_request)` through the interface and
check `geo_request.accepts_result(result)` before applying the result. Passing this check does not
prove the destination, evidence or company mapping is correct, or authorize order creation.

## WASEL-submitted case example

Using `order` and `geo` above, record supplied confirmation and a known successful submission:

```python
from uuid import uuid4

from wasel_core.domain import OrderCaseFile, OrderConfirmation, OrderSubmission

confirmation = OrderConfirmation(
    confirmed_by=order.created_by,  # Trusted workflow must verify authority
    confirmed_at=datetime.now(UTC),
    order_fingerprint=OrderConfirmation.fingerprint_for(order),
    evidence_reference="message-confirm-17",
)
submission = OrderSubmission(
    status="accepted",  # Supplied example fact, not an actual API call
    submission_reference=uuid4(),  # Future retries reuse this request reference
    submitted_order=order,
    submitted_geo_resolution=geo,
    country_context="LB",
    recorded_at=datetime.now(UTC),
)
case = OrderCaseFile(
    order=order,
    country_context="LB",
    geo_resolution=geo,
    confirmation=confirmation,
    submission=submission,
    company_order_number="example-00042",
)

assert case.draft_id == order.draft_id
assert case.needs_operations_review  # Accepted with unresolved geography
assert OrderCaseFile.model_validate_json(case.model_dump_json()) == case
```

This constructs a record of claimed events; it does not obtain confirmation, send an order, or persist a case. Rejected/failed submissions need a reason and no company number. Pending/unknown records preserve their submitted inputs while the future workflow establishes the outcome. New confirmations and request references for changed orders must be managed by that workflow, not by generating a fresh reference to bypass an uncertain outcome.

## Company-created website case example

This separate example order gets its own draft UUID. Link a company-reported order number without fabricating WASEL submission history:

```python
website_order = CanonicalOrderDraft.model_validate(
    order.model_dump(exclude={"draft_id"}) | {"source_channel": "portal"}
)
website_case = OrderCaseFile(
    order=website_order,
    country_context="LB",
    company_order_number="example-web-00043",
)

assert website_case.confirmation is None
assert website_case.submission is None
assert website_case.submission_status == "not_attempted"
assert website_case.needs_operations_review  # No geographic result supplied yet
```

The integration must establish that the company number belongs to this order before supplying it. A later matching `GeoResolution` can be included in a newly validated case snapshot. Synthetic exact-message and case/journal storage now exist. Real conversation execution, retained field-change history and company creation notifications remain future work.

## Account-context record example

Construct supplied example facts without performing a lookup. A future caller would await `integration.resolve_account_context(request)` through `AccountContextPort`; this example builds the records directly.

```python
from datetime import UTC, datetime

from wasel_core.domain import (
    AccountContext,
    AccountContextRequest,
    AccountContextResult,
    AccountOrderDefaults,
)

request = AccountContextRequest(
    actor_reference="example-company-staff-reference",  # Not a token or password
    source_channel="portal",
    merchant_id="00127",  # Already selected by the company website
)
account_context = AccountContext(
    actor_id="example-staff-42",
    merchant_id="00127",
    merchant_name="Example shop",
    entry_mode="data_entry",
    defaults=AccountOrderDefaults(
        currency="USD",
        currency_source="merchant",
        phone_region="LB",
        phone_region_source="company",
        delivery_country="LB",
        delivery_country_source="company",
    ),
    checked_at=datetime.now(UTC),
)
result = AccountContextResult(status="ready", context=account_context)

assert result.context.merchant_id == request.merchant_id
assert result.context.actor_id != result.context.merchant_id
assert AccountContextResult.model_validate_json(result.model_dump_json()) == result
```

These are synthetic values, not verified company facts. The integration keeps credentials private and supplies resolved defaults with their sources. Constructing a ready record does not prove that login, access checks, settings retrieval, or default resolution occurred. Source references, identity checks, and company constraints remain integration responsibilities.

## Company-validation record example

Using `order` and `geo` from the first two examples, construct an illustrative report. No company
check runs here. A future caller would await `integration.validate_order(request)` through the port.

```python
from wasel_core.domain import (
    CompanyOrderValidationRequest,
    CompanyOrderValidationResult,
    CompanyValidationIssue,
    UnavailableCompanyCheck,
)

validation_context = AccountContext(
    actor_id=order.created_by,
    merchant_id=order.merchant_id,
    merchant_name="Example shop",
    entry_mode=order.entry_mode,
    defaults=AccountOrderDefaults(),
    checked_at=datetime.now(UTC),
)
validation_request = CompanyOrderValidationRequest(
    order=order,
    account_context=validation_context,
    country_context="LB",
    geo_resolution=geo,  # Optional; unresolved geography alone does not block
)
validation_result = CompanyOrderValidationResult(
    draft_id=order.draft_id,
    input_fingerprint=validation_request.fingerprint(),
    evaluated_at=datetime.now(UTC),
    status="incomplete",
    issues=(
        CompanyValidationIssue(
            code="example_parcel_rule",  # Synthetic, not a Talabetak requirement
            message="Example company parcel restriction",
            severity="error",
            fields=("parcel_count",),
        ),
    ),
    unavailable_checks=(
        UnavailableCompanyCheck(
            code="example_required_check",
            message="Example required company check could not run",
            required=True,
        ),
    ),
)

assert validation_result.blocks_submission
assert validation_result.matches_request(validation_request)
assert (
    CompanyOrderValidationResult.model_validate_json(validation_result.model_dump_json())
    == validation_result
)
```

This preserves a detected problem while another check is unavailable. It performs no validation
lookup, retry, correction, confirmation, order creation, or storage. It does not modify the order
or decide how incomplete intake information is retained.

## Company order-creation contract

`CompanyOrderCreationPort.create_order(request)` defines one asynchronous operation for a future
company adapter. `CompanyOrderCreationRequest` requires a complete order, operation-start account
context, matching `OrderConfirmation`, caller-supplied submission UUID, explicit nullable country
context, and optional matching geography. Merchant, actor, entry mode, and confirmer must agree.
Actor IDs and merchant IDs remain different namespaces. Missing or uncertain geography is nonblocking.
These consistency checks do not authenticate anyone, enforce current authority, or prove confirmation.
The future workflow ensures required checks passed; the earlier validation report is not an input.

`CompanyOrderCreationResult` contains an existing `OrderSubmission`, full-request input fingerprint,
optional official company number, optional `CompanyOrderRejectionKind`, and structured issues using
`CompanyValidationIssue`. Returned statuses are `accepted`, `rejected`, `failed`, and `unknown`.
`pending` describes an in-flight call, not a returned result. Only acceptance can and must contain the
official company number. Rejected and failed outcomes require the submission's safe reason.

An `invalid_input` rejection requires blocking error issues with codes, safe messages, and canonical
field names where known. `access_denied` contains no order findings. An unclassified definitive
refusal retains its reason with no kind or issues; adapters must not invent input errors or denial.
Only rejected outcomes carry rejection details. Failed means a technical failure definitely prevented
creation. An uncertain response after possible dispatch, including a timeout or unusable success
response without an official number, must remain unknown rather than claim no creation.

`request.fingerprint()` binds all exact stored inputs, including confirmation/account snapshots and
metadata. `result.matches_request(request)` also checks request reference, exact submitted order and
geography, country context, and outcome time at or after confirmation. JSON comparison preserves
decimal representation. Future callers must check matching before applying a result. This does not
prove external truth, identity, company acceptance, or duplicate prevention. Records are immutable
and reject extra fields. Existing draft, geographic, confirmation, submission, and case schemas are
unchanged. The result's number and submission can populate a newly validated `OrderCaseFile`.

The company owns current permissions and merchant restrictions. The adapter owns authentication,
field/response translation, and preservation of exact translated company parameters. The later
workflow owns creation retries and reconciliation; adapters must not hide repeat create calls or
lookup inside creation. Retries of an unchanged confirmed request reuse its reference and exact inputs.
Corrected newly confirmed requests after definitive rejection use a new reference. Unknown outcomes
require separate company lookup before any potentially duplicate create. The lookup contract below
can later be exposed as an agent tool; real-company lookup execution is unimplemented; a synthetic lookup runs in the simulator. Retry limits/timing and Talabetak's idempotency, correlation,
lookup, and safe retry support remain unverified. Company-owned website creation stays in its own path.

These constructors execute no I/O. Separate synthetic SQLite and simulator implementations are
described below; real adapters, agent tools and intake/recovery workflows remain absent; the Stage 1 live sample evidence is documented separately. Authentication and raw company payloads remain outside these records.

## Company-creation record example

Using `order`, `geo`, `confirmation`, and `validation_context` from earlier examples, construct a
synthetic accepted result. No company operation runs:

```python
from wasel_core.domain import CompanyOrderCreationRequest, CompanyOrderCreationResult

creation_request = CompanyOrderCreationRequest(
    order=order,
    account_context=validation_context,
    confirmation=confirmation,
    submission_reference=uuid4(),
    country_context="LB",
    geo_resolution=geo,
)
creation_result = CompanyOrderCreationResult(
    input_fingerprint=creation_request.fingerprint(),
    submission=OrderSubmission(
        status="accepted",  # Synthetic fact, not a company response
        submission_reference=creation_request.submission_reference,
        submitted_order=creation_request.order,
        submitted_geo_resolution=creation_request.geo_resolution,
        country_context=creation_request.country_context,
        recorded_at=datetime.now(UTC),
    ),
    company_order_number="example-created-00044",
)

assert creation_result.matches_request(creation_request)
created_case = OrderCaseFile(
    order=creation_request.order,
    country_context=creation_request.country_context,
    geo_resolution=creation_request.geo_resolution,
    confirmation=creation_request.confirmation,
    submission=creation_result.submission,
    company_order_number=creation_result.company_order_number,
)
assert created_case.submission_status == "accepted"
assert (
    CompanyOrderCreationResult.model_validate_json(creation_result.model_dump_json())
    == creation_result
)
```

A future caller would await `integration.create_order(creation_request)` through
`CompanyOrderCreationPort`. This example records supplied facts only; it sends and stores nothing.

## Company order-lookup contract

`CompanyOrderLookupPort.lookup_order(request)` defines one asynchronous, read-only operation to
establish the outcome of one specific WASEL creation request. No live lookup adapter exists; the local synthetic adapter is separate.
`CompanyOrderLookupRequest` reuses the original immutable `CompanyOrderCreationRequest` and an
`AccountContext` for the lookup operation. Reuse operation-start context during that operation;
a later operation supplies its own context without changing the original request. The merchant must
match. The company determines the lookup actor's current authorization; these records do not enforce it.

No creation result is required. The accepted future workflow triggers lookup after creation returns
`unknown`, or when resuming an interrupted unfinished submission that may have reached the company
but has no result. A prepared request alone is insufficient. A pending record while the creation call
is still running is not a lookup trigger. Reliable request/attempt retention, triggers and resumption
are future persistence/workflow work, not behavior implemented by these records.

`CompanyOrderLookupResult` contains the submission reference, full lookup-input fingerprint, actual
UTC evaluation time, status, optional official company number and optional safe reason. Statuses are:

- `found`: company evidence establishes a created order for this specific request. Requires its
  usable official number and no failure reason. Similar customer/address/price details are insufficient
  to establish identity; the adapter needs a verified company correlation mechanism.
- `not_created`: definitive company evidence establishes noncreation. Requires a safe explanation
  of that evidence. A negative search alone cannot rule out incomplete coverage, delayed visibility,
  or later completion of the original request. The relevant company guarantees remain unverified.
- `inconclusive`: the available evidence cannot settle creation, including an empty lookup without
  sufficient guarantees or an inability to correlate this request reliably.
- `access_denied`, `temporarily_unavailable`, `invalid_company_data`: distinct failures to perform
  lookup reliably. Denied access discloses no company order details. An unusable claimed match cannot
  become `found` or `not_created`.

Every status except `found` requires a reason and forbids a company order number. Records are
immutable and reject extra fields. Validation checks structure, not safe text or company truth.
`request.fingerprint()` binds the exact original request and lookup context, preserving decimal
strings. `result.matches_request(request)` checks the submission reference, that fingerprint and
evaluation time at or after original confirmation and lookup-context establishment. It does not
prove dispatch, current permission, company correlation, noncreation or duplicate prevention.

Lookup results remain separate from creation results, submissions and cases. The bounded reconciler
uses a matching `found` result and the saved inputs to construct an accepted `OrderSubmission` and
new validated case snapshot, retaining original history separately. A lookup failure does not mean
creation failed, and `not_created` does not invent a rejected or technically failed creation result.
No result automatically authorizes another create.

The adapter owns authentication, translation and interpreting company evidence. Configuration supplies
verified shared rules. The later workflow owns repeated lookup attempts, waits and limits; adapters
may perform company calls needed for one lookup but must not hide polling, repeated-lookup retries
or any create call. This does not change adapter-owned account/validation retries. Retry limits/timing,
unavailable/inconclusive recovery and the suggested operations fallback remain open. Talabetak lookup,
correlation, completeness, visibility, idempotency and safe retry support remain unverified under T007.

A future agent tool can accept a saved submission reference; trusted code obtains the exact request
and operation context before calling the port. The model does not reconstruct confirmed inputs or
receive credentials. The contract itself performs no execution; the bounded reconciler above adds
synthetic lookup/persistence. Agent tools, real authentication, retries, general search and
amendments remain incomplete. Website-created orders without a WASEL
submission stay outside this operation and must not acquire fabricated WASEL history. No LLM-powered
behavior is added, so these contract checks require no LLM calls.

## Company-lookup record example

Using the saved `creation_request` and `validation_context` above, construct an independent
illustrative lookup report. No creation result is an input, and no real uncertain attempt or lookup occurs:

```python
from wasel_core.domain import CompanyOrderLookupRequest, CompanyOrderLookupResult

lookup_request = CompanyOrderLookupRequest(
    creation_request=creation_request,  # Original exact snapshot, not a rebuilt draft
    account_context=validation_context,  # Reused within the same operation
)
lookup_result = CompanyOrderLookupResult(
    submission_reference=creation_request.submission_reference,
    input_fingerprint=lookup_request.fingerprint(),
    evaluated_at=datetime.now(UTC),
    status="inconclusive",
    reason="Synthetic empty lookup; completeness and visibility are unverified",
)

assert lookup_result.matches_request(lookup_request)
assert lookup_result.company_order_number is None
assert (
    CompanyOrderLookupResult.model_validate_json(lookup_result.model_dump_json()) == lookup_result
)
```

A future caller would await `integration.lookup_order(lookup_request)` through
`CompanyOrderLookupPort`. This example sends, retries, changes and stores nothing.

## Complete-case storage record example

Using the illustrative `case` above, construct a supplied save acknowledgment and
replacement request. No storage operation runs:

```python
from wasel_core.domain import (
    OrderCaseKey,
    OrderCaseReplacement,
    OrderCaseWriteResult,
    StoredOrderCase,
)

stored_case = StoredOrderCase(case=case, revision=1)
save_result = OrderCaseWriteResult(
    key=OrderCaseKey.for_case(case),
    input_fingerprint=OrderCaseWriteResult.fingerprint_for_create(case),
    status="saved",  # Synthetic supplied fact, not an actual write
    stored=stored_case,
)
assert save_result.matches_create(case)
replacement = OrderCaseReplacement(case=case, expected_revision=stored_case.revision)
assert replacement.key == save_result.key
assert StoredOrderCase.model_validate_json(stored_case.model_dump_json()) == stored_case
```

A future caller would await the storage port and check matching before consuming a report.
The replacement request alone changes nothing, proves no authority and runs no retry/recovery.

## Synthetic SQLite memory and administration

Use only invented data. Stage 0 commands reject real mode and real-data saving. The dataset label is supplied by the operator; it cannot prove that arbitrary text is synthetic. T001 and real retention durations remain unresolved. Local admin commands require filesystem access; they are not a remote authentication system.

```bash
python -m wasel_runtime --settings examples/simulator.toml config-check
python -m wasel_runtime --settings examples/simulator.toml db-init
python -m wasel_runtime --settings examples/simulator.toml db-upgrade
python -m wasel_runtime --settings examples/simulator.toml db-backup
python -m wasel_runtime --settings examples/simulator.toml db-backup-verify --backup-dir data/backups/STAMP
python -m wasel_runtime --settings examples/simulator.toml db-restore --backup-dir data/backups/STAMP --confirm-stopped
python -m wasel_runtime --settings examples/simulator.toml history-delete --merchant MERCHANT --conversation CONVERSATION_UUID --actor ADMIN_REFERENCE
python -m wasel_runtime --settings examples/simulator.toml journal-inspect --merchant MERCHANT --reference SUBMISSION_UUID
```

`db-init` explicitly creates a new application database and refuses to overwrite an existing file. Normal opening uses SQLite read/write-existing mode. `db-upgrade` upgrades a recognized application database in a transaction, retaining existing cases. `db-backup` copies all existing configured SQLite databases (application, simulator, usage ledgers/timings/calls) online via `sqlite3.Connection.backup()` and `PRAGMA quick_check` into `--output-dir` (or `<data>/backups/<UTC timestamp>`) and writes `manifest.json` (with SHA-256 checksums and schema metadata) once complete, without overwriting existing backup files. `db-backup-verify` checks a backup directory offline against `manifest.json` (path safety, sizes, checksums, and `PRAGMA integrity_check`). `db-restore` requires `--confirm-stopped`, verifies the backup set and runtime/SQLite locks first, stages copies, moves replaced files (and `-wal`/`-shm`/`-journal` sidecars) into `<data>/recovery/<UTC timestamp>/`, and swaps atomically with rollback on partial failure. Database identities prevent treating a simulator file as an application file. `SQLiteDatabase(path, dataset="synthetic")` opens the file; `SQLiteCaseStorage(database)` provides the existing async case port. `SQLiteOperationMemory(database)` implements the operation-memory port synchronously for local trusted callers; future async workflows can offload these local operations. The one-second default lock wait is a local bound, not company retry guidance.

Case identity is globally unique, reads/replacements are merchant-scoped, and revisions are compared under a SQLite write transaction. A write and its audit entry commit together. An uncertain commit acknowledgment returns `unknown`; callers must not blindly repeat writes. Stored input is revalidated on load. There is no business-transition or authorization enforcement in storage.

Operation memory retains exact caller-selected messages associated with an open conversation. It does not classify unrelated messages or execute intake. Call `append_message` and use its Boolean receipt result, or use `claim_message` for a body-free receipt path; do not preclaim an ID and then expect `append_message` to store it. Identity scope includes channel, integration, sender and message ID. Receipt claims alone are not exactly-once execution of an external action. Deleting message bodies keeps receipt tombstones, order records and metadata audit entries.

Save `SubmissionJournal` before recording `SubmissionAttempt` events. Original request/translated parameter JSON remain immutable; never supply credentials. Journals preserve claims and inputs, not proof that bytes reached a company. The separate submission workflow above atomically adds dispatch ownership and executes one initial call; these general journal methods alone grant no execution authority. Creation retry and automatic deletion scheduling remain unimplemented; bounded reconciliation is implemented separately above. Individual order deletion and delivery-problem persistence are outside Stage 0.

## Local synthetic company simulator

The simulator implements account lookup, validation, creation, specific-submission lookup, [pickup reads](docs/pickup-coordination.md) and [order step history and simulated CRM cancellation rejections](docs/coordination.md) through WASEL's ports. It is a local development fixture, not Talabetak's API. Fake accounts have no real login credentials. Actor references and permission controls are synthetic claims, not production authentication.

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-init
python -m wasel_runtime --settings examples/simulator.toml sim-scenarios
python -m wasel_runtime --settings examples/simulator.toml sim-serve
```

The server binds only the configured literal loopback address (`127.0.0.1` by default, port 8765). Run these commands in another terminal while it serves:

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-advance --seconds 60
python -m wasel_runtime --settings examples/simulator.toml sim-permissions --actor fixture-merchant-actor --merchants --no-enabled
python -m wasel_runtime --settings examples/simulator.toml sim-permissions --actor fixture-merchant-actor --merchants fixture-merchant --enabled
python -m wasel_runtime --settings examples/simulator.toml sim-portal-order --merchant fixture-merchant
python -m wasel_runtime --settings examples/simulator.toml sim-pickup-status --number SIM-NAMESPACE-000001 --status collected
python -m wasel_runtime --settings examples/simulator.toml sim-order-step --number SIM-NAMESPACE-000001 --status "Request Cancel" --holder-kind person --holder-reference driver-1
python -m wasel_runtime --settings examples/simulator.toml sim-delivery-branch --number SIM-NAMESPACE-000001 --branch fixture-branch
python -m wasel_runtime --settings examples/simulator.toml sim-order-details --number SIM-NAMESPACE-000001 --name "Invented Customer" --phone "03 111222" --address "Invented street"
python -m wasel_runtime --settings examples/simulator.toml sim-cancel-reject --number SIM-NAMESPACE-000001 --reply "Keep it" --contact fixture-merchant-sender
python -m wasel_runtime --settings examples/simulator.toml sim-reset
```

Reset clears fake company orders/permission overrides/finality and resets simulated time; it changes the `SIM-<namespace>-<sequence>` order-number namespace. It never touches WASEL's application database. Reset is not a way to resolve a real uncertain submission. Both database files are ignored by Git. Accounts/scenarios are startup snapshots; edit the separate JSON resources and restart to load changes. Permission overrides and forward clock changes can be applied while running and survive restart. No browser control page, live-company connector or channel webhook exists. Geographic reasoning is available separately through the Stage 1 tools.

Use `SimulatorHTTPClient("http://127.0.0.1:8765", scenario="normal")` from `wasel_runtime.simulator.client`. Await its existing `resolve_account_context`, `validate_order`, `create_order` and `lookup_order` methods with the corresponding existing domain requests. HTTP paths are `/v1/accounts/resolve`, `/v1/orders/validate`, `/v1/orders/create`, `/v1/orders/lookup`, `/v1/orders/open`, `/v1/orders/change`, `/v1/orders/change-lookup`, `/v1/pickup/profile`, `/v1/pickup/orders`, `/v1/orders/history`, `/v1/orders/details` and `/v1/coordination/rejections`; requests use JSON, and responses explicitly contain `simulated: true` plus `data` or an error with stable `code`/`message`. `/health` reports readiness. Non-loopback origins, proxies and redirects are excluded. Request/response bodies are limited to one MiB; this is a local implementation limit, not a company rule.

Choose profiles from `examples/scenarios.json`: normal, lost reply, delayed visibility, unprotected duplicates, rejection, unavailable/invalid data, definite failure, partial validation and validation errors, plus change lost reply, change rejection and change failure. `X-Wasel-Scenario` selects a configured profile per HTTP call. A lost-reply profile commits the fake order and actually closes the connection without a result. The client reports `unknown`, never retries creation, and leaves reconciliation to its caller. Empty/hidden/mismatched/multiple lookup results stay inconclusive. Only recorded final synthetic noncreation permits the simulator's `not_created` report; it grants no real retry authority.

**Changing a sent order (simulator only, step 1 of the amendments plan).** `CompanyOrderChangePort` (`wasel_core/ports/order_change.py`, records in `domain/order_change.py`) has three operations, implemented only by the simulator and its client: `list_open_orders` (the merchant's unfinished orders with the company's status words and, for orders WASEL created, the six changeable details), `change_order` (one merchant-confirmed change under its own reference) and `lookup_change`. A change answers `changed` (with the updated order), `rejected`, `not_allowed` (with the status), `failed` or `unknown`; the same reference is applied once, and a reference reused for different values is refused. The lookup answers `applied`, `not_applied` (a final outcome without the change) or `inconclusive`. Simulator choices, assumed and not Talabetak rules (T003): an order with no steps yet counts as New Order and is the only changeable status; Canceled, Returned, Delivered and Paid are finished; at least one parcel stays; website orders carry no details and cannot be changed; an applied change also updates the order details coordination reads, keeping the first-submitted values. The **Change an order** menu task (`wasel_runtime/change_task.py`, step 2) uses the open-order list: it always asks which order (numbered lines plus up to ten choices, newest first, only orders with all six details), keeps words typed before a pick, reads the status again when she picks, and says plainly when the order is past New Order or no longer listed. Her confirmed new orders still being sent (result pending or unknown) are listed first, marked "being sent", from WASEL's own saved summary (AM17, AM18); picking one keeps her words without a model call and says the change will be shown for a yes once the company has the order. If the result came in after the list was shown, she is asked to pick again from a fresh list. Right after the creation result message (from the send, the later lookup or a staff action through `FrontDoor.report_result`), a kept change for that order acts once: created reads the company number from WASEL's case file and runs the normal pick with her kept words as the first message (status read again, "(was: …)" lines, full summary, Yes/No); not created adds "Your change wasn't used because the order for … wasn't created" and closes (AM19); unknown keeps waiting (AM20). If that start fails, or the result was only marked as told, it starts on her next message. An order the company already lists is not also shown as being sent. A kept change closes after 24 idle hours like any unfinished change (AM10), with its own notice (AM20): the order is still being checked, nothing was changed, choose Change an order once the result is known. A result arriving after that starts nothing. The kept change is removed only once the change chat has answered, so a failed first turn keeps her words for her next message. Live check of three invented chats (English and Arabic created, English not created), real order model, simulated company: the mechanism worked in all three; USD 0.0032 (workspace `experiments/order-being-sent/`). An unfinished change is closed after 24 idle hours or on "Save and start new", never kept as a draft (AM10). The menu has a third button (`wasel-menu:change`; `/change` in the console and WhatsApp test bridge; a button in the test chat). Step 3, the change conversation: after a New Order pick, the order chat runs on a copy of the current order (`ChangeHost`). Its first WASEL message shows the order as it is and asks what to change; words typed before the pick are read as the first message. The chat can edit only the six details (customer name, phone, address, price and currency, parcel count, parcel description); a new address replaces the old one. It reads the shared collection instructions plus `intake/change_instructions.md` (and the reviewer `change_review_instructions.md`). A short "Changes to the order for …" message with "(was: …)" lines goes just before each full summary, which is unchanged (AM12); every summary labels a single address "Address" and keeps "Original address" only beside a clarified delivery address (AM13; summaries saved in the older wording still match); a further change before the yes makes a new summary and only the newest one can be confirmed (AM3). "Never mind" closes with nothing changed; the reading `cancel_order` ("cancel the whole order", AM11) ends it for staff and is refused in a new-order chat. Step 4, sending: on the yes the change is queued as a job in its own `change_jobs` table (`wasel_runtime/change_jobs.py`); the background worker (`Service.work_once`) reads the order again, sends only while it is New Order and only if none of the six details changed meanwhile, claims the send and sends once under the change's reference, then reports under the change's topic: "Done. The order for Ahmad was changed:" with the "(was: …)" lines, the company's refusal reasons (nothing changed, start again from the menu), a failed send, a past-New-Order status, or an unknown result. Unknown promises a check; one saved lookup runs on a later pass after `lookup_wait_seconds`, never a resend; still unclear stops the job (`blocked`) for a manual check. A stopped change job (manual check, a result message the channel did not confirm, or an unexpected error) is listed under the operations System page's **Stopped order changes** with the order, merchant, the "(was: …)" lines, her words, why it stopped and any claimed message; staff act there (AM14-AM16, workspace `order_amendments_discussion.md`): after a manual check, "Checked: change applied" or "Checked: not applied" tells the merchant once; an unconfirmed result message can be resent once or marked as told; an unexpected error closes only with a written reason and sends nothing. Each action is saved in the operations action log with the staff name and time. A crash after the send was claimed leaves the job `sending`, and the next pass looks the change up. Like a new order, there is no acknowledgment at the yes; the merchant hears once, with the company's answer. What WASEL cannot do goes to the operations page's Change requests with her exact words (step 5's `record_change_request`): a change the company no longer accepts at sending time, "cancel the whole order", and a pick past New Order when she typed her change first. Offline tests, plus one live run of seven invented change chats with the real order model and the simulated company (English, Lebanese Arabic, Arabizi; address and combined price + phone changes, and a picked-up order): all clean, USD 0.015 (workspace `experiments/order-changes/`). The simulated company's rules are assumed, not Talabetak's (T003).

In the protected profile identical requests reuse a fake order number; changing the full request under the same reference is rejected. The unprotected profile deliberately allows duplicates. These are alternative fake behaviors, not company guarantees. Lookup and creation have no hidden retries. Only account/validation reads use the caller-configured bounded retry limit (default zero); the configured timeout applies per transport attempt, not as a verified end-to-end workflow budget. When testing failures with an advanced synthetic clock, pass `clock=company.state.now` to a local client so fallback report times use the same test clock.

Extension points: add scenario data without changing transport, add capabilities in separate `wasel_runtime/simulator/` modules, and add a route/client method for a new port. Keep source-backed real-company adapters separate. Large-traffic throughput, PostgreSQL support and production hosting are not tested or implemented.

## Failure catalog

Every failure code the app raises is named once as `layer.reason` in `wasel_core.failures`, with a
plain sentence, whether it is temporary and who acts; a test fails when a new code has no name.
See `docs/failures.md`. Not yet used at run time (tracing step 2).

## Tracing

`wasel_core.tracing` records each step of work as an OpenTelemetry span in a timed tree, with
failures named from the catalog, retries and fallbacks, links to later work and a version stamp;
`wasel_runtime.tracing` keeps the spans in a local SQLite store and
`python -m wasel_runtime.tracing show TRACE_ID --store PATH` prints one trace with its first cause.
The service records by default (`usage/spans.sqlite3`): incoming messages, turns, case wakes,
deadlines (linked to what scheduled them), order jobs, operations actions, model calls (each
try, fallback, tokens, cost, finish reason), company reads, map-service calls and message sends.
Schema 28 adds the job link. Inside the coordination agent, each answer, action and tool use is
a step. With `LANGFUSE_PUBLIC_KEY`/`LANGFUSE_SECRET_KEY` set, spans also go to Langfuse's EU cloud.
See `docs/tracing.md`.

## Coordination scorecard

The scorecard plays invented coordination stories against the case investigator and scores them.
`wasel_runtime/evaluation/stories/` holds the 37 owner-approved stories (one JSON file each: the
order, the company steps, each person's private sheet and the expected ending) and
`quick_set.json`. For each try, `wasel_runtime.evaluation` builds the story's order on its own
simulated company and databases, opens the case, lets model-played people answer from their
sheets only (`people.py`), applies the story's scripted company steps and moves the clock to the
next deadline, stopping at the story's ending. `wasel_core.evaluation.checks` scores each try:
how the case ended (report, quiet watch then close on a company step, report after a watch,
manager decision then close), the first person asked, people who must not be contacted, the
question budget before the first report or the first watched step (M186; a try-again request is
not counted), words never sent to a person (`must_not_send`), a
follow-up after a vague reply (`min_questions`), not stuck, and rules on every message. A story
passes only if every try passes; pass at least once and consistency are shown beside it. With
`--grade`, the wording grader (`grader.py`, closed checklist in `grader_prompt.md`, settings in
`examples/scorecard-grader.toml`) marks every message on four pass/fail marks; informational,
never part of pass/fail.

```bash
uv run python -m wasel_runtime.evaluation list --stories quick --tries 3
uv run python -m wasel_runtime.evaluation run --stories quick --tries 3 --live [--grade]
```

`list` makes no calls. Tries play side by side, each in its own process (`--parallel`, default 4;
`1` plays them one by one; AV4), and the invented people play on their own model file
(`--people-settings`, default `examples/scorecard-people.toml`; AV5), so changing the agent's
model never changes who it talks to. `run --live` makes paid model calls (agent, played people
and, with `--grade`, the grader), refuses unapproved endings unless `--allow-draft`, keeps its usage ledgers
and traces in its output folder (default `data/evaluation/<time>`, with `results.json` and
`report.md`), and needs `OPENROUTER_API_KEY` (from `--env-file`, default `.env`). Test data only:
the stories never touch a real service's cases. A story may add an optional `customer` line, what the customer says
when the played driver is asked to call them; without it the driver says they have not called
(2026-11-24). A story's `wait_until` ends one minute before the named time, so a
scripted company step comes before a record check due at that moment.

Each finished run is saved (schema 30) in the application database of `--settings` (default
`examples/demo.toml`, also the default `--simulator-settings`, AV1): `evaluation_runs` (when, story set, tries, stories passing every try,
whether graded, total cost, and the app commit, the agent's prompt version, the models, the
version fingerprint and the coordination design played, `notes` or `points`),
`evaluation_tries` (each try's checks and summary) and `evaluation_messages` (each graded message's
marks). `wasel_core.memory.evaluation.SQLiteEvaluationResults` saves and reads them; story results
are worked out from the saved tries with `wasel_core.evaluation.scoring`, the same definition the
run report uses. Saved runs are never edited; `db-upgrade` adds the tables; backups include them.
The run checks the database before any paid call. The System page (`/operations/system`) has a
read-only "Test results" section, marked as simulated: the latest run (when, story set and tries,
stories passing every try and at least once, cost, design, version, wording), each story's
result, and the earlier runs one line each. The design line says whether the stories played the
"notes" or the "points" coordination design; runs saved before it was recorded say "not
recorded". `/operations/test-runs/<run>` shows one run: each story's tries,
every message with its wording marks, and the failed checks. Local-only like the rest of the
page; runs are started from the command line, never from the page.

The same checks run on real coordination cases (`wasel_core.evaluation.live`,
`wasel_runtime.live_checks`), worked out from the saved messages when the page is read: no model
call, no new table, no change to the agent. Only messages that may have reached the person are
checked (sent, delivery unknown, or marked sent by staff; not one only claimed or whose send
failed). A message that broke a rule a real person would see
(customer contacted, an internal id, letters from another alphabet, a system label such as
"parcel holder") adds "Message broke a rule: …" to the case's "needs you" reasons; the manager
not addressed as "you" and questions over the limit before the first report are shown and counted
only. Question limits by case kind live in `wasel_core.evaluation.limits` (cancellations 2 to each
person; delays and clocks 2 to the driver, 1 to the merchant, 2 to branch staff), shared with the
stories. The case page lists each broken check with its messages and the question counts; the
operations page's "Quality on real cases" counts open cases and cases closed in the last 7 days
(broken rule, over a limit, stuck) and lists broken rules waiting for review with a recorded
"Mark as reviewed" action, which clears the reason until a later message breaks a rule.

## Insights and the weekly weakness report

`/operations/insights` (local-only, read-only, linked from the operations page) shows where
failures, slowness, cost and staff effort pile up over the last 7 or 30 days
(`wasel_runtime.insights`, worked out when read from the span store and the application database;
no model call): top problems (failure codes by cases touched, with who acts and example traces),
where time goes (each kind of step's typical, slowest 5% and slowest 1% time, and which steps make
up the slowest replies), where money goes (model cost by model and per kind of case), where cases
get stuck (per kind of case: reported, agreed, closed, open, stuck, hours to report and to close),
why people stepped in (staff actions; how often the manager decided against the suggestion) and
version against version (a change of more than a fifth is flagged). Each figure shows what it rests
on; fewer than 5 is "too few to judge". Scorecard runs keep their own span stores and databases
and are never counted. The service makes the weekly weakness report every Monday at 08:00 Beirut
for the week before (`Service.weekly_once` in the order-worker loop; a failure is logged and never
stops the worker) and keeps one per week (schema 31, `insights_weekly`, never edited): the top five
weak spots with their numbers, the change against the week before, example traces and a suggested
next step from fixed rules. `/operations/insights/weekly` shows it with the earlier weeks; it is
not sent anywhere. On demand: `uv run python -m wasel_runtime --settings examples/simulator.toml
insights-weekly [--week YYYY-MM-DD]` (a Monday; made once per week).

## Monitoring and alerts

The operations page shows **Service targets** for the last 24 hours (`wasel_runtime.targets`, the
one definition of each target, worked out from the span store and the application database):
replies to a person within 30 s (5% may miss), model calls that work after any fallback (2%; one
request counts once, however many routes and retries it took), messages sent and confirmed (1%),
and reports within 15 minutes of the last answer attached to that case before them (5%). Each reads met, at risk (the last hour is using the allowance more than 14.4 times too
fast), missed, or too few to judge (under 5 events). These are starting guesses until there is
real traffic.

With `GRAFANA_OTLP_ENDPOINT` (the stack's OTLP gateway, ending in `/otlp`), `GRAFANA_INSTANCE_ID`
and `GRAFANA_OTLP_TOKEN` set (in the environment or the ignored `.env` that `serve` reads), the
service sends numbers to Grafana Cloud every minute by OpenTelemetry (`wasel_runtime.monitoring`):
steps by name, part and result; step times; failures by catalog code; model cost (counted once,
on each try); calls per model provider and result; fallbacks;
the heartbeat, workers, queues, "needs you", broken rules waiting for review, stuck cases, and each
target's allowance used over 1 and 24 hours. Only counts and timings are sent, never message text
or names. Without all three keys nothing is sent; `service.monitoring_grafana = false` turns
sending off. A refused send is counted on the operations page and never stops the work.
Scorecard runs build no service, so they never send.

The Grafana dashboard and alert rules live in `deploy/grafana/monitoring.toml` and are loaded with

```
uv run python -m wasel_runtime.monitoring grafana-load [--credentials .env] [--dry-run]
```

which needs `GRAFANA_URL`, `GRAFANA_SERVICE_TOKEN` (a service account with editor rights) and
`GRAFANA_ALERT_EMAIL` (kept out of the repository), and replaces the stack's notification policy
tree with WASEL's. Right-away email alerts: the heartbeat stops for 5 minutes, a worker or timer
stops, a model provider fails most of its own calls over 10 minutes, model spend over USD 2 in an hour, a
broken message rule waits for review, or a target burns its allowance fast. A daily summary at
08:00 Beirut: a target missed over 24 hours, stuck cases, messages that may not have arrived.
Every alert waits for `service.monitoring_alerts = true` (default false, set once the service is
really hosted, so a sleeping laptop does not read as "the service stopped"). Spending is alerted
only, never stopped. Checked against a real Grafana Cloud stack on 2026-11-22 (numbers stored
under these names, rules healthy, two alerts set off on purpose and both emails received).
The alerts switch on the operations page overrides `service.monitoring_alerts` once used; rules
read the latest value sent, so switching off stops alerts at the next send (within a minute).

## Version, switches and the release gate

**One version** (`wasel_runtime.version`): a fingerprint of the commit (plus a hash of uncommitted
changes under `src/`), every prompt's version, each model settings file without its file paths,
and the behaviour settings (coordination limits and timings; the service's order-chat timings,
retries, review and model choices). Paths, addresses, people, tracing, monitoring and switches
are left out. The service, its traces (`wasel.version.fingerprint`), scorecard runs (their stamp)
and releases all carry it; a test run counts for a version when it was run with that service's
settings file (`--settings`) and the same agent model file. A run is refused before any paid call
when `--simulator-settings` (what the stories play) has other coordination limits or timings than
`--settings`. The gate reads every saved run of a version, however many other runs came since.

**Switches** on the operations page ("Version and release"), each recorded with the typed name,
time and an optional reason, the latest deciding (`wasel_runtime.controls`): the coordination
agent for everyone or per merchant (off: the agent takes no step and sends nothing; company
events are still read and cases still opened, shown in "needs you" as switched off, and their
waiting work runs once it is on again), and Grafana alerts. Geography keeps its own switch.

**Release gate** (`wasel_runtime.releases`, schema 32 `releases`, never edited): the running
version is released with "Release this version" when the gate passes, or "Release anyway" with a
written reason. The gate needs the quick set run on this version
(`uv run python -m wasel_runtime.evaluation run --live --tries 1 --settings <the service's
settings>`, paid). It passes when no try broke a "needs you" message rule and every quick story
that passes for the latest release also passes here; a newly failing story is re-played to 3
tries (the page shows the command) and counts as failed if 2 of 3 fail. With no release yet,
failing stories are listed but not counted. With `service.release_gate = true` (for the hosted
service; default false) an unreleased version starts with the coordination agent off; otherwise
the page only shows a notice.

**Rollback watch:** for 24 hours after a release, a service target over its allowance since the
release, a broken message rule waiting for review, or a stopped worker shows "consider going
back" with the version replaced (commit and `WASEL_IMAGE` when the host sets it), and the Grafana
alert `consider-going-back` emails. Going back is a redeploy of that version; nothing rolls back
on its own. No sign-in exists, so names and reasons are a record, not a lock.

## Staff actions on the case page

Step 1 of the staff actions (owner, 2026-11-22, `wasel_runtime.case_actions`). Each action is a
small form on `/operations/cases/<id>` with a "Your name" field, recorded once in
`operations_actions` (a fresh action id per form; the name is a record, not a sign-in), shown on
the case timeline and in "What is happening", and it counts as a person stepping in for the
streak. Every action is refused on a closed case and runs under the case's lock, so it never runs
at the same moment as an agent wake on that case. Only the step 2 actions below send a message or
ask the agent to look themselves.

- **Take over:** the agent takes no step on this case only (the coordinator's `case_held` gate);
  replies are still saved and show on the case, and the held case still counts as waiting for that
  person's reply so a second plain reply is not filed under another open case. The case stays in
  "needs you" as "Held by staff (name)", plus "Held too long" after 2 hours. A handover summary
  from saved records only (no model call) heads the page: stage, who is waiting and since when,
  the last message each way, unanswered questions, the report and decision, and the next check.
- **Hand back** (optional note): reminders that fell due during the hold are dropped and listed
  on the timeline; every other missed check (no answer, follow-through silence, decided step not
  seen, manager silent, company-record check) runs as usual. Then one fresh agent wake runs at the
  next coordination tick: a normal **paid** wake that may send messages. A reply or event that
  arrived during the hold is that wake, with its own reason; if a new company step (such as
  Delivered) arrived during the hold, the wake checks it first. The note reaches the agent as
  `staff_notes`: what staff said, not a checked fact.
- **Clear the flag** and **Move the next check** (the earliest pending check, any future time
  within 7 days, typed in Beirut time; a reminder moves together with that person's final check,
  and no moved check lands outside working hours).
- **Close the case:** a reason of at least 10 characters; pending checks are cancelled; nobody is
  told (staff tell people themselves).
- **Record the manager's decision** (M155): approve, approve with a change or decline the pending
  report, once it reached the manager, either by picking the manager's message on the case or by
  typing the words heard another way, such as by phone. A phone decision is saved with no message
  and shows as "said by phone, recorded by (name)". The agent then wakes at once (at hand back
  when held), checks any new company step first, and otherwise reads the words with its usual
  decision reader (**paid**) and tells people as it does for a decision it recorded itself. If its
  reading disagrees with the recorded decision, nobody is told and the case is flagged
  `staff_decision_unclear`.

Step 2 (owner, 2026-11-22: S3, S4, S8, S10–S12), offline-tested with scripted models and the
pretend channel; not yet run on a real channel or with a live model:

- **Send as staff** (only while the case is taken over): pick a person on the case and type the
  message; it is sent as typed (line breaks kept, at most 1,000 characters) through the same
  sending as the agent's messages, and no reply reminder starts. To a merchant who is placing an
  order it waits until they finish, like the agent's messages; the result and the timeline say
  "Waiting: the merchant is placing an order". The timeline shows it as "Staff (name) → person".
  Its key starts with `staff:`, so the message rules, "Quality on real cases", the "To rate" list
  and ratings skip it, and the agent's case file marks it `sent_by: staff`.
- **Re-send the report:** the waiting report again, to the manager it went to, at most once an
  hour after its last send. Refused while its first send is still listed under unsent messages
  (use **Resend once** there), and when it is out of date: a reply on the case, or a company step
  after the report (the order is read again first); use **Check now** then. The manager's reminder
  and silence check start again from the re-send.
- **Check now:** the agent looks at the case once at the next coordination tick (a **paid** wake,
  reason `check_now`; a newer company step is checked first). Shown only when the case is not
  held and the agent is on; refused while a wake already waits, and within 10 minutes of the last
  Check now on the case.

## Rating the agent

The case page ends with **Rate the agent** (`wasel_runtime.ratings`, schema 33 `ratings`, never
edited; each rater's latest rating counts): every agent message can get the grader's four
pass/fail marks (says what it must, clear and polite, right language, nothing invented), an
optional fault code from the grader's own list (shown with its meaning) and a note; and the case
can be ticked for what went wrong (asked again, asked bluntly, wrong person, report timing, wrong
facts, decision not carried out, something else with a note). Insights and the weekly report
count the ticks. The System page lists **To rate**: up to 5 agent messages a day from cases
closed in the last day that nobody rated, reports to the Branch Manager first, then messages that
broke a rule check, then a steady random pick. With the Langfuse keys set, each message rating
is also sent as four `wasel.<mark>` scores on the message's trace.

`/operations/ratings` shows, per mark, how often people and the grader agree and how often people
agree with each other, with Cohen's kappa and the disagreements; under 5 pairs is too few to
judge. On real cases `says_what_it_must` is compared only between people (no story lists what a
message must say). Commands (`uv run python -m wasel_runtime.ratings ... --settings <file>`):
`grade --live` grades rated real messages the current rubric has not graded (PAID, about USD
0.01 a message); `import-calibration --ratings <csv> --grades <json>` loads a calibration set,
kept apart as source `calibration`.

### Operations admin panel

The operations pages share Cream Ivory surfaces, Pine Velvet navigation and Coral Rocket
highlights. The sidebar groups Operations, Performance and Administration. On phones, **Menu**
opens the same groups. `/operations` shows the share of today's cases closed without staff,
case closures over the last seven Beirut calendar days, today's counts and the open case list.
**Case route** shows open cases
by stage and today's closed count. **Activity** shows the most recent saved events beside the
cases on wide screens and below them on phones. View cases as **Rows** or **Cards** (`?view=rows`
or `?view=cards`). The browser remembers the choice. The default is rows on wide screens and
cards on phones. "Needs you" cases come first, use red and a text label, and stay still.

`/operations/system` groups service health, staff queues, release controls, quality and tests, and
spending and audit. The sidebar and System section links jump to these groups.
Urgent system queues link from the home page to the relevant System section. System forms return
to that page with the recorded result.

**Change requests** in Staff queues shows the order number, status when asked, merchant,
request time and the merchant's exact words. Open requests count toward **Needs you**.
Staff type their name and choose **Done** to close a request. WASEL keeps the name and closure
time with the request. The change conversation will populate this queue once it is wired in.

A case is "handled without a person" when it closed with no flag, no handoff to staff, no staff
resend or "mark as sent", no operations action naming it and no broken message rule; the streak
counts days in a row (Beirut) on which every closed case was handled so, and a day with none
closed neither adds nor breaks it (`wasel_runtime.operations_pulse`, read-only, looks back 60
days).

One small script, `/operations/lively.js` (no libraries, nothing from outside), makes the pages
live. Every page works without it. While the tab is visible it asks `GET /operations/pulse`
(local-only, read-only JSON: counts, whether a reply turn or case wake is running now, the
latest events, the service targets' states and a signature) every 10 seconds. When the signature
changes it fetches the same page again and swaps in the server's new metrics, counts, case strip, case
list, event list or case timeline. Counters tick to their new value, moved cases slide to their
new place, and new cases, events and timeline entries slide in. On the home page, the route line
moves during active work or while a case has a scheduled check and needs no staff action. Waiting
dots pulse and scheduled check dots shift as their checks approach. Waiting times show seconds for
the first minute. A service target turning met is highlighted. A part someone is using is not
swapped; an "Updated — show" button appears instead. The script never builds HTML from data.
Nothing marked "needs you" is ever given motion. The computer's "reduce motion" setting and the
**Calm** switch in the top bar (remembered on that browser) stop all motion; changes are then
shown by a still highlight. One ask takes about 0.12 s with 100 open and 200 closed cases.

Moments, on real events only: a closing case glows with "✓ Closed" for about a second, its dot
glides to "Closed today", and then it leaves the list (never a case marked "needs you"). The day
streak gives a small bump when it grows and shows "Streak reset" when it drops to zero. A
release, a saved test run or a service target turning met gives its section a short highlight.
"Version and release", "Service targets" and "Test results" also refresh live. A part with
typed or changed form fields is never replaced by itself; "Updated — show" replaces it and then
plays its moment.

## Verification and continuous checks

The offline Talabetak candidate baseline adds 96 sanitized operational/negative
cases in `tests/fixtures/talabetak_candidate_baseline.json`. Standard pytest uses
only its 11-area / 14-assignment slice and asserts explicit current expectations
plus contract invariants. Historical `observed_baseline` values stay unchanged;
explicit reviewed `current_baseline` entries retain subsequent corrections and
policy/retrieval revisions. Desired outcomes remain separate from observations.
The bounded Latin `aou`/`ou` vowel fold retrieves Daoura from Dora Highway while
preserving exact-area precedence and the general five-character fuzzy floor.
R2 advances from 3/4 to 4/4: all 13 historical gaps in this sanitized slice are
resolved, with no unexpected differences. Unknown dual service still retains
locality without an eligible assignment, regardless of historical weight.
This is partial local name search, not geographic resolution or verified
production mapping authority (T006), and does not establish Stage 1 live acceptance.
From this application directory, run
`uv run --offline python scripts/talabetak_candidate_baseline.py`
to print disaggregated JSON measurements, including historical gaps, resolved
historical gaps, remaining gaps and any unexpected baseline differences.
An explicit `--full-reference PATH` opts into a separately reported local
2,525-area catalog; CI never reads it automatically. Evaluation blocks sockets
and DNS and calls no model/provider. Sources are labelled owner-curated v7 draft
test reference, never verified production authority. Bounded grounding now accepts
`الطرد قابل للكسر` and `السعر النهائي 21$`, and rejects `ممنوع`/`عدم` clips or
positive rewrites of fully cited prohibitions. F2 progresses from 1/2 to 2/2,
F3 from 4/8 to 8/8, and M3 from 1/3 to 2/3. The bounded phone follow-up improves
P2 from 5/10 to 10/10 using five reviewed bare-digit expectations. The bounded
price-context check improves M3 from 2/3 to 3/3: intake blocks a selected price
when another supported merchant price clause conflicts, even without a price
proposal. The report labels SYN-ORD-064 as citation validation plus supplied price
context; its historical citation-only acceptance remains unchanged. A supported
plain-text `تصحيح السعر ...` can supersede earlier context; a model correction
flag alone cannot. (Revised 2026-11-16, PE1: a correction the model cites from a later
merchant message now supersedes earlier stated prices. Revised 2026-11-24, PE2: several amounts inside one price clause, such as "35 dollars, not 20", are left to the model, which asks when unsure; see `docs/intake-grounding.md`.) Raw evidence and independent valid changes are preserved.
General price-language/correction interpretation and partial/extra routing remain
open. No price is inferred from unrelated numbers; see
[supported forms and guards](docs/intake-grounding.md). No private source workbook is required.
The phone follow-up passes 1,630 offline tests, including 45 new model/intake cases,
Ruff lint/format and all eleven README Python examples. Validation uses no external
network, LLM or Google calls; existing synthetic HTTP tests use local loopback.
The price-context increment passes 1,673 tests, including 43 focused additions
(33 fail against pre-increment code), Ruff lint/format and all eleven examples.
Complete supported corrections with explicit units can repair earlier ambiguous clauses.

On Windows, set `$env:PYTHONUTF8 = "1"` before verification so existing Arabic
fixtures and source files are read as UTF-8. The consolidated checkpoint passes
1,364 offline tests, including 27 intake-to-submission integration cases; eleven
README Python examples and Ruff lint/format checks pass.

The GitHub workflow in `.github/workflows/checks.yml` runs on pushes and pull requests, with read-only repository permissions, Python 3.12/3.13, pinned action revisions, uv 0.11.24 and locked dependencies. It runs lint, formatting, tests, README examples and a package build. It uses invented data and loopback HTTP, with no company, WhatsApp or LLM credentials. Workflow configuration does not prove a successful run; inspect the actual GitHub check result.

```bash
uv sync --locked --all-groups
uv run --no-sync ruff check src tests scripts
uv run --no-sync ruff format --check src tests scripts
uv run --no-sync pytest -q
uv run --no-sync python scripts/check_readme_examples.py
uv build --offline
```

For iCloud checkouts, use the external environment setup described earlier rather than relying on an in-tree environment. Local verification passed 710 tests, eleven README examples, lint/format checks, an offline locked clean install, an sdist/wheel build and imports/tests from the installed wheel. Local socket tests require loopback socket permission. Do not skip these tests and claim HTTP compatibility.

Pass a trusted `actor_reference` when constructing either SQLite storage adapter to attribute storage audit actions. If omitted, the explicit value is `storage:unattributed`; the order creator is not assumed to be the person writing memory. Supplied actor references are audit claims, not authentication. A real deployment still needs verified integrations, permission enforcement, retention/T001 decisions and actual workflow/LLM evaluation.
