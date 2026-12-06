# The single service (SV1)

Owner decisions are in the workspace `service_build_plan.md` (parts P1–P8; A1, A2, A3, B1,
B2, C1, the P4 input of 2026-11-17, F1–F3, G1–G2 and H1–H3). Simulator mode only. Offline-tested with scripted model answers; the service has
not yet been run with a real model.

## What it is

`wasel_runtime.service.Service(settings, endpoint=...)` builds and owns one running system:

- the application database (topics, held messages, orders, reviews, history and jobs: one
  SQLite file, schema 24);
- the front door with message bursts, and a check that the sender has an account;
- the order chat for each trusted sender (`wasel_runtime.order_host.OrderHost`);
- the background order worker with the result path and the single lookup after an unknown
  result;
- the draft, burst and worker timers, with `start()`, `stop()` and `health()`.

Coordination joins when the host supplies a coordinator (see below); otherwise it is absent
(`NoCoordination`).

## Behaviour

- **Order path (A1).** Details are collected and confirmed in the chat. Geography and
  company creation happen after confirmation in the worker. The chat's geography is always
  "unresolved"; the worker uses the geography passed to the service, or unresolved.
- **Geography switch (TM3, owner 2026-11-18).** Real geography costs money per order, so
  the operations page has "Turn geography on/off", off by default. The latest recorded
  switch action decides and is read when each confirmed order is checked, so a change
  applies to orders checked after it and survives a restart. Off (or not configured): the
  order goes to the company without area or route, and staff route it.
- **Real geography (SV8, owner decision J1, 2026-11-17).** Configured but used only while
  the switch above is on. With
  `service.geography_settings` naming a routing settings file (for example
  `examples/routing-intake.toml`), `serve` builds the real resolver (model plus Google
  Places, Lebanon only, on the private routing reference that is not in Git) and the worker
  checks each confirmed order against that reference's snapshot. It needs
  `OPENROUTER_API_KEY` and `GOOGLE_MAPS_API_KEY` and records usage in geography's own
  ledger; each order's address work is a paid call. Checked offline with a stand-in
  resolver, and the real resolver was loaded locally without calls; not yet run in the
  service with real calls.
- **Review scope (SV15, 2026-11-17).** With geography deferred, the review is told the
  address is checked later; its view on address quality is kept in the record but never
  holds the order, so a deferred judgment cannot block the summary (found in paid S2).
  OC5 (owner, 2026-11-23) extends this: a finding that only says optional address detail
  is absent (`clarified_address` or `map_link`, source `absent`, no quote) is kept in the
  record but never holds the summary or the approval. A finding that quotes the merchant,
  such as a missed correction, still holds.
