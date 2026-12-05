# WASEL: features

Moved unchanged from the README on 2026-11-25 (owner, AV7), so the README can stay short. What works today, each with how it was checked, and the core records.

## What works today

Local synthetic workflow, not production. Details live in `docs/`:

- [Single-order intake](single-order-intake.md) with [source grounding](intake-grounding.md)
  and [address collection and assessment](address-assessment.md).
- [Shared order checking](order-checking.md) and
  [WhatsApp review and confirmation](order-review.md).
- [Confirmed orders processed in the background](confirmed-background-orders.md),
  [one initial submission](order-submission.md) and
  [reconciliation of an unknown creation](order-reconciliation.md).
- [Confirmed-order change history](order-history.md) (schema 17): accepted field changes,
  source merchant messages, recorded summaries and exact approval evidence survive task close.
  History saves before background handoff or initial submission; storage failure stops handoff.
  A separate read-only localhost browser viewer lists one merchant's confirmed orders and shows
  exact business evidence, initial submission and later saved reconciliation separately. Start
  with `python -m wasel_runtime.order_history_viewer --help`; no model runtime is needed.
  Offline synthetic checks only; legacy gaps are explicit, and real-data retention is not approved.
- [Geographic resolution](geography.md) and [routing setup](routing-intake.md).
- [Pickup coordination](pickup-coordination.md): simulated company pickup reads,
  branch recipient routing, a model-read merchant confirmation conversation with
  labelled merchant notes, and one recorded notice sent only after confirmation.
- [Order-message turn](intake-turn.md) (`wasel_runtime.intake_turn`): bounded tool-call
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
  Offline measurement ([`experiments/review-context/measure.py`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/archive/2026-11-17-retired-test-tools/review-context/measure.py) in the workspace): about half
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
  [confirmed background orders](confirmed-background-orders.md).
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
  `docs/service.md`). Static pins enter the conversation as exact coordinate links, and
  pasted Maps URLs retain their original text. Frinzo message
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
  See [the single service](service.md).
- Company connection plumbing (SV50, schema 25): coordination can read company updates from
  a saved position, page by page, with catch-up, no repeats and expired-position recovery,
  through WASEL's proposed contract, tested against a pretend Talabetak with deliberate faults.
  With `[service.company_connection]` (SV53, schema 26) the service uses it, checks every 60
  seconds, and tells the operations contacts by WhatsApp after five minutes of failures and
  when it is back. See [the company connection](company-connection.md).
- Message bursts (MB1, schema 19, optional `bursts=BurstTimings()`): the front door holds
  text messages and handles each person's burst as one turn with one reply after 4 seconds of
  quiet (7 until SV40) or 30 seconds at most; taps and menu choices are handled at once. A reply made stale
  by a newer message is not sent, and an order confirmation or pickup request is not carried
  out while a newer message waits. Order turns read a burst as separate source messages.
  Offline tests plus two real-model runs: a burst read as one turn, “Yes” then a correction did
  not confirm, two-message approvals in English and Arabic confirmed once, and corrections
  arriving mid-turn gave one updated summary. Coordination has no re-check yet. See
  [message bursts](message-bursts.md).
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
- [Delivery coordination](coordination.md): one case investigator for rejected cancellations and delays/clocks.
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
  [Delivery coordination](coordination.md#case-points-m156-the-design-in-use-since-av1-2026-11-25).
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
[docs/history.md](history.md), moved unchanged on 2026-11-01.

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

Since 2026-12-02 the order chat also checks that a saved phone is a number the merchant
actually wrote in the quoted words; a changed digit holds the field before any summary (see
[intake-grounding.md](intake-grounding.md#phones--2026-12-02)).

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
