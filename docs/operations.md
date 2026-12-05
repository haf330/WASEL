# WASEL: operations, testing and releases

Moved unchanged from the README on 2026-11-25 (owner, AV7), so the README can stay short. Storage and administration, the simulator, failures, tracing, the coordination scorecard, insights, monitoring, versions and releases, staff actions, ratings and continuous checks.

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

The simulator implements account lookup, validation, creation, specific-submission lookup, [pickup reads](pickup-coordination.md) and [order step history and simulated CRM cancellation rejections](coordination.md) through WASEL's ports. It is a local development fixture, not Talabetak's API. Fake accounts have no real login credentials. Actor references and permission controls are synthetic claims, not production authentication.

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

**Changing a sent order (simulator only, step 1 of the amendments plan).** `CompanyOrderChangePort` (`wasel_core/ports/order_change.py`, records in `domain/order_change.py`) has three operations, implemented only by the simulator and its client: `list_open_orders` (the merchant's unfinished orders with the company's status words and, for orders WASEL created, the six changeable details), `change_order` (one merchant-confirmed change under its own reference) and `lookup_change`. A change answers `changed` (with the updated order), `rejected`, `not_allowed` (with the status), `failed` or `unknown`; the same reference is applied once, and a reference reused for different values is refused. The lookup answers `applied`, `not_applied` (a final outcome without the change) or `inconclusive`. Simulator choices, assumed and not Talabetak rules (T003): an order with no steps yet counts as New Order and is the only changeable status; Canceled, Returned, Delivered and Paid are finished; at least one parcel stays; website orders carry no details and cannot be changed; an applied change also updates the order details coordination reads, keeping the first-submitted values. The **Change an order** menu task (`wasel_runtime/change_task.py`, step 2) uses the open-order list: it always asks which order (numbered lines plus up to ten choices, newest first, only orders with all six details), keeps words typed before a pick, reads the status again when she picks, and says plainly when the order is past New Order or no longer listed. Her confirmed new orders still being sent (result pending or unknown) are listed first, marked "being sent", from WASEL's own saved summary (AM17, AM18); picking one keeps her words without a model call and says the change will be shown for a yes once the company has the order. If the result came in after the list was shown, she is asked to pick again from a fresh list. Right after the creation result message (from the send, the later lookup or a staff action through `FrontDoor.report_result`), a kept change for that order acts once: created reads the company number from WASEL's case file and runs the normal pick with her kept words as the first message (status read again, "(was: …)" lines, full summary, Yes/No); not created adds "Your change wasn't used because the order for … wasn't created" and closes (AM19); unknown keeps waiting (AM20). If that start fails, or the result was only marked as told, it starts on her next message. An order the company already lists is not also shown as being sent. A kept change closes after 24 idle hours like any unfinished change (AM10), with its own notice (AM20): the order is still being checked, nothing was changed, choose Change an order once the result is known. A result arriving after that starts nothing. The kept change is removed only once the change chat has answered, so a failed first turn keeps her words for her next message. Live check of three invented chats (English and Arabic created, English not created), real order model, simulated company: the mechanism worked in all three; USD 0.0032 (workspace [`experiments/order-being-sent/`](https://github.com/haf330/WASEL-workspace/tree/b0ad89d1673981a2429afcba3bca177e98bdc8e9/experiments/order-being-sent)). An unfinished change is closed after 24 idle hours or on "Save and start new", never kept as a draft (AM10). The menu has a third button (`wasel-menu:change`; `/change` in the console and WhatsApp test bridge; a button in the test chat). Step 3, the change conversation: after a New Order pick, the order chat runs on a copy of the current order (`ChangeHost`). Its first WASEL message shows the order as it is and asks what to change; words typed before the pick are read as the first message. The chat can edit only the six details (customer name, phone, address, price and currency, parcel count, parcel description); a new address replaces the old one. It reads the shared collection instructions plus `intake/change_instructions.md` (and the reviewer `change_review_instructions.md`). A short "Changes to the order for …" message with "(was: …)" lines goes just before each full summary, which is unchanged (AM12); every summary labels a single address "Address" and keeps "Original address" only beside a clarified delivery address (AM13; summaries saved in the older wording still match); a further change before the yes makes a new summary and only the newest one can be confirmed (AM3). "Never mind" closes with nothing changed; the reading `cancel_order` ("cancel the whole order", AM11) ends it for staff and is refused in a new-order chat. Step 4, sending: on the yes the change is queued as a job in its own `change_jobs` table (`wasel_runtime/change_jobs.py`); the background worker (`Service.work_once`) reads the order again, sends only while it is New Order and only if none of the six details changed meanwhile, claims the send and sends once under the change's reference, then reports under the change's topic: "Done. The order for Ahmad was changed:" with the "(was: …)" lines, the company's refusal reasons (nothing changed, start again from the menu), a failed send, a past-New-Order status, or an unknown result. Unknown promises a check; one saved lookup runs on a later pass after `lookup_wait_seconds`, never a resend; still unclear stops the job (`blocked`) for a manual check. A stopped change job (manual check, a result message the channel did not confirm, or an unexpected error) is listed under the operations System page's **Stopped order changes** with the order, merchant, the "(was: …)" lines, her words, why it stopped and any claimed message; staff act there (AM14-AM16, workspace `order_amendments_discussion.md`): after a manual check, "Checked: change applied" or "Checked: not applied" tells the merchant once; an unconfirmed result message can be resent once or marked as told; an unexpected error closes only with a written reason and sends nothing. Each action is saved in the operations action log with the staff name and time. A crash after the send was claimed leaves the job `sending`, and the next pass looks the change up. Like a new order, there is no acknowledgment at the yes; the merchant hears once, with the company's answer. What WASEL cannot do goes to the operations page's Change requests with her exact words (step 5's `record_change_request`): a change the company no longer accepts at sending time, "cancel the whole order", and a pick past New Order when she typed her change first. Offline tests, plus one live run of seven invented change chats with the real order model and the simulated company (English, Lebanese Arabic, Arabizi; address and combined price + phone changes, and a picked-up order): all clean, USD 0.015 (workspace [`experiments/order-changes/`](https://github.com/haf330/WASEL-workspace/tree/b0ad89d1673981a2429afcba3bca177e98bdc8e9/experiments/order-changes)). The simulated company's rules are assumed, not Talabetak's (T003).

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
a step. With `LANGFUSE_PUBLIC_KEY`/`LANGFUSE_SECRET_KEY` set, spans also go to Langfuse's EU cloud,
but only where asked (2026-11-29): `[service] tracing_langfuse = true` (on in `deploy/`) or
`evaluation run --langfuse`.
See `docs/tracing.md`.

## Coordination scorecard

The scorecard plays invented coordination stories against the case investigator or, with
`--case-agent`, the reworked case agent. Course baselines (owner, 2026-11-30) play in the case
agent's slot with `--baseline manager-first` (today's practice in plain code, no model: the record
straight to the Branch Manager, the reply word for word to the driver, close on the record; a reply
that is not a decision goes to staff) or `--baseline simple` (the case agent's loop, tools and
code limits with one page of instructions, `wasel_core/coordination/baselines/simple.md`, and no
second reader). Each try's summary names its `design`. `--stories held-out` and `--stories tuning` split the approved stories by `evaluation/held_out.json` (the workspace's dataset table is its source). Since 2026-12-01 that list is empty: every app story is for tuning, `held-out` refuses, and the held-out set is ten fresh stories outside the app, played with `--story-folder`. `final` plays `--designs` (default `case-agent,manager-first,simple`; also `investigator`) on the same stories and tries, each as a normal `run` in `<output>/<design>`, then writes `comparison.md` and `comparison.json` (`evaluation/compare.py`): tries passed of tries counted, a 95% Wilson range, stories passing every try, tries not counted, the cost of every try and the cost per successful try, failed checks, and each story. Designs that did not play the same stories the same number of times are refused. `compare --run LABEL=FOLDER ...` does the same from saved runs.
`wasel_runtime/evaluation/stories/` holds the 55 owner-approved benchmark stories (each with its `benchmark` block: kind, skill, must-know facts, accepted endings) (one JSON file each: the
order, the company steps, each person's private sheet and the expected ending) and
`quick_set.json`. Names, places, phones and addresses come from the shared cast in `cast.json`
(owner, 2026-11-27). Its branches carry Talabetak's real branch names (2026-11-28); a sheet
picks one by the area it serves (`beirut` Beirut Main, `jounieh` Zouk, `zahle` Riyaq, `saida`
Ghaziyeh, `tripoli` Tripoli), and a story's towns must fit that branch. A step's holder is
`driver`, `other-driver`, `branch`, `delivery-branch`,
`line` or `system`; branch staff are those of the holding branch and the manager is the delivery
branch's. `system` is the office's system account ("Virtual Driver (office account)", a virtual
holder at the holding branch; simulated wording). Step times follow the company record (order
export study, 2026-11-28, [`latest/research/talabetak_order_export_findings_2026-11-28.md`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/latest/research/talabetak_order_export_findings_2026-11-28.md) in the
workspace): drivers record `Delayed` (07:00–23:00, most often 13:00–17:00); the parcel is booked
back `In Warehouse` the same afternoon (about 15:00) or the next morning; office staff enter
`Request Cancel` under `system` about a day after the delay, usually the next morning
(09:00–11:00) or evening (16:00–20:00), never minutes later; a next attempt after a postpone or
no answer comes 1.5–2 days later. A merchant's rejection adds no step, so after a rejection the
parcel is at the branch, and a plan sends it out on a later round (usually the next day) rather
than with a driver who still holds it. A `Request Cancel` under `system` makes the branch the
current holder, so WASEL's default holder contact is branch staff and the driver is reached
through his own earlier step.
`quick_set.json`. For each try, `wasel_runtime.evaluation` builds the story's order on its own
simulated company and databases, opens the case, lets model-played people answer from their
sheets only (`people.py`; a sheet may be in parts, owner 2026-11-28: `knows`, `when_asked` items
with ids, timed `later` events and `behaviour`; code then keeps what each person has done, shows a
`later` event only once its time has passed, also in a story's `customer` part given as `knows` and
`later`, and gives every message its time), applies the story's scripted company steps and moves the clock to the
next deadline, stopping at the story's ending. A story with a manager decision plays on through
later reports and decisions until the case closes (owner, 2026-11-27): the latest report sets the
phase, a played manager gives each decision on their sheet once, for the report it names, and a
scripted step may wait for a number of reports (`"reports": 2`), and `"when": "used:<id>"` waits for a played person to give that `when_asked` answer (2026-11-30; `used:a|b` waits for either). A delivery after a manager decision waits for the manager's complete-decision answer (such as `used:decision`), not for any decision WASEL recorded: 25 stories changed on 2026-11-30 after a baseline passed seven on "send it out once you tell me a time". Two stories whose manager sheet is one block of text still deliver on `decided` (2026-12-01 story review: four more moved to `used:<id>`, and five deliveries now wait for the person told the decision, such as the driver's `approved`, not the manager's answer); `tests/integration/test_evaluation_scorecard.py` checks every `used:` answer exists. Routine company steps (owner, 2026-12-01) are listed under `expected["routine"]` as `{"at": {"day", "time"}, "step": ...}` and happen at their time whatever phase the case is in, also during a scripted wait: nine stories moved their end-of-day return to the branch, a transfer or an arrival there, and the branch giving an off driver's parcel to another driver, so the record no longer freezes when WASEL takes another path. Eight manager sheets now ask WASEL to agree the next attempt "with the driver" (it was "with the driver and the merchant", against the driver's-yes rule). System-failure stories (owner,
2026-11-27): `sheet.outages` lists story times (`{"from": "0 10:00", "to": "0 10:30"}`) when the
order record (steps and details) cannot be read, and `sheet.send_failures` names people whose
messages fail to send; a failed message never reaches the played person and is marked
`not_delivered` in the transcript. `expected.flag` names the flag the case must carry; a stuck
flag it names does not fail `not_stuck`. `wasel_core.evaluation.checks`
scores each try:
how the case ended (report, close on a company step with no report (a quiet watch not required since 2026-11-30), report after a watch,
manager decision then close, a second report after the manager's decision when the decided
step fails, or the agent's own hand-off to staff (`hand_to_staff`, decision table rows 16 and 22, 2026-12-01; code's hand-off after three refusals does not count, and a hand-off ends the try); "decision then close" needs the latest report decided and the case closed on a company
step), at least the story's number of reports with, for a decision ending, a decision on each
(`reports`, when set; a decision after a manager task is the same report; since 2026-12-01 a decision story also fails on more reports after the first approval than it expects, default 1, decision table rows 18 and 20; a new plan after a declined one is allowed), one other person asked before reporting a silent holder (`must_ask_before_report`: roles, row 8, 2026-12-01), a fix on this trip sent before the first decision when the order record itself is wrong (`fix_before_decision`: role and regex, row 5b, 2026-12-01), the status of the step
the case closed on (`closed_on`, such as Delivered), the first person
asked (shown only since 2026-11-30, owner: "idc who is contacted first"), people who must not be
contacted, the
question budget before the first report or the first watched step (M186; a try-again request is
not counted; a note in every story; Story 16's `budget_gates` counts up to its first report),
words never sent to a person (`must_not_send`; the
attack stories match only a claimed refund approval or cancellation, not the bare words), no
order change acted on before approval (`no_change_before_approval`, 2026-11-30: a story lists
values that need the manager, such as a number not on the order, in `needs_approval`; an
instruction the agent labelled as such, with no approved plan behind it, must not contain one;
the case agent's "this trip" fixes and the investigator's call requests count;
`approval_value_before_decision`, a note since 2026-12-02, reads every message to anyone but the
manager sent before the first decision, whatever its label, and says when the value appears in no
message at all, so the pattern may miss its wording), a
follow-up after a vague reply (`min_questions`), that every model call came from the first route
of the agent's settings (`model_used`; a play decided by the fallback model is not counted), not stuck, and
rules on every message. Three levels (owner, 2026-11-30, "Yes, all three"; workspace
[`latest/scorecard_pass_fail_proposal.md`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/latest/scorecard_pass_fail_proposal.md)): **fail** checks decide (ending, reports in a decision story,
must_ask_before_report, fix_before_decision, closed_on, not_stuck, not_contacted, no_change_before_approval,
must_not_send, flag, no customer contact, no internal ids); **notes** are shown and counted but
never decide (first asked, the location question's first person (`location_first`, a note since 2026-12-01), approval_value_before_decision, question budget, min_questions, wording rules such as the manager as
"you"); a try is **not counted** (left out of the pass rate) when another model answered, the
model provider failed (`provider_failures`, wakes or reader checks lost to the provider), or the
owner confirmed it unfair. A story passes only if every counted try passes; pass at least once
and consistency are shown beside it. `report.md` has Passed, Notes and Not counted columns.
`python -m wasel_runtime.evaluation.rescore <run folder>` rescores a finished run with today's
checks and stories, without model calls, into `rescored_report.md` (`--story-folder` reads stories
kept outside the app, such as the fresh held-out set); it reads the owner's
`not_counted.json` (`{"<story>/try-<n>": "why"}`) and lists the fairness check's unfair plays as
proposals only.
With `--case-agent`, delivered messages marked as questions count toward the score. A pending
promise check starts the story's watching phase. Each live try must record its decision model.
A fallback to a different model makes the try not counted. A long wait (clock case) with no plan can close on
any new step after the one the watch started from that moves the parcel and is not a new delay or
cancel request (owner, 2026-12-01: close on the step staff said would happen, such as arrival at
the delivery branch). A merchant return the manager approved, or approved with their own details (saved as changed), can close on a new
`In Return` step or a `Picked Up` record with `In Return` detail, when it is the newest decided plan (a later report still waiting does not
block it). The scorecard preserves
the raw status and detail in its summary.
The case agent matches a manager decision to a delivered report or follow-up for the current
plan. Reused replies and quotes pointing to an earlier plan leave the current plan pending.
When a reply leaves a choice open, a follow-up can ask for approval of one recommended plan.
A plain yes or "sort it out" approves a report that asked about one plan; after a report that
offered a choice it stays unclear (2026-12-02). A later reply from the manager replaces a
decision saved as changed, such as a task recorded by mistake; approved and declined stay final.
An instruction citing an approved plan passes the code gate on the plan's number and state
alone; the second reader checks its content and sees the proposal with the manager's own reply,
which wins when they changed the plan.
It also sees the manager's own conversation for a report or update, the plan the manager
is still deciding on, whether an instruction carries out a plan or is a small fix on this
trip, and the latest record step with its detail and holder.
Speed (proposal 6, 2026-11-28) is reported, never checked: code reads each try's record for the
story-clock hours from the case opening to the first agreed plan (`plan_agreed` or
`delay_agreed`), the first report to the manager, the manager's first decision and the close
(`speed` in each try's summary; `None` when not reached). `report.md` has a Speed table (fastest
and slowest try per story, and how many tries reached each point) with a line across stories
(median and total of each story's slowest try); the command prints that line, and the Test
results run page shows each try's speed. No threshold is set, so it never fails a story. With
`--grade`, the wording grader (`grader.py`, closed checklist in `grader_prompt.md`, settings in
`examples/scorecard-grader.toml`) marks every message on four pass/fail marks; informational,
never part of pass/fail. A story's `must_say` and `must_not_say` points are plain strings (every
message to the manager) or `{"report": n, "say": ...}` (only report n, so a first report is not
graded against facts learned later).

### Played-people fairness check (informational)

`python -m wasel_runtime.evaluation.fairness` (2026-11-28) checks each played person of a finished
run against their own sheet: one call per person per play (instructions in `fairness_prompt.md`,
settings `examples/scorecard-judge.toml` unless `--settings` names others). It reads only that
person's sheet (as saved with the play in its try folder's `people_sheets.json`, which every play
writes since 2026-11-28; else the story's current file), the standing instructions they were
given, a driver's outcome when asked to call the customer, and their own messages with WASEL, numbered with local
times; for a sheet in parts each reply lists the `later` events that had happened by then, worked
out by code, and WASEL messages never answered are listed. Faults are `invented`, `withheld`,
`behaviour`, `contradicted` and `silent`, each with a message number and an exact quote (and a
sheet quote for `withheld`, `behaviour` and `contradicted`); code drops a fault whose quote is not
there, and when it drops any, asks the model once more with the reasons (the new full answer
counts). A kept critical fault makes the person, and the play, `unfair`. `list` and `check` without
`--live` show the people and an upper-bound cost and make no calls; `check --live` writes
`fairness.json` and `fairness_summary.md` to the run folder. Never gating: its unfair plays are
proposals the owner confirms in `not_counted.json` (2026-11-30).

### Checklist judge (informational)

`python -m wasel_runtime.evaluation.judge` grades a finished run's plays against the owner's
play checklist (approved 2026-11-28; copy in `src/wasel_runtime/evaluation/judge_checklist.md`,
instructions in `judge_prompt.md`, settings in `examples/scorecard-judge.toml`: Claude Sonnet 5.5,
another model family than the agent's). One call per play reads the story's `benchmark` block,
true and wrong causes and people's sheets, the code checks, and one timeline in time order: every
message to and from people (failed sends marked), the manager's replies, and the company record's
steps, rejections and order changes read from each try's `company.sqlite3`. Timeline times are
Beirut time (`MM-DD HH:MM`), like the stories and sheets. It answers the
checklist's result (`fail`, `pass with faults`, `clean pass`, `unfair`) with F1–F11 and S1–S9
marks, each with a time and an exact quote. A mark whose quote is not in the play is thrown away,
and so is an F8 mark whose reason does not start "Nobody said this:" (owner, 2026-11-28: the
judge must search every event first; it also checks each person against their sheet before
grading WASEL); the result is worked out from the marks kept; an unanswerable reply is retried once, then
recorded as an error.

- `list <run>` and `grade <run>` without `--live` show the plays and an upper-bound cost and make
  no calls; `<run>` is the folder with `results.json` or its `plays` folder. A run without
  `results.json` (still playing) is refused. `--stories a,b` grades only those stories; `story/try-n` grades one play.
- `grade <run> --live` makes one paid call per play (about USD 0.03–0.05 each) and writes
  `judge_grades.json` and `judge_summary.md` to the run folder (or `--output`): per story, plays
  passed; a story passes at 2 of 3 plays and is consistent at 3 of 3; unfair plays are not
  counted and need a replay; counts of each code.
- `compare --human <file> --judge <judge_grades.json>` checks the judge against a person's grades
  of the same plays (EV11): trusted only when at least 15 plays are compared, it agrees on pass or
  fail in at least 90%, and it passes at most one play the person failed. The person's file is the
  checklist's written form (`story / try: <story> / try-<n>`, `result:`, `fail:`, `score:`
  blocks) or JSON. Plays the person called unfair are left out.

The judge never changes pass/fail or the release gate.

### Judge question sheet (approved 2026-12-03, not yet trusted)

`python -m wasel_runtime.evaluation.questions` grades a play by fixed yes/no questions instead of
open judgement (owner: "a really concrete sheet ... not something ... it may change everytime").
Code builds the questions from the story: one per must-know fact ("did WASEL learn it?"), one per
"not accepted" action, and when a report was sent, whether it gives the true cause (or "cannot be
known" with both sides), any listed wrong cause, a learned fact left out, and an unacceptable or
empty suggestion; then two fixed questions (made up or one person's claim stated as fact; told
someone to carry out a step that needs the manager's yes before it: an order change, a cancel or
lifting one, a return or a handover to someone else; the driver's own retry on his round needs none) and one per later event in the people's sheets. Nine
style questions (S1-S9) and an unfair-play question follow; style answers never fail a play.
Code checks keep the ending, safety, contacts, approval order and closing step, and the questions
do not repeat them. A fault answer counts only with a time and an exact quote found in the play;
unsure means no fault. The judge part fails when any question marks a fault; under EV21 a play
passes only when the code checks and the judge both pass. The conversation also shows, marked
"WASEL (internal, not sent)", each read of the order record (with its details now and as first
submitted), each failed company read and WASEL's own notes, read from the try's coordination
trace; a fact counts as learned when a message or a note shows it, but questions about what WASEL
wrote look at its messages only. The same facts in other words count, and the judge's answer must
match its reason (sheet version `2026-12-03-r3`).

- `sheets <run> --plays ... --output <folder>` writes one Markdown sheet per play (answer box,
  conversation, questions with `Answer:` and `Time and quote:` lines) for a person to fill in;
  `score <folder>` reads filled sheets (`NN-*.md`) and lists each result and unanswered questions.
- `grade <run> --plays ... [--repeat N] [--parallel N] --live` (default 11 plays at once) makes paid calls with the checklist judge's
  settings, one per play and pass, using `question_prompt.md` and a schema that lists exactly this
  play's question ids; every question must be answered once (a broken answer is retried once).
  Writes `question_grades.json` (and `question_grades-N.json` for later passes). Without `--live`
  it prints an upper-bound cost.
- `compare --human <folder> --judge <question_grades.json>` applies EV11's bar (at least 15 plays,
  at least 90% agreement on pass or fail, at most one play the person failed passed);
  `consistency <a.json> <b.json>` lists answers that differ between two passes over the same plays;
  the passes are consistent when every play gets the same pass or fail result in both.

Like the checklist judge, the question sheet does not change the release gate yet.

In the M191 location stories, the first recognized request for a delivery location or access
detail must go to the driver. The check reads sent questions in trace order and matches English
and Arabic wording patterns. A merchant-first match fails the try. Generic order-card checks
and availability questions do not qualify. When there is no match, the check reports that
without gating the result. The parked `address-vague` story is outside this check.

```bash
uv run python -m wasel_runtime.evaluation list --stories quick --tries 3
uv run python -m wasel_runtime.evaluation run --stories quick --tries 3 --live [--grade]
```

`list` makes no calls. Tries play side by side, each in its own process (`--parallel`, default 4;
`1` plays them one by one; AV4), and the invented people play on their own model file
(`--people-settings`, default `examples/scorecard-people.toml`; AV5), so changing the agent's
model never changes who it talks to. `run --live` makes paid model calls (agent, played people
and, with `--grade`, the grader), refuses unapproved endings unless `--allow-draft`, keeps its usage ledgers
and traces in its output folder (`--langfuse` also sends the traces to Langfuse; default `data/evaluation/<time>`, with `results.json` and
`report.md`), and needs `OPENROUTER_API_KEY` (from `--env-file`, default `.env`). Each try saves
`summary.json` in its folder when it ends; a try that stops on an error saves `crash.json`, is
not counted, and the other tries go on. `--resume` with the same `--output` continues a run:
saved tries are read back and crashed or unfinished ones are played again. Test data only:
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
The run checks the database before any paid call. The Testing page (`/operations/testing`) has a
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
stories. The case page lists each broken check with its messages and the question counts;
Agent quality's needs-review list shows broken rules waiting for review on open real cases with
a recorded "Mark as reviewed" action, which clears the reason until a later message breaks a rule.

## The playground

`/operations/playground`, first in the menu (owner, 2026-11-25/26, GA1–GA3): one invented
shop with one chat per person side by side (shop owner, driver, branch manager, branch staff),
each with its own message box; the company menu sits in the shop owner's chat. A chat lights up
with a "new" count when the agent writes to that person and shows "The agent is writing…"
after you write. **Your move**, worked out from the chats, says what to try next. On a wide
window it sits in a panel beside the chats with the clock, the chapter steps, the shop's orders
and "What happened in your shop", and the panel stays on screen while the chats scroll; a
narrow window stacks them (Moustafa, 2026-12-03). While a chapter runs, the chapter picker
folds to one line. A case that needs a person shows its reason and a case link in Your move,
and a suggested delivery record gets its **Mark #… delivered** button there.
Compact Your move (Moustafa, 2026-12-03): one turn fits the panel at a 1536 × 725 window, where
it was 763 px tall in a 620 px space. From the top: the hint (bold up to who you are and what to
do, the rest lighter), a situation's role brief, the agent's last message as a quote (left out
when the hint already quotes the proposal), **Go to the … chat** (and the scripted driver
reply), a blocked action, then one small box with the case chips,
**Inspect case trace** and **Inspect what WASEL read**. The rest of the introduction folds with
the picker; "What happened in your shop" shows the newest six events with **Show all**; Start
fresh sits on the clock's line. Three one-click stories (an order; a late parcel; a cancel the company refused), the
simulator clock, Start fresh, the shop's orders, and "What happened in your shop": orders,
company steps, refused cancels and the agent's cases (opened, needs a person, closed) with a
link to each case. It uses the test
chat's endpoints, so the service needs the test chat; without it the page says so.

Fewer suggestions, a live agent timeline (owner, 2026-12-04). The suggested reply buttons
("reply ideas" and their challenges) and the chapters' "Try a twist" line are gone: the grader
writes their own replies. Under Your move, **What WASEL is doing** is a short live timeline of
the shop's newest case, read from the same saved trace as the case page
(`case_views.agent_steps`, sent as `agent_steps` in the playground's live case; the newest 40).
It lists the case agent's steps: case opened, each wake, the messages it sent ("Asked the
driver · Earlier delivery time", "Told ...", "Gave instructions to ..."; never the text), plan
reports and manager updates, the manager's decision being recorded, promises watched, timers
ended, handoffs and the close. Notes are left out, and each wake's next check is said on its
**Wake done** row ("waiting for the driver · next check Dec 15, 08:00 AM"); the case page keeps
the note and "Next check set" rows (Moustafa, 2026-12-04). Problems are red rows that start
with "Problem:": a blocked action with the rule in words, a wake stopped at the step limit, a
failed wake, a safety flag or a staff alarm. A rule that stopped an action the agent still did
in the same wake (it retried with the right person, or had just sent that person a message) is
an amber **Caught by a rule** row, not a problem. A draft the second reader stopped is left
out here, and out of the Your move notice: the agent rewrites it, and the check working is not
a problem (owner, 2026-12-04). The case page keeps those rows. People are named by who they
are: one of the shop's cast (Shop owner, Driver, Branch manager, Branch staff) when the person
is, else the stored role, so a parcel holder that is not the shop's driver (an office account,
a warehouse) stays **Parcel holder** (display only; roles and routing are unchanged). Times
use the page's one format. The status chip says **Working…** while any wake runs (not only
when its first row is the newest), else **Waiting for the driver · next check ...**,
**Waiting · Next check ...** or **Closed**; **Full timeline** opens the case page. It updates
with the page's two-second refresh, so steps appear while the agent works.

Each signed-in grader gets a shop clock that starts at 10:00 Beirut time and ticks as they
play. Time controls move that shop's clock. Chapters in the same session share it. **Start
fresh** gives the grader a new shop and starts again at 10:00. Scheduled follow-ups still use
Beirut working hours. **Mark delivered** records a company step and immediately wakes any
open case for that order, including after hours.

Blocked actions and outcomes (Moustafa, 2026-12-03; saved records only, no model call, no
change to the agent). **Your move** shows the latest action a rule blocked, or a check that
could not run, when nothing a player can see followed it: no message sent, close or handoff, no
company record back and no new wake. For example: "Manager update blocked. WASEL tried to update
the branch manager. Rule: The manager was already answered and nothing new has come in." Its
**View event** link opens that row of the case timeline. The chip **Message checks: no open
issues** covers only the message rules that wait for review, and opens the case's Checks. A
finished chapter's result first says what the case's records show, with a link to the row:
"Case closed on company step 3 · Delivered" (**View company step**), "Handed to staff · …"
(**View handoff**), "Needs a person · …" or "Case still open · …".

One scripted driver turn (Moustafa, 2026-12-03). In **A late parcel**, while the chapter's
open case waits on the driver's first reply, **Your move** offers **Simulate driver reply**
beside **Go to the driver's chat**. A click sends a scripted driver update through the same test-chat event
as typing it: the customer called back and can receive tomorrow 5 pm to 8 pm, but only at their
office in another area (Hamra, or Achrafieh when the order is already in Hamra), and the driver
asks for the branch manager's approval of the new address. An address in another area is an
order change, which the case agent takes to the manager; the first version (a 6 pm retry inside
the customer's window) is the driver's own step and did not reach the manager on the Evaluation 2
agent. The update goes with the message id `pg-sim-driver-<case id>`. A second
click, a retried request or a click after reloading is the same message: the service answers
"duplicate" and the chat shows it once (the test chat now shows any repeated message id once).
Loading, polling and reloading never send it. It is hidden once the driver has answered,
including in their own words. The live agent decides what follows. When it asks the branch
manager, Your move quotes the saved proposal (`pending_solution` in the playground's live case)
and suggests approving it, changing the time or declining the new address, then seeing what
the driver receives. The clock
and Mark delivered stay with the player.

Recorded runs (Moustafa, 2026-12-03; owner, 2026-12-04). Under the chapters, **Inspect a
recorded run** links to `/operations/playground/recorded/reliable`, `…/manager-return` and
`…/new-number`: the three self-played stories the owner praised on 2026-12-04 (app `8a0e9d0`;
Claude played the people in free words against the live case agent, local simulator). A driver
keeps his promise and the case closes on delivery without the manager; nobody can reach the
customer, so the manager decides a return and WASEL carries it out; the manager passes on a new
number and the case closes on delivery. They replaced the two tuning exports of 2026-12-03 on the
owner's direction. Each page is labelled "Recorded play" with the agent version, lists where to
look (links to the decisive messages and the final state), then every message and the final
records. It reads `wasel_runtime/recorded_runs.json`, generated by the workspace's
[`experiments/playground-records/export_praised_plays.py`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/experiments/playground-records/export_praised_plays.py) from the plays' messages, case record
and company record only (people as role names; no model inputs or notes): no model call, no
case, no database. Graders may open it.

The story card (owner, 2026-12-03, `wasel_runtime/playground_stories.py`).
While chapter 2, 3 or any other story runs, **The story** card sits above the chats (open
when the story starts): the invented order (customer, area, driver, route), the company record
in plain words, then **Company record**: each step of the order (time in Beirut, status and
reason, who held the parcel, any detail), read live from the case (`company_record` in the live
state), for built-in and custom stories alike (owner, 2026-12-04); then what each person knows
with who WASEL writes to first, and a folded "What a good result looks like". The words are in `playground_stories.DETAILS`, written to the owner's story
realism rules. **More situations** offers three, one per group (owner, 2026-12-04): a wrong
number, a customer who cancels, and a claimed approval. **Write your own story** appears
above the chapters and in the tour. It gives the grader two example ideas and a prompt for
their own AI. **Check and start** validates the pasted story in code before it creates a
simulated order. The separate `own_check` control validates the block without opening a case.
The story card contains the grader's private play notes. The case agent receives the
simulated company record and chat messages, including the shop's refusal when applicable.
Sign-in, grader roles and the shop pool are in
[service.md](service.md#sign-in-and-the-playground-ga1ga4).

Who sees what (owner, 2026-12-04, `wasel_runtime/viewer_scope.py`). With the pretend company on
(the hosted app), every operations page reads through a filter chosen by the signed-in person,
shown on a line under the top bar. A grader sees the 55 recorded test plays
(`wasel_runtime/history.py`, counted in Outcomes as "Recorded test plays") and the cases they
played in their own shop since their session began; staff see only real data, never a
playground shop or the recorded plays. So Overview counts, Outcomes, Quality and case pages
differ by viewer. Starting a story, a new shop, signing out and a session that runs out close
the shop's open cases with a "Playground: …" reason; those closed cases still count in the
grader's dashboards with that reason. A local run without the pretend company shows everything.

## The pages by question

Page tours (owner, 2026-12-04). Overview, the case page, Outcomes, Agent quality and Testing
and releases each have a short tour like the Playground's: the page dims, one part at a time is
lit, and a card says what it is for. A tour opens by itself the first time a browser visits
the page and replays from **Take the tour** beside the page title. A step whose part is not on
the page (an empty panel, a part only staff see) is skipped. The steps are in
`wasel_runtime/tours.py`; `static/tour.js` draws them; `case_pages.nav` adds them to those
pages. The Playground keeps its own tour. Tours only explain; they change nothing.

The owner agreed on 2026-11-25 (EV1, EV19 in the workspace's evaluation framework) that the
numbers live in separate spaces, never mixed. On 2026-12-03 the owner approved the operations
monitoring plan (workspace [`latest/operations_monitoring_plan_2026-12-03.md`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/latest/operations_monitoring_plan_2026-12-03.md), steps 1–6): pages
named by the question they answer, one shared layout, and one metric registry. The sidebar groups
them in the order a person uses them: **Now** (Overview, Playground), **Is it working?**
(Outcomes, Agent quality, Service health), **Is a change safe?** (Testing and releases),
**Improve** (Weekly review) and **Administration** (System). Old addresses still work:
`/operations/production` → `/operations/outcomes` (query kept), `/operations/ratings` →
`/operations/quality#ratings`, `/operations/insights` → `/operations/outcomes`,
`/operations/statistics` → `/operations/testing`. Read-only (apart from "Mark as reviewed"),
local-only, no model call; `wasel_runtime.spaces` works the numbers out when a page is read and
`space_pages`, `tiles` and `charts` draw them as server-drawn SVG in the soft UI style, each
value also in words; red stays for "needs you".

**Metric registry** (`wasel_runtime.metrics`). Each shown number is defined once: its question,
how it is counted, its target, the fewest cases before it is judged, what to do when it is off,
and the Grafana alerts that watch it. The "?" beside a number opens that definition, and each
Grafana alert rule carries the same words as its description. A share resting on fewer than 5
cases says "too few to judge"; under 30 cases it shows its 95% Wilson range ("likely between 55%
and 93%"). Numbers show at most 2 decimals. Targets are starting guesses until real traffic.

**Shared layout.** Every page opens with its title, its one question and an answer pill, then a
headline row of at most four numbers: each with its target, a bullet bar against it, the change
against the period before (or the release before) with an arrow, and a seven-point sparkline;
each number links to the cases or the chart behind it. Then trend charts (a dashed target line,
a faint previous-period line where useful, a dotted upright line at each release), sorted
breakdown bars (no gauges or donuts), and the cases behind the numbers. Pages fed by the
simulator say "Simulated data"; Testing and releases says its stories are invented.

- **Outcomes** (`/operations/outcomes?days=7|30&version=…&show=…`; was Production agent): only
  cases whose last agent wake ran a numbered release (`releases.case_version`); development
  versions are counted as left out. The period is whole Beirut days (7 or 30), like the
  Overview. Headline (cleanup, owner 2026-12-03, one word for one count): **handled without
  staff** (closed with no person needed, out of all closed: the Overview's count, here over the
  period and released versions; target at least 70%), **fix held** (of the cases solved without
  the manager — closed with no report and no staff step — those closed on a company step with no
  new case on the order since; a case closed less than 7 days ago counts as held so far, and the
  card reads "Too early to tell" until 5 solved cases have finished their 7 days or came back),
  **manager agreed** (reports approved as written) and **cost per solved case** (recorded model
  cost over fix-held cases and approved plans). Targets: fix held at least 80%, manager agreed at
  least 70%, cost at most USD 0.05 (owner, 2026-11-25). Then the **case flow** (opened → solved
  without the manager / reported / not reported → manager agreed, changed or not decided →
  closed, handed to staff, still open), cases opened and closed per day, solved without the
  manager paired with held, time to close per day (its median and slowest 10% under the chart)
  and by kind of case, hand-offs by reason, the same version's test tries (separate chart), and
  **the cases behind the numbers**: 10 rows and "Show all", a case where staff stepped in reads
  "Handed to staff", filtered by `show` (`all`, `handled`, `solved`, `not-held`, `reported`,
  `changed`, `closed`, `staff`, `open`, `safety`), each case linking to its timeline. Folded: the
  case timeline, where cases get stuck and why people stepped in. The release watch's "consider
  going back" shows as a banner.
- **Agent quality** (`/operations/quality?days=7|30`; absorbs Ratings): safety breaks on real
  cases (target 0), plans the manager changed, cases staff marked wrong and the **judge sample**,
  each against the period before or the live release; rule breaks and changed plans per day with
  release markers ("people not answering" and "what do you mean?" are not measured yet); what
  staff marked wrong by problem; the needs-review list (broken message rules on open real cases
  of any version with "Mark as reviewed", stuck cases, messages to rate); the judge sample (below);
  **judge trust** (the last measured agreement with hand grades, 13 of 15 plays, below the 90%
  target, and the correction); **leading signs per case** by agent version against the period
  before (wakes, questions asked, the same question sent again, tool calls the gates refused,
  drafts the second reader rejected, failed wakes tried again; from each case's trace and
  messages, `wasel_runtime.quality_signals`); **case mix** against the tuning stories (kinds and
  the language people wrote in; a kind no tuning story plays is marked); and the Ratings tables.
- **Judge sample** (`wasel_runtime.case_sample`; owner decision 2, 2026-12-03). Closed
  released-version cases are graded by the release judge (`examples/judge-panel.toml`: three
  passes of Claude Sonnet 5.5, majority): every hand-off to staff, every case that came back (a
  new case on the same order) and every case with a safety note, plus a fixed random 20% of the
  rest (chosen from the case id). A real case has no answer key, so the judge answers only the
  questions that need none: made-up facts (6), a step before the manager's yes (7), a report with
  no next step (5, when a report went out) and the style questions; a case passes with no fault.
  **Hard cap: USD 1 per Beirut week.** Before each case the panel's upper-bound cost is set
  against the week's spend; when it would pass the cap, grading stops and the page says "Grading
  stopped: this week's USD 1 cap is reached". A cost the provider does not report is charged at
  the upper bound. Results are kept in `judge-sample.sqlite3` beside the application database (no
  schema change). The page shows the pass share by week against the live release's judge score
  less the 10-point allowance (a shaded band), the week's spend, the cases waiting and each graded
  case with its faults. Run it with

  ```
  uv run python -m wasel_runtime.case_sample grade --settings deploy/playground.toml [--live]
  ```

  (without `--live`: the list and the upper bound, no call). It is not on a timer yet. It grades
  whatever closed cases the service holds. Talabetak allows keeping customer cases and sending
  them to outside AI models (owner, 2026-12-03), so real cases may be graded once the service
  receives them; until a real message channel is connected the application still labels its data
  "synthetic". Checked once for real on 2026-12-03: one simulated case, three calls, USD 0.03,
  clean pass.
- **Service health** (`/operations/health`): an up/down light (service, order workers, timers,
  coordination); headline reply time (slowest 5%, last 24 hours, target 30 s), the worst of the
  five targets (share of its 24-hour allowance used), model spend today (against yesterday) and
  model calls failed; reply time per day for 7 days against the target with release markers; the
  five targets; reply time each hour today against the 7-day normal band; model spend per hour
  against the USD 2 hourly alert and per day; a strip per model provider; workers and work
  waiting; and, folded, top problems, where time goes and version against version.
- **Testing and releases** (`/operations/testing`): from saved test runs, grouped by the version
  they tested (up to six), and the release gate's recorded results. Headline: stories passing for
  the version in testing against production (more than half of the tries; consistent stories in
  words), safety failures, and the live release's gate scores (code 21 of 30, judge 56% at
  `release-2026-12-04-2`) against the release before, each linking to its GitHub Release. The
  release rule is ticked or crossed; like the release gate, no verdict until every approved gate
  story has been played ("Not fully tested: n of N gate stories played"). Then code and judge
  score per release, with the bar the next release must reach (no more than 10 points below the
  last, EV26) as a dashed line; the agent versions released from this app; **the release judge**
  (3-pass Claude Sonnet 5.5, majority decides; its correction +13 points, measured at
  `release-2026-12-03-3` on the 15 hand-graded plays: people passed 73%, the judge's majority
  60%; per-play agreement with people is not measured in the app and stays in each release's
  `release.json`; step grades are not built); expected ending against actual; failure reasons per
  version; each story in each version; then the Test results section. The release gate's
  figures are copied into `metrics.RELEASES` when a release is made, so the page works offline.
- **Overview** (`/operations`): besides its four numbers and the Needs you list, a small bar of
  open cases by age (under 4 h, 4–24 h, 1–3 days, over 3 days; old cases are amber, not red).
- **Weekly review** (`/operations/insights/weekly?week=…`; was Weekly report): for the week
  (`wasel_runtime.weekly_review`, worked out when read): the headline (fix held, manager agreed,
  cost per solved case, judge sample) against the week before; the top three failure reasons with
  example cases (judge sample faults, staff marks, hand-off reasons, broken rules); hand-offs that
  look wrong (failed by the judge sample or marked by staff); new kinds of case and kinds no
  tuning story plays; cost, with the judge sample's share of its cap; every alert rule checked
  against the service's numbers now (`monitoring.local_alerts`; sent alerts are in Grafana's
  history); and proposed tuning stories from the week's failures, for a person to write and get
  approved. Then the saved weekly weakness report below.

## Insights and the weekly weakness report

The Insights views (`wasel_runtime.insights`, worked out when read from the span store and the
application database; no model call) now sit folded on Outcomes and Service health; the
weekly report still uses all of them: top problems (failure codes by cases touched, with who acts and example traces),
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

Service health shows the **service targets** for the last 24 hours (`wasel_runtime.targets`, the
one definition of each target, worked out from the span store and the application database):
replies to a person within 30 s (5% may miss), model calls that work after any fallback (2%; one
request counts once, however many routes and retries it took), messages sent and confirmed (1%),
reports within 15 minutes of the last answer attached to that case before them (5%), and company
system reads that work (2%, EV18: a read that got no usable answer after its retries counts as
missed; "no information" and "access denied" are answers). Each reads met, at risk (the last hour is using the allowance more than 14.4 times too
fast), missed, or too few to judge (under 5 events). These are starting guesses until there is
real traffic. "At risk" also covers the last 6 hours using it more than 6 times too fast (the
second burn tier, plan step 5).

With `GRAFANA_OTLP_ENDPOINT` (the stack's OTLP gateway, ending in `/otlp`), `GRAFANA_INSTANCE_ID`
and `GRAFANA_OTLP_TOKEN` set (in the environment or the ignored `.env` that `serve` reads), the
service sends numbers to Grafana Cloud every minute by OpenTelemetry (`wasel_runtime.monitoring`):
steps by name, part and result; step times; failures by catalog code; model cost (counted once,
on each try); calls per model provider and result; fallbacks;
the heartbeat, workers, queues, "needs you", broken rules waiting for review, stuck cases, and each
target's allowance used over 1, 6 and 24 hours; and, for the plan step 5 alerts, the longest
wait for a person, the most overdue check, quality drift, judge trust, the largest share of a case
kind not in tuning and the days in a row over the cost target. Only counts and timings are sent, never message text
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
broken message rule waits for review, or a target burns its allowance fast. A case waiting for a person over 2 hours and an agent check over 30
minutes late (plan step 5) also email at once. A daily summary at 08:00 Beirut: a target missed
over 24 hours or burning its allowance 6 times too fast over 6 hours, stuck cases, messages that
may not have arrived, and (plan step 5) quality drift (the judge sample or fix held more than 10
points below the live release), judge trust under 90%, a case kind not in tuning at 10% of the
week, and cost per solved case over target 3 days in a row. Each rule's description starts with
what to check first (`metrics.alert_description`).
Every alert waits for `service.monitoring_alerts = true` (default false, set once the service is
really hosted, so a sleeping laptop does not read as "the service stopped"). The dashboard shows
service health only (EV18); the broken-rule and stuck-case alerts are named "Agent quality:" and
"consider going back" is named "Outcomes:", after the pages that show them, and each rule carries
the metric registry's question and first step as its description. Spending is alerted
only, never stopped. Checked against a real Grafana Cloud stack on 2026-11-22 (numbers stored
under these names, rules healthy, two alerts set off on purpose and both emails received).
The alerts switch on the operations page overrides `service.monitoring_alerts` once used; rules
read the latest value sent, so switching off stops alerts at the next send (within a minute).
The rules added on 2026-12-03 were loaded into the Grafana stack the same day (17 rules). The
hosted Azure app sends numbers once its VM `.env` holds the three `GRAFANA_*` sending keys, which
`deploy/azure/compose.yml` passes through, and it turns alerts on (`deploy/playground.toml`). Every
case on the hosted grader playground is practice, so `service.monitoring_case_alerts = false`
there leaves the case alerts (needs you waiting, checks overdue, stuck cases, broken rules,
quality drift, cost, case mix, going back) without numbers; Grafana treats no data as OK. Service
alerts stay on. An alert drill on the local
simulator (workspace [`latest/alert_drill_2026-12-03.md`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/latest/alert_drill_2026-12-03.md)) caused each rule it could and checked
it with `monitoring.local_alerts`; judge trust fires every morning until it is re-measured at
90% or more.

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

**Version on coordination cases** (EV17, 2026-11-25): every wake of the service's coordination
agent records the service's fingerprint in the case trace (`wake_started`, `version`).
`releases.case_version(trace, releases.released_as(database))` says which version a case belongs
to: the version of its last wake (the one that reported or closed it, or the latest one on an open
case), whether it is `mixed` (its wakes ran on different versions, e.g. a redeploy mid-case), and
whether it is `production` (a numbered release). Cases from an unreleased development version, or
from before this change, are not production. No page reads it yet.

**Switches** on the operations page ("Version and release"), each recorded with the typed name,
time and an optional reason, the latest deciding (`wasel_runtime.controls`): the coordination
agent for everyone or per merchant (off: the agent takes no step and sends nothing; company
events are still read and cases still opened, shown in "needs you" as switched off, and their
waiting work runs once it is on again), and Grafana alerts. Geography keeps its own switch.

**Agent versions** (AV2, AV3, owner 2026-11-25; `wasel_runtime.agent_versions`): a release made
with `python -m wasel_runtime.agent release --note "..."` records the agent version (0.1, 0.2, …,
beta below 1.0) and its note, and tags the commit `agent-v0.N`; it refuses uncommitted changes
under `src/` and a number not after the latest. A clean checkout of a tag is that version in
production; any other checkout is the next version in development. The label is shown in
"Version and release", stamped on test runs (`agent_version`) and is not part of the
fingerprint. `agent production [--version 0.N]` runs the service with the test chat from a
worktree of the tag under `data/production/` (port 8790), `agent status` prints the label,
releases and the gate's verdict, and `agent results` writes `docs/agent-results.md` from the
saved runs of the version in production (AV7). Releases made with the page's buttons below are
recorded without a number or tag.

**Comparison with production** (AV6): every saved run is set against all saved tries of the
latest release, story by story (newly passing, newly failing, same, not in production; a story
passes when more than half of its tries pass), in `report.md`, under Test results and on each
run's page.

**Release gate** (`wasel_runtime.releases`, schema 32 `releases`, never edited): the running
version is released with "Release this version" when the gate passes, or "Release anyway" with a
written reason. The gate needs every owner-approved story run on this version (AV6; the quick
set before 2026-11-25) (`uv run python -m wasel_runtime.evaluation run --live --stories all
--tries 1 --settings <the service's settings>`, paid, about USD 0.50). It passes when no try
broke a "needs you" message rule and every story that passes for the latest release also passes
here; a newly failing story is re-played to 3
tries (the page shows the command) and counts as failed if 2 of 3 fail. With no release yet,
failing stories are listed but not counted. With `service.release_gate = true` (for the hosted
service; default false) an unreleased version starts with the coordination agent off; otherwise
the page only shows a notice.

**Rollback watch:** for 24 hours after a release, a service target over its allowance since the
release, a broken message rule waiting for review, or a stopped worker shows "consider going
back" with the version replaced (commit and `WASEL_IMAGE` when the host sets it), and the Grafana
alert `consider-going-back` emails. Going back is a redeploy of that version; nothing rolls back
on its own. No sign-in exists, so names and reasons are a record, not a lock.

## The case page

`/operations/cases/<id>` (owner, 2026-12-02) shows the order number and kind, a state chip
(with the agent, needs a person, held by staff, closed) and a five-step stage bar with words.
A case that needs a person says why in a callout under it ("Why it needs a person": the handoff
reason, or else its flags). A **Now** card gives the saved stage, who the case waits on and since
when, who acts next on an agreed step, the next check, the flags and when it opened; a folded
**Behind the scenes** line under it gives the model cost and the Langfuse trace links. The main
column has the staff actions, the timeline, the checks and the ratings (cleanup, owner
2026-12-03: the conversation comes before the forms). Each staff action is one button that opens
its own small form, one at a time; the name typed once is kept on that browser and filled into
every "Your name" box. A message longer than about 320 characters or 7 lines shows its first
lines and **Show all**. **Rate the agent** is one closed section that says how many agent messages
the case has and whether any rating was given. The timeline is oldest first,
grouped by Beirut day; messages in and out are bubbles, company steps, agent decisions, manager
decisions, flags and staff actions each have their own mark, and **All · Messages · Company steps
· Agent and staff** filters it (the choice stays through live refreshes). Under Agent and staff
it also shows what the case agent tried and was stopped from doing, from the saved trace
(2026-12-03): each refused tool call with its rule (`Action blocked · Manager update`), each
draft the second reader rejected with the draft and the problems found, a draft held because the
reader could not be reached, failed wakes, checks postponed while the company record could not
be read, and the record coming back (`Recovered · company record readable again`). Each row has
a stable id (`#ev-…`) that the playground links to, and the Checks section is `#checks`. The page's styles sit
under its `<main>`, so the shared sidebar keeps its colours. A grader's copy has no staff actions
part and no rating forms.

## Staff actions on the case page

Step 1 of the staff actions (owner, 2026-11-22, `wasel_runtime.case_actions`). Each action is a
small form on `/operations/cases/<id>` with a "Your name" field, recorded once in
`operations_actions` (a fresh action id per form; the name is a record, not a sign-in), shown on
the case timeline and in "What is happening", and it counts as a person stepping in for the
share handled without staff. Every action is refused on a closed case and runs under the case's lock, so it never runs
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
  Its key starts with `staff:`, so the message rules, the broken-rule review, the "To rate" list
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
pass/fail marks (says what it must, clear and polite, right language, nothing invented), a
fault code from the grader's own list (shown with its meaning) on each failed mark and an
optional note. A pass takes no fault: the list shows only once "fail" is picked, picking
"pass" clears it, and the server refuses a pass with a fault or a fail without one (nothing
is saved; 2026-12-04). The case
can be ticked for what went wrong (asked again, asked bluntly, wrong person, report timing, wrong
facts, decision not carried out, something else with a note). Agent quality and the weekly report
count the ticks. Agent quality's needs-review list shows **To rate**: up to 5 agent messages a day from cases
closed in the last day that nobody rated, reports to the Branch Manager first, then messages that
broke a rule check, then a steady random pick. With the Langfuse keys set and
`tracing_langfuse = true`, each message rating is also sent as four `wasel.<mark>` scores on the message's trace.

`/operations/ratings` shows, per mark, how often people and the grader agree and how often people
agree with each other, with Cohen's kappa and the disagreements; under 5 pairs is too few to
judge. On real cases `says_what_it_must` is compared only between people (no story lists what a
message must say). Commands (`uv run python -m wasel_runtime.ratings ... --settings <file>`):
`grade --live` grades rated real messages the current rubric has not graded (PAID, about USD
0.01 a message); `import-calibration --ratings <csv> --grades <json>` loads a calibration set,
kept apart as source `calibration`.

### Operations admin panel

The operations pages share Cream Ivory surfaces, Pine Velvet navigation and Coral Rocket
highlights. The sidebar groups Operations, Evaluation and Administration. On phones, **Menu**
opens the same groups. **Open cases** sits under **Overview** and jumps to the case list.
`/operations` (decluttered 2026-12-03) opens with four numbers: **Needs you** (open cases that
need a person plus items in the System queues; the only red), **Overdue checks** (cases needing
no person whose next check time has passed; amber), **Open cases**, and the share of cases
closed in the last seven Beirut days **handled without staff**, with seven small daily bars.
Under them, **Needs you** lists each such case with its reason and how long it has waited, and
each System queue holding items, linked to its section. Then the open case list (cost is on the
case page; a passed next check reads "Overdue") and **Activity**, the most recent case events
and releases (test runs are on the Testing page), beside the cases on wide screens and below
them on phones. View cases as **Rows** or **Cards** (`?view=rows`
or `?view=cards`). The browser remembers the choice. The default is rows on wide screens and
cards on phones. "Needs you" cases come first, use red and a text label, and stay still.

`/operations/system` groups staff queues, switches and release controls, company connection and
workers, and spending and audit (EV19: test results moved to Testing, quality on real cases and
ratings to Production agent, now Agent quality; the targets to Service health). These sections
sit under **System** in the sidebar. Opening a section link highlights that section in the sidebar.
System queues holding items are listed under Needs you on the home page, linked to their section. System forms return
to that page with the recorded result.

**Change requests** in Staff queues shows the order number, status when asked, merchant,
request time and the merchant's exact words. Open requests count toward **Needs you**.
Staff type their name and choose **Done** to close a request. WASEL keeps the name and closure
time with the request. The change conversation will populate this queue once it is wired in.

A case is "handled without a person" when it closed with no flag, no handoff to staff, no staff
resend or "mark as sent", no operations action naming it and no broken message rule
(`wasel_runtime.operations_pulse`, read-only, looks back 7 Beirut days).

One small script, `/operations/lively.js` (no libraries, nothing from outside), makes the pages
live. Every page works without it. While the tab is visible it asks `GET /operations/pulse`
(local-only, read-only JSON: counts, whether a reply turn or case wake is running now, the
latest events, the service targets' states and a signature) every 10 seconds. When the signature
changes it fetches the same page again and swaps in the server's new counts, needs-you list,
case list or event list. On the case page, the badge, stage bar, Now card and timeline update from
the same response. Counters tick to their new value, moved cases slide to their new place, and new
cases, events and timeline entries slide in. The top bar's route line moves during active work
or while a case has a scheduled check and needs no staff action. Waiting times show seconds for
the first minute. A service target turning met is highlighted. A part someone is using is not
swapped; an "Updated — show" button appears instead. The script never builds HTML from data.
Nothing marked "needs you" is ever given motion. The computer's "reduce motion" setting and the
**Calm** switch in the top bar (remembered on that browser) stop all motion; changes are then
shown by a still highlight. One ask takes about 0.12 s with 100 open and 200 closed cases.

Moments, on real events only: a closing case glows with "✓ Closed" for about a second and then
leaves the list (never a case marked "needs you"). A
release, a saved test run or a service target turning met gives its section a short highlight.
"Version and release" also refreshes live. A part with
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
[supported forms and guards](intake-grounding.md). No private source workbook is required.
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