- **Reply claims and language (OC1–OC4, owner 2026-11-23).** Before a confirmation is
  recorded, every free reply (the reading's draft or the reply call) is checked in code
  (`replies.reply_problem`). A reply that acknowledges a confirmation, says details are
  saved or recorded, announces a summary while none is shown, or is not in the order's
  language is not sent; a fixed reply (`replies.safe_reply`) asks for what is missing,
  points to the shown summary, or asks whether the merchant has finished. The trace marks
  `draft_refused` or `reply_replaced`. One language per order: Arabic script gets Arabic;
  for English or Arabizi the first turn's reading chooses English or Arabic, and the order
  keeps it, summary and confirmation included (`reply_language`, saved with the draft).
  This revises NC4 for order chat (Arabizi may now get English). The check matches the
  wordings seen in the replays; it is a safety net behind the instructions.
- **Completion check (OC6, 2026-11-23).** When a reading adds details that make the name,
  phone, address and amount all present but says `no_change`, code asks that reading once
  more to apply the completion rule: `finished` (the summary follows) or `continue` (the
  merchant said more is coming). The model still decides, and its second answer may change
  only the intent; an unusable answer keeps the first reading. One extra call on that turn;
  the turn's trace records `completion_check` with the answer. Found in live replay az-2.
- **Currency and address text (OC7, owner 2026-11-23).** When the reading proposes a price
  but no currency, and the draft has none yet, code takes the currency written with the
  cited price ("17 dollar", a "$" or "LBP" next to the quoted number) and records it in the
  draft with the price's evidence. Only when the merchant names no currency does the
  account's default apply; the summary shows it, so the merchant can correct it. A price
  quoted with a collection label and no currency ("collect 40", "الحساب 30", "el 7sab 35")
  is accepted and takes that default; the order prompt says not to ask for a currency when
  a default is supplied (OC10, fresh chats en-f3, ar-f3, az-f3). A
  currency already in the draft still conflicts with a different cited one. Code also drops
  a plain label the merchant put before the address ("el 3enwen", "العنوان:",
  "Address:"); with no colon, a following definite word ("el 3enwen el jdid") keeps the
  text as written. Found in live replays az-2, az-3, az-4, ar-8, az-8.
- **Four details (TM1–TM2, owner 2026-11-18; supersedes SV24).** An order needs only the
  customer's name, phone, address and amount. WASEL never asks about the parcel: Talabetak
  staff decide its size on receipt. The merchant may add special instructions (call before
  coming, leave with the guard, "big box"); they are kept in the merchant's words as
  `special_instructions`, shown in the summary and sent with the order. Live-checked once
  with the real model (an order with a size remark and an instruction).
- **One confirmation request (SV35).** The summary's own closing line asks the merchant to
  confirm; no second "please confirm" message follows it.
- **Pickup and coordination routes (SV35, owner direction).** Pickup tries OpenAI first and
  falls back to Azure while OpenAI stays temporarily unavailable. A model route may set
  `zero_data_retention = false`; the OpenAI routes of pickup and coordination do, so
  coordination's existing OpenAI fallback is no longer refused. Geography is unchanged.
- **Summary language (SV17).** The order summary's labels, heading and closing line follow
  the merchant's language (Arabic or English); values stay exactly as recorded.
- **Second-model review (A2).** On by default (`service.semantic_review`). The order
  conversation now runs the review with deferred geography when a reviewer is supplied; hosts
  that supply none behave as before. Not yet checked with a real model in this profile.
- **Accounts.** The sender's channel reference is resolved through the company accounts port
  on every turn. An unknown or denied sender gets one fixed bilingual sentence (A3) and
  nothing starts; any other account problem gets a fixed "try again later" sentence.
  Choosing between several merchants (data-entry staff) is not supported here yet.
- **Failed turns (K3, owner 2026-11-17; replaces the SV10 apology).** The person is never
  asked to send a message again and never receives technical text. When an order or pickup
  turn fails (or is refused), the task saves nothing and raises `TurnFailed`; the front door
  keeps the messages and tries them again by itself after 10 s, 30 s and 2 min
  (`service.retries`). After the second failure the person gets one "we are a little slow"
  note; after the last, "a team member will follow up", and the conversation appears on the
  operations page with a "retry now" button. A new message from the person is handled
  together with the waiting ones. Every failure is kept in `turn_failures` (append-only,
  schema 24) with its technical reason and the messages, and logged (`wasel.order`). A
  failure after the order is confirmed is only logged: the order is already saved. Events
  that are not held (taps, menu choices) still fail back to the channel, which may resend.
- **Order model routes (K1, K2; owner direction 2026-11-17).** The order chat tries OpenAI,
  then Azure, Azure EU and Azure US; a rate-limited route (HTTP 429) is retried once after 3
  seconds first. By the owner's direction privacy does not restrict the choice of route, so
  the service does not require zero-data-retention routes or refuse data collection
  (`Endpoint(zero_retention_only=False)`); other hosts keep the older rule by default.
  `service.order_model_last_resort` (on by default since 2026-11-24) adds Claude Haiku 5.5
  through Anthropic as the last route (its Google Vertex Europe route is no longer listed). An
  access refusal (HTTP 401/403) on one route moves to the next one. Each
  call records which route answered and which failed. At startup the service needs one route in
  the chain to pass its checks, not one fixed route (SV42). A rejected answer from the review's
  repair step gets one correction with the reason (K4), like the main proposal already did.
- **Company.** The simulator's validation, creation and lookup are used, in process.
- **Unknown result (C1).** The follow-up lookup waits `service.lookup_wait_seconds`
  (default 60) and runs once.
- **Usage records (B1).** `serve` keeps model-usage records in `service.usage_directory`
  (default `usage/` beside the database): `calls.sqlite3` and `reservations.sqlite3`.
- **One call on plain turns (SV44).** The reading call also drafts the reply
  (`draft_reply`). It is sent only when the code saved exactly what that reading proposed on
  an ordinary turn (nothing refused, no lookup, correction, repair, review, summary,
  approval, finish, cancel or notice); otherwise the reply gets its own call as before. The
  turn's trace marks `reply_from_draft`. The review never sees the draft.
- **Timings (SV38).** Each order-model call in `calls.sqlite3` also records its phase
  (`proposal` reads the message, `reply` writes the answer, `review` is the second-model
  review), its real start time, its seconds, the seconds of route checks run just before it,
  and the prompt tokens the provider reports as reused; when our checks refuse a reading and
  ask the model again, the reason is kept with that call (`refused`, SV45) and in the turn's
  trace (`refused_readings`). Every handled message or burst is
  timed in `turns.sqlite3` in the same folder: the burst wait after the last message, the
  time since the first, and the turn's own duration (replies included). Recording only; a
  failed timing write is counted in `health()` and never stops a turn. Pickup, coordination
  and geography calls keep their own seconds in their diagnostics.

## Pickup (SV3)

`wasel_runtime.pickup_task.PickupTask` puts the existing pickup conversation behind the
front door. The service builds one `PickupCoordinator` that reads awaiting orders from the
company and sends the request to the branch recipient through the service's channel.

- The open conversation is saved after every turn (`PickupConversation.save()`/`load()`), in
  the per-topic task-state table that orders use, so a restart continues it. The saved state
  is tied to the merchant and actor; a different account cannot continue it.
- The request is not sent while a newer message from the merchant waits (MB1, B6).
- **Ready time and vehicle (TM4–TM5, owner 2026-11-18).** WASEL asks when the orders will
  be ready and whether to send a car or a motorcycle (two buttons; typing works too). The
  request is sent only after the merchant has given both and says yes; code holds a yes
  back while either is missing, and a message that only gives the time or the vehicle is
  not a yes. The branch notice starts with both, and the merchant is told what was sent.
  Telling the merchant when a driver is assigned waits for Talabetak's API. A task's own
  buttons (`topic:say:...`) reach the task as the words on them and, like any tap, are
  handled at once. Live-checked once with the real model (time typed, vehicle tapped).
- An idle pickup is still closed by the front door after 24 hours, never kept as a draft.
- Pickup needs its own model. `serve` uses `service.pickup_model_settings` (for example
  `examples/pickup-luna.toml`, whose usage ledger must already exist). Without it the menu
  choice gets a fixed "not available" reply.

Offline tests with scripted model answers, and one live run through the service
(2026-11-18).

## Coordination (SV4)

Owner decisions F1–F3 are in the workspace `service_build_plan.md`. The existing case
coordinator is connected **without changing its behaviour**.

- The service builds it from `coordinator(store, messaging, company, policy, clock)`, with
  the merchant outbox as its messaging, and gives the front door its entry. A merchant busy
  in an order or pickup (or held by staff) gets coordination's questions when free.
- `Service.coordinate_once()` polls rejections, delays and clocks for each merchant in
  `service.coordination_merchants`, then runs due wakes concurrently across distinct cases
  (`service.max_coordination_workers`, default 4) without blocking unrelated merchant turns;
  only actions touching the same case or person are serialized (`LEVEL_POLL -> LEVEL_CASE ->
  LEVEL_PERSON`). A stoppable thread calls it every `service.coordination_seconds`.
- One clock: in simulator mode the service uses the simulator's clock, so company records and
  deadlines agree.
- People who are not merchants (drivers, branch staff, managers) are admitted when
  coordination has written to them and they have an open case; with nothing open they get
  one fixed sentence (F2). Anyone else gets the unknown-sender sentence.
- `serve` starts it when `service.coordination_model_settings` and
  `service.coordination_actor` are set (for example `examples/coordination-decision.toml`).

**Checked offline:** one scripted delay case produces the same messages to every person and
the same wake reasons through the service as through the coordinator alone; a busy
merchant's question is held and released, and the reply reaches the case; restart; staff
takeover. **Not checked:** the recorded regression sets and plays, which need real models;
bursts reach coordination as one text; no check before a manager's decision is carried out;
multi-case reply attribution is unchanged (F3).

**One number per merchant (J2, 2026-11-17).** In the example accounts each invented merchant
writes from the number coordination contacts: `fixture-merchant-sender` for
`fixture-merchant` and `fixture-merchant-beta-sender` (a new merchant account) for
`fixture-merchant-beta`. A real setup needs the same.

## Staff on the same number (SN2)

Owner decisions N1–N9 are in the workspace `shared_number_discussion.md`. Company staff may
write to people from the number the agent uses. The front door keeps a per-person "staff
hold this conversation until …" time (`takeover=TakeoverTimings()`, default two quiet hours).

- **Start.** A staff message the channel reports (`FrontDoor.staff_wrote`), or the manual
  pause (`FrontDoor.pause`). Each staff message restarts the quiet period and is recorded.
  Setting the hold and moving any waiting burst text into `staff_inbound` happen atomically
  in SQLite.
- **During it.** That person's text and button taps are saved (`staff_inbound`) and not
  answered or interpreted; no model is called. Concurrent text bursts route directly to
  `staff_inbound` while the hold is active, and burst flushes re-check `staff_holding` under
  the person's lock so held text cannot be routed after takeover. Other people are unaffected.
  An unfinished order or pickup is kept; existing timers are unchanged.
- **Still sent.** Results of confirmed orders. Coordination messages wait in the merchant
  outbox, without its notice.
- **End.** `FrontDoor.hand_back`, a menu choice by the person, or the quiet period ending
  (checked on the next event and by `run_due`). The agent says nothing by itself and does not
  replay what was written meanwhile; waiting coordination messages go out.
- **Web entry.** Event kinds `staff_message` (needs `text`; `sender` is the person staff
  wrote to), `pause` and `hand_back`. `/health` reports `held_by_staff`.

Offline tests only. Whether Talabetak's WhatsApp tool reports staff-sent messages is
unknown; the manual pause works without it. The operations view below has pause and
hand-back buttons.

## Web entry (SV2)

`wasel_runtime.http.create_app(service, secret=..., channel=...)` is a FastAPI application
(new dependencies: `fastapi`, `uvicorn`).

- `POST /channel/events` takes one event in our own neutral format and returns the route:

  ```json
  {"sender": "fixture-merchant-sender", "message_id": "abc-1", "kind": "text",
   "text": "New order for Rana", "reply_to": null}
  ```

  `kind` is `text` (needs `text`), `tap` (needs `choice`) or `menu` (needs `menu`: `order`
  or `pickup`). `message_id` is the channel's id for the event; a repeated id is ignored.
  Unknown fields, empty text and text over 6,000 bytes are rejected before anything is stored.
- `GET /channel/sent?after=N&sender=S` returns the messages the local channel saved
  (`wasel_runtime.channel.LocalChannel`, table `channel_sent`, schema 21): text, buttons, the
  reference to use as `reply_to`, and time. The owner states Talabetak permits storing this
  data; how long it is kept is not decided.
- `GET /health` returns the service's own state and no business data (worker/pool counts such
  as `draft_timer_running`, `burst_timer_running`, `active_turn_workers`, `max_turn_workers`,
  `pending_burst_people`, `active_coordination_workers`, `max_coordination_workers`,
  `pending_coordination_wakes`, `lock_wait_failures` and `unsent_coordination_messages`;
  HTTP 200 when healthy; HTTP 503 if a
  worker, timer, or coordination error occurs or any managed worker, draft/burst timer, or
  coordinator thread is not running). Transient async reply-wake failures clear from
  `coordination_error` once subsequent coordination work or a later reply wake succeeds, and
  `Service.stop()` clears worker/coordination thread references so late calls cannot submit to
  a shut-down pool. `FrontDoorRuntime.start_timer()` restarts stopped draft or burst timers
  independently without duplicating an already-running timer thread.

Protection for now: the server listens on `service.host` (default localhost), and both channel
routes need the shared secret in `X-Wasel-Secret`. This is not a provider's signature check
and does not identify people. A real channel adapter will translate its provider's format into
this one; nothing about a real provider is assumed.

## Operations view (SV5)

Owner decisions G1 and G2 (2026-11-17). `wasel_runtime.operations.Operations(service)` reads
what the service already saves (`view()`) and applies a few recorded actions (`act()`). The
web entry shows it at `GET /operations` (a plain page), `GET /operations/state` (JSON) and
`POST /operations/actions`.

**What it lists.** Stopped jobs with a plain reason; failed bursts; worker, timer,
worker-pool/queue counts, SQLite lock-wait failures, and coordination-driver errors;
waiting coordination messages; coordination messages that may not have arrived (below);
conversations held by staff; model spending (order chat:
calls and reported cost from `calls.sqlite3`, and the reserved upper bound from each
ledger; pickup and coordination: only their ledgers' reserved amounts); the last 50 actions;
the geography switch (TM3).

**Why a job stopped, and the one safe action.** Jobs now keep a reason code and, while a
result message is being sent, the claimed message itself (schema 23).

| Reason | Meaning | Actions |
|---|---|---|
| `delivery_unconfirmed` | the result was sent but the channel did not confirm it | resend once, mark as told |
| `stopped_while_sending` | the service stopped mid-send (claimed, no lock held) | resend once, mark as told |
| `outcome_unverified` | the single lookup could not confirm the company result | record outcome after a manual check |
| `submission_unconfirmed`, `lookup_unconfirmed` | our own record could not be confirmed | record outcome after a manual check |
| `validation_blocked`, `confirmation_changed`, `unexpected` | other stops | none here; shown with the reason |

- **Resend once** sends the claimed message again, only if the saved result state has not
  moved since the claim. If it fails, only "mark as told" remains.
- **Mark as told** sends nothing; it saves the result state the message would have saved
  and moves the job on (to "checking" after a "we are checking" notice).
- **Record outcome** ("checked: created" / "checked: not created") sends a fixed bilingual
  final message and finishes the job. It is claimed first like the worker's own sends.
- **Pause / hand back** call the staff-takeover controls for one person, resolving stored
  channel keys (`<channel>:<reference>` or stored references) instead of assuming WhatsApp.
- **Retry now** (K3) tries again the messages of a person whose automatic retries are used
  up, holding the person's lock and preserving their stored channel; the page also lists the
  recent failed turns with their technical reasons.

**Coordination messages that may not have arrived** (owner, 2026-11-21). A case message to a
driver, branch or manager is saved as claimed before it is sent and never sent again by the
agent. The page lists each one whose delivery staff cannot be sure of, with the person and
their role, the order, the text and when it was claimed, and `/health` counts them
(`unsent_coordination_messages`; a count only, never a 503). Messages about closed cases
are left out. Nothing is resent automatically.

| Reason | Meaning | Actions |
|---|---|---|
| `stopped_while_sending` | claimed, no outcome, and the person's lock is free (the send was cut off) | resend once, mark as sent |
| `delivery_unknown` | the channel answered unknown, raised, or answered for another message | resend once, mark as sent |
| `send_failed` | the channel said it was not delivered | resend once |

- **Resend once** claims a new message with the same text and buttons under the key
  `resend:<message id>`, then sends it like any case message (through the merchant outbox,
  so it waits if the person is busy). The original leaves the list. A resend that does not
  come back as sent is listed itself, with "mark as sent" only (none if it failed).
- **Mark as sent** sends nothing and records the typed name and time (table
  `coordination_marked_sent`, schema 29). The message's own outcome is unchanged.
- A claim whose person lock is held may be going out right now, so it is not listed until
  the lock is free.
- **The case carries on (G7, owner, 2026-11-21).** Each case message is claimed with what
  its send starts (`follow_up` on the saved message): for a question or the details check,
  the reply reminder and the silence deadline; for a decision that asks someone to act, its
  follow-up record and the follow-through silence; for the report, the manager deadline;
  and the agent's own records (question asked, details sent). A good send starts these as
  before. When a resend comes back as sent, or staff mark a message as sent, the same start
  from that moment, with the existing hours and no model call; the case is not woken. The
  agent no longer sees that send as an issue, and the case's `send_outcome_unresolved` or
  `proposal_not_sent` flag clears once none of its messages waits for staff. A resend that
  does not arrive starts nothing. Messages claimed before this change carry no follow-up,
  so confirming one starts nothing.

Every action is recorded in `operations_actions` (append-only) with the typed name, the
action, its target, the result (`done`, `refused: …`, `failed: …`) and the time. Each form
carries its own id; submitting it twice records one action. Actions are serialized in the
process. Unknown job IDs are refused before creating a lock file, and per-job `.lock` files
are unlinked on owned release.

**Access (G2).** This machine only: the client must be a loopback address (plus any
explicitly configured private/bridge CIDRs in `service.operations_client_cidrs`, e.g. for
Docker port forwarding) and the Host header must be localhost (against DNS rebinding).
Forms carry a per-process token and a foreign `Origin` is refused. Locally there is no
sign-in and the typed name is not proof of who acted; a hosted service uses sign-in instead
(see "Sign-in and the playground"). The page is not the observability dashboard, which
stays deferred.

## Test chat (SV6)

Owner decisions H1–H3 (2026-11-17). `serve --test-chat` (simulator mode only) also serves a
test page; `create_app(..., test_chat=True)` needs the local channel.
`examples/demo.toml` (2026-11-24) is the ready settings file for it: the simulator with
pickup and the coordination agent on, in its own `data/demo/` databases and usage records
(`demo-pickup.toml` and `demo-coordination.toml` are copies of the usual model settings with
only those paths changed; a test keeps them in step). See the README's "Start here".
For the local course demo, add `--coordination-design case-agent` to `serve` to use the
case agent for that launch.

- `GET /test-chat` is the page. Choose who is writing (account senders and merchant
  contacts from the simulator, or any other invented reference), use the company menu
  buttons, type, tap buttons and reply to a message.
- `POST /test-chat/event` takes the same event format as `POST /channel/events` and goes
  through the same path, so a page message is a channel message. `GET /test-chat/state`
  returns the conversation for one sender (what the page typed, kept in this process only
  and lost on restart; what WASEL sent, read from the saved channel), a small state panel
  (topic, drafts, waiting and held messages, staff hold, open coordination cases, jobs,
  errors, simulator time), model spending and the simulator's orders.
- `POST /test-chat/control` acts on the simulator only: `run_now` (waiting bursts, the
  worker and one coordination pass), `advance` (move the simulator clock, the service's one
  clock, by up to 240 hours and run the draft timings), `website_order`, `delay` (adds a
  Delayed step) and `cancel_rejected` (adds a cancel request and the company's rejection,
  addressed to the merchant's coordination contact). Both events name an invented driver
  (`synthetic:driver-7`) as the holder and the merchant's branch, and a website order gets
  invented details, so the coordination agent has people to ask. Coordination acts on these events only
  when the service runs with its model settings (paid calls).
- Access: this machine only (as the operations page), or a signed session when sign-in is
  on; posts need the page's per-process token in `X-Wasel-Token`, and a foreign `Origin` is
  refused. After a service restart, the Playground and raw test chat retry once if the
  server rejects the old token and returns a fresh one. A grader is sent to the Playground.

The order field, check and geography-trace panels of the older workspace playground pages
are not here; those pages stay unchanged until the connected acceptance run (P9) passes.
Checked in a browser once with the scripted test model: a full invented order, a website
order and a delay. Not yet used with a real model.

## Numbers in Arabic messages

Owner, 2026-11-25: on an Arabic line a phone such as "03 000111" showed as "000111 03", and
"30 USD" as "USD 30" (checked in a browser). Every outbound connection (WhatsApp, Frinzo and the
local test channel) puts an invisible left-to-right mark (U+200E) on each side of a number
group that contains a space, on lines that contain Arabic (`wasel_core.bidi.numbers_in_order`).
English lines, single numbers and Arabic text are unchanged. Stored message text stays as
written; the local channel's saved copy shows what a phone receives. Checked in a desktop
browser only; not yet seen on a real phone.

## Frinzo message connection (FZ1–FZ8)

Owner decisions FZ1–FZ8 (2026-11-18). Frinzo is Talabetak's WhatsApp tool. No Frinzo
documentation is available yet, so the connection follows WASEL's own proposed format (M1/M2
and W1 in the Talabetak package) and is tested only against a pretend Frinzo
(`wasel_runtime.frinzo.fake`) that fails on purpose. `[service.frinzo]` turns it on (base
URL, business number id; the token and webhook secret come from `WASEL_FRINZO_TOKEN` and
`WASEL_FRINZO_WEBHOOK_SECRET`). One channel runs at a time: it cannot be combined with
`--whatsapp` (FZ8).

- **Sending (FZ2).** Each message has WASEL's own send reference, also sent as the
  idempotency key. A clear answer is final (accepted, or failed with Frinzo's reason). After
  a lost answer or "try later", WASEL asks Frinzo by that reference: found gives that result;
  not found allows one more send with the same reference; otherwise the message is
  "unknown", never resent, and listed on the operations page. Every send's last known result
  is saved (`frinzo_sends`, schema 27).
- **Receiving (FZ3).** `POST /integrations/frinzo/events` accepts only bodies signed with the
  shared secret (`X-Frinzo-Signature: sha256=<hex>`, an assumption until Frinzo's method is
  known). Each event is saved before the answer and handled from the saved copy, so a
  restart finishes it; a repeated event id is ignored.
- **Messages (CC8, FZ5).** Text and button choices go to the service as usual. The company
  menu is assumed to arrive as the choices `wasel-menu:order` and `wasel-menu:pickup` until
  Frinzo's menu is known. Messages older than 24 hours are not answered and are listed for
  staff, as are photos, voice and other kinds. A message handled more than an hour late is
  answered after a short apology.
- **Staff (FZ4).** A staff message pauses WASEL for that person (SN2); an echo of WASEL's own
  send is ignored. Assignment changes are recorded only, until the working rule is agreed.
- **Delivery results (FZ6).** Saved on the send; failures are listed on the operations page,
  with no automatic resend. Templates for the closed 24-hour window wait for Frinzo.
- **Not included (FZ7).** Reading earlier chats about an order (CC9).

Checked offline only: 15 tests against the pretend Frinzo. Not checked against Frinzo.

## WhatsApp test bridge (SV60)

Owner decisions W1–W4 (2026-11-18). A test path so the owner can talk to WASEL from real
phones before showing Talabetak. Simulator mode only; it does not replace the planned Frinzo
connection and assumes nothing about Talabetak's own WhatsApp tool.

- **In.** `serve --whatsapp` adds `GET /whatsapp/webhook` (Meta's verify check, answered only
  with `WHATSAPP_VERIFY_TOKEN`) and `POST /whatsapp/webhook`, which accepts only bodies signed
  with the app secret (`X-Hub-Signature-256`). Text, button taps, list choices and replies
  use the usual channel paths. A valid static location becomes a Google Maps link with
  the exact point sent by Meta. It uses the same sender, message ID and reply reference as
  text. A pasted link passes through as text with its URL intact. Case attribution and
  duplicate handling follow the existing reply rules. Invalid locations, photos and other
  unsupported kinds receive a bridge note. `menu` sends New order, Pickup and Change order.
  The shortcuts are `/order`, `/pickup` and `/change`.
- **People.** `WHATSAPP_TEST_PHONES` (`person=phone,...`) gives simulator people real phones,
  for example the merchant `fixture-merchant-sender`, the invented driver `synthetic:driver-7`
  and the Branch Manager `synthetic:fixture-branch-manager`. Any other number writes as
  `wa-unmapped:<digits>` and gets the usual reply for unknown senders.
- **Out.** Messages for a person with a phone go through the Cloud API: plain text, up to three
  short options as reply buttons, more or longer ones as a list (text over 1,024 characters
  goes first as its own message). Every sent message is also saved like the local channel, with
  Meta's message id as its reference, so replies to it are recognised and the test chat shows
  it. People without a phone are only saved. A failed send (for example outside WhatsApp's
  24-hour window) is reported as failed and not retried by the bridge.

**Setup.** In Meta's developer site: a Business app with WhatsApp, its test number, the test
phones added as recipients, and the app secret. Fill the `WHATSAPP_*` lines of `.env` (see
`.env.example`). Start the service, then a public tunnel to it, for example
`cloudflared tunnel --url http://127.0.0.1:8780`:

```bash
uv run python -m wasel_runtime --settings examples/whatsapp-test.toml serve --whatsapp --test-chat --auto-init --credentials-file .env
```

In Meta, set the callback URL to `<tunnel>/whatsapp/webhook` with the verify token and
subscribe to the `messages` field. The WhatsApp account must also list the app as subscribed
(`POST /<business-account-id>/subscribed_apps` with the access token); in the 2026-11-18 setup
it listed only Meta's own test viewer until this was done. Each phone must have written to the
test number within 24 hours before WASEL can write to it. The tunnel exposes only what the
service already guards: the operations view and test chat refuse non-local hosts, and the
channel routes need the channel secret. Coordination cases are started from the test chat on
this machine (delay, rejected cancel); WASEL then writes to the phones.

Checked: offline tests with a mock Meta transport, and live on 2026-11-18 from the owner's
phone (the menu arrived). Meta's temporary access token lasts about 24 hours.

## Sign-in and the playground (GA1–GA4)

Owner decisions, 2026-11-25. **Local runs are unchanged:** without `[service.sign_in]` the
operations pages, the playground and the test chat answer this machine only, with no sign-in.

**Hosted:** `deploy/playground.toml` turns sign-in on. Every operations page, the playground
and the test chat then need a signed session, and requests must name one of the service's
addresses (`public_hosts` or `WASEL_PUBLIC_HOSTS`). `GET /` leads to the playground. Two roles:

- **Staff** can do everything. Accounts come only from `WASEL_STAFF_ACCOUNTS`
  (`name=<hash>;name=<hash>`); make a hash with `python -m wasel_runtime.access hash`.
- **Grader** is the shared test account published in the README (accepted risk: anyone with
  the password can spend model calls; spending is watched by alerts, with no cap). It sees
  every page. Forms that change something, and parts marked staff-only, are removed from its
  copy of each page rather than shown disabled, and the server refuses those actions anyway.
  Private reviewer accounts (owner, 2026-12-06) have exactly this role under their own name and
  an unpublished password, from `WASEL_GRADER_ACCOUNTS` in the same `name=<hash>` form. A name
  already used by staff or the shared grader account is ignored. They add access only.

Sessions are a cookie signed with HMAC-SHA256 under `WASEL_SESSION_SECRET` (32+ characters),
`HttpOnly`, `SameSite=Lax`, and `Secure` behind HTTPS (`X-Forwarded-Proto`). Passwords are
PBKDF2-SHA256 hashes. Ten wrong passwords from one address in ten minutes pause sign-in for
that address. Removing a staff name from the environment signs that person out.

**The playground** (`/operations/playground`) drives the service through the test chat's own
endpoints, limited to one invented shop: the shop owner (its WhatsApp sender), a driver
(`synthetic:<shop>-driver`), and its own manager and staff (see below). Each grader sign-in gets the
shop used least recently (recorded as `playground_shop` in the operations action log) and sees
only messages since then. The grader may write only as its shop's people, see only its shop's
orders, and use handle-now, the clock and the page's one-click stories. Staff may open any shop. The simulator clock is shared, so +1 hour moves it for
everyone. **Start fresh** (`POST /operations/playground/fresh`, page token required) gives a
grader the next free shop and a new session cookie; for staff and local runs it hides what
happened in the shop before now (kept in memory until restart). Company steps and cases are
filtered on the simulator's clock, messages on the wall clock, so each session keeps both.

**One order at a time, own dashboards (owner, 2026-12-04).** On the hosted playground a grader
handles only the order at hand:

- Starting a story closes the shop's other open cases ("Playground: another story started"),
  cancels their timers and settles replies held for them, so nobody is asked "which order?"
  and an earlier story never wakes again (`playground.set_aside`).
- Each playground shop has its own branch manager and branch staff, as each story has a free
  driver. The shop's pickup branch is a desk, `<branch>--<shop>`, with its own contacts in the
  generated settings; the people keep their branch's names and the company data stays the
  branch's.
- When a grader's session ends (sign-out, Start fresh, the shop given to a new session, or the
  session's `session_hours` running out) the shop's open cases are closed the same way with
  "Playground: the grader's session ended". They stay in the database, out of view.

What the operations pages count depends on who is signed in (`wasel_runtime.viewer_scope`).
Staff see only real data: no playground shop and no recorded history. A grader sees the
recorded history and the cases opened in their shop since their session was given it, and
nothing of other graders; a case page outside that answers 404. Every page's top bar says
which. The filter sits below the pages: during an operations page request each read opens
temporary views named like the tables, so every query sees only those cases and what belongs
to them. Writes and background work never use it. Local runs without the pretend company see
everything.

The recorded history (`wasel_runtime.history`, `history_plays.json.gz`) is the 55 tuning
stories played by the live case agent on 2026-12-02 (46 passed), under their own shop,
`playground-history`, with renamed people. Every hour the background loop loads it again as a
snapshot frozen at the simulator's "now" (owner, 2026-12-04): the 49 finished plays end across
the four weeks before the last 12 hours; the 6 unfinished ones are still open, their last step
staggered over the last hours and their recorded next check still ahead until the next load (no
"No next check", no overdue check). Held replies are left out, and `controls.agent_allowed`
answers no for the recorded shop, so the agent never wakes a recorded case or schedules a new
check on it. A grader's own cases add to the history. Outcomes
counts it under the version name "Recorded test plays" in a grader's view only. Other
development versions stay out, as before. Times written inside trace details in local words
(such as "Friday 04 December, 10:00") keep the day they were played.

**The pretend company (GA5–GA7, 26 Nov).** `wasel_runtime.playground_company` builds it from
fixed lists and a fixed seed, shaped like the real company's route plan (which stays out of
the repository): 7 branches with their real region names, 61 routes over public Lebanese
place names, one driver per route plus 35 extra drivers, a manager and two staff per branch,
30 playground shops (`shop-01` … `shop-30`, watched by the agent) and 24 other shops
(`store-01` … `store-24`, not watched). Every person and shop is invented. A story's order
gets an invented customer in an area of the shop's branch and goes to the driver of the route
covering that area; if that driver already holds an order with an open case, another free
driver of the branch takes it. The playground's Driver chat follows the driver of the shop's
latest order. With `background_orders_per_day` (150 in the hosted settings) the service
creates other shops' orders during Beirut working hours (8:00–21:00) every 30 seconds and moves
them from warehouse to picked up to delivered, with a few delays, refused cancels and returns.
The step shares, the delay and cancel reasons (the company's bilingual labels) and the amounts
to collect follow the company's September 2026 orders (aggregates only). The hours are
compressed, so the line moves within one day. Warehouse steps are held by the branch, and
cancel steps by the office's system account. The agent never opens cases for them, so they
cost nothing.

The one-click late parcel records `No Answer لم يرد` from the route driver. The refused cancel
follows the company record. The driver attempts the delivery 23.5 hours earlier and records
`No Answer لم يرد` 3.5 hours later. The parcel returns to the warehouse 1.5 hours after that.
The office enters `Request Cancel` (`لم يرد اكثر من مرة`) under its system account half an
hour before the shop's refusal. Polling rejections first opens one rejection case, and the
earlier delay is attached to it. Those earlier steps and the driver's chat stay visible to a
grader, even though they come before the shop's lease. The playground's bottom line
counts the whole company's orders, deliveries and delays today.

The hosted settings, accounts, areas and company are generated, never edited by hand:

```sh
uv run python -m wasel_runtime.playground write
```

This rewrites `deploy/playground.toml`, `playground-accounts.json`, `playground-geography.json`
and `playground-company.json` from `examples/accounts.json`, `deploy/service.toml` and
`playground_company`; a test checks the committed files match.
Start the hosted service with `--settings /app/deploy/playground.toml`; it serves the test
chat by itself.

## Settings

Optional table in the runtime settings file:

```toml
[service]
usage_directory = "../data/usage"
semantic_review = true
lookup_wait_seconds = 60
worker_seconds = 1
max_turn_workers = 8
max_coordination_workers = 4
host = "127.0.0.1"              # "127.0.0.1", "::1", or "0.0.0.0" inside a container
port = 8780
log_level = "info"
operations_client_cidrs = []    # optional private/bridge CIDRs for container port forwarding
pickup_model_settings = "pickup-luna.toml"
coordination_model_settings = "coordination-decision.toml"
coordination_actor = "fixture-coordination-sender"
coordination_merchants = ["fixture-merchant"]
coordination_seconds = 60
geography_settings = "routing-intake.toml"   # optional, off when absent; paid calls
tracing = true                  # every step recorded in usage/spans.sqlite3 (docs/tracing.md)
tracing_content = true          # keep model inputs/outputs and texts (invented data)
tracing_langfuse = true         # send spans to Langfuse when LANGFUSE_* keys are set

[service.takeover]
quiet_hours = 2

[service.bursts]
wait_seconds = 4
longest_seconds = 30
```

## Running it

```sh
python -m wasel_runtime --settings examples/simulator.toml db-init
python -m wasel_runtime --settings examples/simulator.toml sim-init
WASEL_CHANNEL_SECRET=... python -m wasel_runtime --settings examples/simulator.toml serve
```

`serve` needs `OPENROUTER_API_KEY` (environment or `--credentials-file`) and makes paid model
calls for each order turn. It serves the web entry on `service.host` and `service.port`,
needs `WASEL_CHANNEL_SECRET` (16 characters or more), and logs startup, shutdown, and errors
without HTTP access URLs (`access_log=False`). Any configured usage ledgers (order, pickup,
coordination, geography) are created automatically if missing while existing limit checks
remain strict; pass `--auto-init` to initialize missing application/simulator databases on a
fresh volume. Use `--host`, `--port`, or `--log-level` to override `service.*` at launch.
`serve --console` instead talks to the service from the terminal as one sender (`--sender`,
default the fixture merchant), with no web entry: `/order`, `/pickup`, `/tap ID`, `/now`,
`/health`, `/quit`.

### Container deployment (S2 / S2b / S2c)

- `Dockerfile`: Python 3.12 slim + `tzdata`, locked `uv` install, non-root user `wasel`,
  `/data` volume, `HEALTHCHECK` on `/health`, plus a `test` target for CI offline tests.
- `docker-compose.yml`: runs `app` (`deploy/service.toml`, `--auto-init --host 0.0.0.0`,
  `--test-chat` off) bound to host loopback `127.0.0.1:8780:8780` with `restart: unless-stopped`
  and one local named volume `wasel_data:/data`. Optional `sim-chat` (`--profile sim`) runs
  `--test-chat` on `127.0.0.1:8781:8781` with its own `wasel_sim_data:/data` volume.
  Forwards `WASEL_COMPANY_TOKEN` (default empty so simulator mode stays active unless
  `[service.company_connection]` is enabled).
- `deploy/`: `service.toml` wires container-ready model configs (`deploy/pickup-luna.toml`,
  `deploy/coordination-decision.toml`; `deploy/geography-luna.toml` is ready for a mounted
  routing reference) whose usage ledgers and JSONL logs stay inside `/data/usage` and `/data/logs`,
  and includes a commented `[service.company_connection]` example (SV53 defaults).
  `deploy/Caddyfile.example` is a TLS reverse-proxy template exposing only `/channel/events` and
  `/health` publicly; reach `/operations` on the host loopback or via SSH tunnel
  (`ssh -L 8780:127.0.0.1:8780 user@server`).
- `deploy/azure/`: the hosted grader playground on one Azure VM (`compose.yml`, `Caddyfile`,
  `cloud-init.yml`, `create-vm.sh`), updated with `scripts/deploy-azure.sh`; see
  [hosting.md](hosting.md).

### VPS operations & recovery runbook (S2c)

1. **Secrets & `.env`:** Copy `.env.example` to `.env` (mode `0600`, outside Git) and set
   `OPENROUTER_API_KEY` and `WASEL_CHANNEL_SECRET` (16+ characters). Set `GOOGLE_MAPS_API_KEY`
   only when `service.geography_settings` is enabled, and `WASEL_COMPANY_TOKEN` only when
   `[service.company_connection]` is uncommented. Keep `deploy/service.toml` in simulator mode
   until Talabetak `T001`–`T009` adapters are ready.
2. **Pinned images & persistent storage:** Tag/pin immutable release images (for example a commit
   SHA or version tag, never floating `latest` during upgrades or rollbacks) and store `/data`
   on a single local named Docker volume (`wasel_data`, never a network filesystem). `serve`
   holds `.wasel.sqlite3.serve.lock` beside the application database while running so restore
   commands refuse to act while a writer is live.
3. **TLS, SSH-only `/operations`, and health checks:** Put Caddy (`deploy/Caddyfile.example`)
   in front of `127.0.0.1:8780` to terminate TLS and return `404` outside `/channel/events` and
   `/health`. Open `/operations` only over `127.0.0.1` or an SSH tunnel
   (`ssh -L 8780:127.0.0.1:8780 user@server`). Check `GET /health` (expects HTTP 200 and
   `"worker_running": true`; HTTP 503 means worker, timer, or coordinator failure).
4. **Online backup, verification, and off-VPS export:**
   - Take a live backup without stopping `app` (`sqlite3.Connection.backup()` +
     `PRAGMA quick_check` for all existing configured SQLite files, defaulting to
     `/data/backups/<UTC timestamp>`, writing `manifest.json` with roles, paths, byte sizes,
     SHA-256 checksums, and schema/package metadata only after all files succeed):
     ```sh
     docker compose exec app python -m wasel_runtime --settings /app/deploy/service.toml db-backup
     ```
   - Verify the backup set offline before trusting or deleting anything (`manifest.json`, path
     safety, byte sizes, SHA-256 checksums, and `PRAGMA integrity_check` on every SQLite file):
     ```sh
     docker compose exec app python -m wasel_runtime --settings /app/deploy/service.toml db-backup-verify --backup-dir /data/backups/<UTC-STAMP>
     ```
   - Export verified backups off the VPS (automatic pruning stays deferred): copy the verified
     folder from the container/volume (for example `docker compose cp app:/data/backups/<UTC-STAMP> ./backups/`
     followed by `rsync`/`scp` to off-VPS encrypted storage, confirming the copied `manifest.json`
     and SHA-256 checksums match).
   - **Important snapshot caveat:** online `db-backup` copies each SQLite file atomically at its
     own moment, so each database is internally consistent, whereas different SQLite files in
     the set (`wasel.sqlite3`, `simulator.sqlite3`, `usage/*.sqlite3`) may reflect slightly
     different timestamps. Stop `app` first if you need one frozen cross-database instant.
5. **Upgrade workflow:**
   1. Run `db-backup` and `db-backup-verify`, and export the verified backup off-VPS.
   2. Stop all writers: `docker compose stop app` (and `sim-chat` if running on the same data).
   3. Switch to the new pinned image, run the explicit migration (never silent on startup;
      `serve` fails fast before opening model endpoints if `user_version != SCHEMA_VERSION`):
      ```sh
      docker compose run --rm app python -m wasel_runtime --settings /app/deploy/service.toml db-upgrade
      ```
   4. Start the new container (`docker compose up -d app`) and verify `GET /health` returns HTTP 200.
6. **Rollback workflow (image + backup pair):**
   1. Inspect `application_schema_version` and `app_package_version` in the target backup's
      `manifest.json` (or `db-backup-verify` JSON output) to select the matching older image.
   2. Stop all writers (`docker compose stop app`) and switch Compose back to that matching
      pinned old image.
   3. Restore the verified backup (`db-restore` verifies the backup set first, rejects active
      `serve` locks/SQLite writers and incompatible schemas, moves existing files, `-wal`/`-shm`/
      `-journal` sidecars, and unbacked-up configured SQLite files into `/data/recovery/<UTC-STAMP>/`,
      and rolls back or reports exact manual steps on partial failure):
      ```sh
      docker compose run --rm app python -m wasel_runtime --settings /app/deploy/service.toml db-restore --backup-dir /data/backups/<UTC-STAMP> --confirm-stopped
      ```
      *(To recover an older-schema backup onto a newer image before running `db-upgrade`, pass
      `--allow-older-schema` and run `db-upgrade` immediately afterward.)*
   4. Start the container (`docker compose up -d app`) and verify `GET /health` returns HTTP 200.

Checked on 2026-11-17 by starting the real server: health, a refused request without the
secret, an unknown sender's fixed reply read back from `/channel/sent`, and a clean stop. No
order was run through it with a real model. Container build, healthcheck, and Compose checks
run in GitHub Actions (`checks.yml` `container` job); Docker was unavailable on the local
Windows host.

## Limits

- One service process per database: the per-person, per-case, and per-poll locks and
  bounded worker pools (`max_turn_workers`, `max_coordination_workers`) are in-process, and
  SQLite requires a local named volume (never a network volume). Windows installations include
  `tzdata` (`pyproject.toml` `win32` marker) for `ZoneInfo("Asia/Beirut")`, and
  `live_coordinator` serializes concurrent appends to `diagnostics_file` under a lock.
- Reply-triggered and scheduled case wakes share `max_coordination_workers`. Attributed
  replies save their wake and participant role to SQLite before dispatch. An intake worker
  can take another turn while that wake waits, and the deadline sweep can resume it after
  restart.
- Several threads write to the service's SQLite files with WAL mode enabled at service
  startup, a 5-second busy timeout (`BEGIN IMMEDIATE` on direct connections), and no hidden
  retry on uncertain commits (`UnknownCommit`); multi-thread write contention and
  reservation conservation are exercised in offline concurrency tests.
- Stops other than delivery and unverified outcomes (company validation blocked after
  confirmation, a changed confirmation, unexpected errors) are shown but have no action; for
  a validation block the merchant is not told.
- Jobs stopped before schema 23 have no reason or claimed message, so no action is offered.
- The operations view was checked in a browser on invented data with a scripted model only.
- The older workspace playground pages still have their own composition until P9.
