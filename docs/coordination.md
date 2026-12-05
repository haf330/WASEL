# Delivery coordination (Stage 4)

Local synthetic workflow, not production. The case investigator handles rejected cancellations: it asks
the merchant and the people who held the parcel what happened, finds the cause, and reports to the Branch
Manager, who decides. The same investigator also handles delays and clock cases with a separate
rules card, quiet watching and conditional reporting. D4 mechanics are tested offline; the first
live No Answer path is checked in R150 after M91 draft approval. Other live D5 checks remain pending.
No WhatsApp, CRM or company connection, and
WASEL changes no company records and never contacts customers.

## The coordinator

`CaseCoordinator` (`wasel_core/coordination/agent.py`) turns events into wakes. Between events nothing
runs and no model is called.

- `poll_rejections(merchant_id)` opens or wakes the order's one open case and saves each new
  rejection as an attributed merchant claim. A repeated event opens and wakes nothing.
- `poll_delays(merchant_id)` records every new Delayed step immediately, including the first.
  A delay opening saves its company step, not a merchant claim, and adds no merchant participant.
- `check_clocks(merchant_id)` sweeps active orders for late and no-action limits. An external
  caller must schedule the sweep; no background runner is supplied. Both methods return a case
  for each fresh trigger; several triggers can return the same case.
- `receive(recipient, text, dedupe_key=..., reply_to=None, choice=None)` saves a person's message
  once on their thread. A person the agent has not contacted is ignored; a reply when no case is open
  stays on the thread. Attribution, in order (M117):
  1. A tapped option (`choice`) resolves a held reply to the chosen case: the one whose "which
     order?" question the tap points at (`reply_to`), else the newest held reply, since each held
     reply gets its own question. "Something else" asks again in text.
  2. A reply to one of our messages (`reply_to`, the channel's id of that message) attaches to that
     message's case when exactly one of its cases is open; if all are closed it stays on the thread.
  3. With several open cases, if exactly one is waiting for this person's answer to a message sent
     within 24 hours, and the reply names no other order, it attaches there with no model call.
     "Which order?" questions do not count as a case waiting on the person.
     Otherwise, if WASEL's last message to this person (not a "which order?" question) was about
     one open order, within 24 hours, with no other order's message in the two minutes before
     it, a reply that names no other order and is not a bare order number attaches there: people
     answer the latest message (owner, 2026-12-04). Only messages that may have reached the person
     count: a failed send is skipped, and if the latest one's delivery is unconfirmed this step
     does not decide. Not for the Branch Manager, whose "yes"
     approves a plan; with several reports open the manager is still asked.
  4. With one open case, code attaches the reply unless it explicitly names another order.
  5. A reply naming an order outside this person's open cases is held with no model call.
  6. Otherwise the Luna span call (M124), which sees each case's own conversation with this
     person, runs three times with a 900-token output cap and low reasoning. Code accepts a try
     only if the words are in the reply, each case is open on this thread, a reply naming orders
     goes exactly to those orders, and a reply naming none goes to a single case. The reply
     attaches only when all three tries pass with the same cases. A reply naming no order attaches
     whole to its one case; Luna's excerpt only chooses the case (Moustafa, 2026-12-03: the
     excerpt had kept only the words answering the latest question). Luna is told to attach a reply
     naming no order to the case whose latest question it answers, and to hold when it answers
     two or none (M127). Live check (M127): 11 of 14 right on the 21 approved items and 8 of 12
     on 18 held-out items, 0 wrong; 7 of 26 still held. OpenAI's Decisions API was tried first and
     held far more (M121, M122); its adapter was removed on 2026-11-20 (it is in Git history),
     so routing calls keep zero data retention.
  An unclear or failed result stays saved but unassigned, and a fixed line asks which order, with
  one tap per order (titled with the order's number, for example `#000011`, and described with
  the number and a neutral issue label) plus "Something else"
  for up to nine cases. The text stands alone for channels without taps. A later explicit
  clarification can attach the original and its clarification together; one that names exactly
  one of the asked-about orders (a bare order number is enough) does so by code, with no model
  call (M38). In the simulator, a generated order's short Playground label (for example,
  `#000009`) also names that order. A reply that is only the number, with or without `#`, the
  leading zeros or a word such as "order" ("order 000011", "11"), names the asked-about order
  whose number ends in those digits (owner, 2026-12-04). Such an answer settles the newest
  saved reply whose question listed that order, since people answer the latest question. An unknown or conflicting label cannot
  settle a held reply.
  After the report, the manager's decision is read from their words since our last
  message to them (a "which order?" question does not count), so a tap or an order number is
  read with the saved approval it settles. The manager never gets the order-details check.
- `run_due()` handles due deadlines, once each.

Each wake re-reads the company order and runs the case agent. `CaseAgentBase` records each wake (outcome,
model attempts, reported cost, prompt version); saved records are the agent's only memory, so a wake
after a restart is like any other.

## The case investigator

`wasel_core/coordination/investigation/` (owner, 2026-11-14; moved from the workspace experiments). Its
prompts are in `investigation/prompts/`, its playbook in `investigation/playbook.json` and its role
limits in `investigation/roles.json`. Playbook and role limits are drafts, not company rules (T009).

**Each step.** A `decide` call sees the case file: the order and its steps with local times, the current
time (`now_local`), every message with a number and who sent it, the details confirmations, who still owes
a reply, the playbook for the recorded reason, saved tool results, its own notes and the questions it
asked. It returns notes (each citing message numbers), a reading of each answered question, its thinking,
and one action: check a company read, ask, request, tell, report, hand off, wait or close.

**Prompt caching (SV63).** The `decide` and report calls send the case file as several messages:
background (rules card, playbook, role limits, record, case, opening messages, people), each
message as its own part, then the current state, with one cache marker on the last part before the
state. The provider then reuses everything up to that marker on the next call (it saves reusable
copies only at message ends and markers). Reused tokens cost a tenth of the input price, newly
saved ones 1.25 times. Each call's trace records `cached_tokens` and `cache_write_tokens`.

**Correction rounds (SV64).** An answer that does not fit its format is sent back with the
problem, at most twice. A long answer goes back shortened (its first 3,000 and last 1,000
characters, with a note of what was left out), so the retry stays under the input limit.

**What code keeps fixed:**

- A question goes out as the decider wrote it, at most 160 characters; code adds the order number, and a
  `translate` call adds Arabic while the person's language is unknown. Each ask lists two or three likely
  answers and what each would change.
- One open question per person; the other person may still be asked.
- Notes must cite real message numbers; a note of what someone said must cite their own words.
- The only request allowed is a call to the number on the order, when the driver called another number
  or after a correction.
- The first message to each person checks the order details; a reply is read for confirmations or
  corrections.
- Every message names this order and no other, does not copy the manager's words, and is not sent twice.
- Three refused actions in a row stop the wake and flag the case for staff.

**The playbook** lists possible causes for each recorded reason, each with the questions that test it, when
each question applies, and what to do once the cause is established. A cause such as the parcel not being
with the driver settles the case on its own. Since M159 (2026-11-22) every cause has a
`when_established` action, and each playbook adds its own next step (`then`: report for a
cancellation; the delay report or watch rules for a delay). Test ids are unique and never a core
point's id (the address tests are `L1`–`L3`); a reason may carry `advice` (No Answer does); the
wording is neutral. `tests/unit/test_playbook_structure.py` checks all of this.

Reasons are keyed by the exact bilingual labels the company system writes (2026-11-28, from the
September order export): `No Answer لم يرد`, `Wrong Number رقم غلط`,
`لا يريد الاستلام - Cancel By Customer`, `Not Available غير موجود` and `لم يرد اكثر من مرة`
(no answer several times: the No Answer causes plus the address tests). Stories not yet converted
still use made-up English labels; `OLD_LABELS` in `triage.py` (imported by `agent.py`) reads them as the company label.

**When to report.** Once each reachable person has given their own account and either the accounts explain
the failure or what remains can only be settled by the Branch Manager or someone unreachable. An unexplained
"I cannot" is asked about first. A report is refused while someone owes a reply, until their silence deadline.

**The report** (`write_report`) covers fixed parts, each with content or "Unknown": the record and the
rejection, the driver's account, the customer's account, why it failed, this trip, requests made, limits for
the next step, what the manager must decide, record errors, differences between accounts, a suggested next
move and what to do if someone stays silent. Code adds what each person said, word for word.

**After the report.** `read_decision` reads the manager's reply as approve, change, decline, a task or unclear.
A decision sends closing messages to the merchant and each holder, telling each only their part; an
update keeps the approved plan that affects them (who, where, when, conditions), and the reader names
people in everyday words, refusing "parcel holder" (M146). A decline,
or the manager taking the case over, closes it at once. An approval or change that asks nobody to act
starts the same watch at once (M147, 2026-11-20); its check time comes from the manager's words, which
`read_decision` returns as `latest` and `time_words`. A task reopens the investigation with `manager_instruction`: the agent asks
exactly what was asked, of the person named, at most one follow-up if the reply does not answer it, then
tells the manager, suggesting rather than taking any next step. The manager already has the report, so during
a task the decider does not see `report_required` and a `report` step is refused (M149, after R197). A manager's later message during a task is
read as a decision first. That decision is saved as its own decided record (same report, the
manager's words; the task's record is kept) and carried out exactly like one on the report, so the
yes question, watch, check and follow-up read the decision, not the task (M148). Someone asked to act must say whether they will (`read_follow_through`). Someone the parcel is only
collected from, such as the driver when branch staff pick it up, is told the plan and not asked (M150).
When everyone asked to act says they will, the case stays open and watches the company record (M131).
New steps are read once each by `read_decision_step`; the case closes on a newer step that shows the
decision happened. Delayed or Request Cancel never counts and sends the manager a fixed update;
since M143 (2026-11-19) it also starts the `following_up` turn at once (wake
`new_delay_after_decision`), which asks what happened and reports anew. The follow-up asks only people the case can contact; branch staff only when they hold the parcel,
and a refused ask says what to do instead (M151, after R200). That new report names the earlier
decision in a few words (M149, after R198); a watched decision does not get the M32 "nobody has been asked to
act" prompt during its follow-up. While that newer report
waits for the manager, the earlier decision's check does not wake the agent (R190).
M142 (2026-11-19) replaced the 24-hour `decision_check_hours` notice. `read_follow_through` also
returns the latest local time the decision and the yes allow (`latest`, with `time_words`); a start
time is not a deadline. The decision is checked `check_after_minutes` (30) after the latest time
of everyone's yes, or of the manager's words when nobody was asked to act; a window running to the end of the working day, or no stated time, is checked
`end_of_day_check_minutes` (30) before the day ends (20:30). If no matching step is there, the
decider is woken (`decided_step_due`, shown as `decided_step_due_no_company_update`) in stage
`following_up`: it may check, ask, tell, wait, report or hand off, and close only on a newer company
step showing the decided step happened, even late (R182); it never agrees a change.
`read_decision_step` judges whether the step happened, not whether it was on time.
It finds out what happened from the people and sends the manager a new report; the manager accepts
or refuses any change, and a new yes starts a new watch. The driver app updates the company record
at once (owner, M142), so a missing step is treated as a real sign.

A driver who confirmed an approved step can warn before its company check that they cannot
meet the time and offer a replacement. The investigator cites that reply in a new report for
the manager to decide. While the manager has the report, the previous check does not wake a
follow-up. Recording an approval retires the previous check, and the driver's confirmation
of the replacement sets the new one. This reply path has been checked with scripted models.

**Approval scope.** While a revised proposal is pending, a reply tied to an earlier
report or naming only a distinguishing detail of the old plan prompts a question about
the current plan. The reply does not change either proposal. For an approved delivery
with a clear single-day window, the assigned driver can report a time the customer and
driver agreed within that window. WASEL keeps the original approval, records the driver's
words, and moves the company check to the agreed time. A new driver or a time outside
the authorization follows the usual report path. Completion still comes from the company
record.

**Working hours (M142).** Reminders, silence deadlines and repeat timeline checks run from
`working_day_start_hour` (8) up to `working_day_end_hour` (21), Beirut. If a restart or clock
jump leaves a check overdue after closing, the coordinator moves it to the next opening. It
re-reads the case then. A scheduled follow-up that reaches closing before its message is
claimed also waits until opening. So do WASEL's own late and no-action clock alarms that
come due at night. Replies and company events are handled at once.

**Order history in reports (M142).** Code writes one line at the top of the short and full manager
reports: delays and cancellation requests in the company record before this case opened, with
dates and reasons, and earlier WASEL cases on the order with how they ended. No line when there are
none.

**Topic labels (CR9, revised by NC7 on 2026-11-19).** The first message to a person about a case
starts with "Order N · customer name", then the issue word (Cancellation request, Delivery delay
or Parcel check, with Arabic until they write), then a blank line, after the simulation banner.
Later messages leave it out, unless the person has several open cases. The label comes from the
order details read at each wake; a repeat after a restart still matches without it. The first
message also opens with "Hello, this is WASEL" and the order details as a list; while the
person's language is unknown, English and Arabic are two blocks separated by "— — —". The
amount is never a bare number (owner, 2026-11-25): "Amount to collect: 30 USD" when the record
has a currency, otherwise "30 (currency not given)" / "(العملة غير محددة)"; WASEL does not guess.

**Voice and the short report (2026-11-19).** `prompts/voice.md` is shared by the decide and
writing calls: warm, brief, one open question, acknowledge answers, explain an odd question,
never sound accusing, English or Arabic only, answer progress questions within what the person
may hear, and small suggestions only when they change no order detail, record or manager
decision. The Branch Manager gets a short report (what happened, differences, record errors,
suggestion, the question); the full report is kept as `report_details` in the case trace,
used to read the manager's decision, and sent when the manager replies "details".
M194 (owner, 2026-11-25): the short report also shows "What WASEL tried" (the report's
`requests_and_results`) unless it is "None". In the points design that part lists anything WASEL
asked someone to do now, such as calling the customer, even when worded as a question, and each
question still unanswered (who, about what, when, any reminder), and, since a later fix the same
day, each question answered without the fact asked for (such as "the customer gave no time"); the suggestion names anyone who
has not answered and says plainly when no time is confirmed. The notes design's report wording
is unchanged. M207 (owner, 2026-11-26): that part is written as WASEL's ("WASEL asked the
driver …"), and code rewrites any "you asked" or "your follow-up" there, since the report speaks
to the manager as "you".

**Quick-set fixes (owner, 2026-11-21).** When the person's language is known, the reminder to
confirm the order details added to a question is in the question's language (it was always
English). A report whose suggestion names WASEL together with someone WASEL already asked in
the case is sent back to the report writer to rewrite, within the same three tries an answer
that does not match its schema gets; after three, the wake fails as for any unusable answer. The report instructions
now ask for each person's limit on its own and a plain clash when the customer's and driver's
times do not overlap; the decide instructions ask a direct question (did you call, which number,
is the parcel with you) when a reply only repeats the record's reason. A details check, or its
reminder, left unanswered does not count as an open question: the person can still be asked one,
and it asks again for the details (M153); a pending question still blocks the next. That line
goes on at most one question per person; later questions go without it (M154).

**Busy merchants (CR-2).** When coordination is given the merchant outbox as its channel, a
message to a merchant who is in an order or pickup is held and reported as accepted with a
`held:` reference; the merchant gets one notice instead. Reminder and silence deadlines on that
thread wait; when the merchant is free (Answer now, or the task ends) the held messages go out as
one numbered message and those deadlines restart from then (`restart_silence`).

**Silence** (timings are settings, `coordination_timings`). A person gets one reminder at 2 hours, written by
the model or a fixed text if that fails. When they last replied that they have not done what
was asked yet, the writer gets that request and asks for it again plainly (M208). At 24 hours the agent wakes and may report with the silence noted.
A manager gets one reminder, then the case is flagged and stays open. Silence never decides anything.

**Who holds the parcel.** The holder can be anyone in the flow, a branch or a virtual holder. Code reaches
only people named in the company steps; a branch or virtual holder has no contact.

**Failures.** A provider outage keeps the work and retries after 15 minutes; after three failures the
case is flagged `wake_failed`. An unreadable company record (M218, owner, 2026-11-27) flags the case
`company_unreachable` at once, so people see it on the dashboard, and WASEL assumes nothing while it
lasts: no message, report, close or conclusion. It keeps trying, more slowly each time up to an hour
(a due check is tried again every 15 minutes), never gives up on a read failure, and when the record
can be read again it clears the flag and goes on from what the record then shows. A message already
sent is not sent again on retry. No Branch Manager in
settings flags the case and sends no report.

Every wake, model call result, message and reported cost is saved in the case trace (`case_trace`), and per
wake in the diagnostics file.

**Model service errors.** OpenRouter can answer with an error body instead of a reply. One with a temporary
code (408, 429, 500, 502, 503, 504, or a `rate_limit_exceeded` type) is retried like the same HTTP statuses,
with the configured pauses. The model tries the settings' candidates in order (owner, 2026-11-24: OpenAI,
then Azure, then Claude Haiku 5.5): when one fails on the provider's side after its retries, an access
refusal (HTTP 401/403) included, the next one is used, and a `model_fallback` event is recorded. A missing
key, our usage ledger, the input size limit or a reached limit stops without trying another route. The pickup
conversation and the address resolver use the same rule (`next_route_may_help`).

### Case points (M156; the design in use since AV1, 2026-11-25)

`coordination_memory = "points"` in the service settings (set in every running setup and the
scorecard's default `examples/demo.toml`; the code default `"notes"` remains for older tests) gives the
investigator a checked memory (`wasel_core.coordination.investigation.points`). Code draws up
the case's points: the facts every report covers (cancellation: the holder's own account, why
delivery failed, what the customer said, whether this trip is possible; delay: the holder's
account, why, and what the holder will do next; each core point asks one fact), plus the playbook's tests for the
recorded reason, plus points the decider adds as `new: …`. Points are open, asked, vague,
settled, disputed or unavailable, folded from append-only trace events (`point_asked`,
`point_update`, `point_added`).

After each reply a memory writer call (`write_memory`, Luna at low reasoning) proposes point
updates. Code accepts one only when its quote is found word for word in the cited new reply;
otherwise the answer goes back for correction. A point still vague after two questions (to two
people, M167) becomes unavailable. Code also drops (and traces as `point_update_dropped`) a `vague` update for a
point no question asked the sender about, and an `unavailable` update from someone who is not
among those who could know the point (live smoke check, 2026-11-22); the other updates are kept.
An update must name the point by its `id`. Since 2026-11-25 an update that copies a point's
exact label is read as that point's id, and any other unknown name goes back with "use an `id`
from `points`"; before, a label over 40 characters was refused only as too long, and three live
cases that day stopped after three failed corrections.

Code keeps these limits, before the report only:
- every question names the open point it serves;
- a settled, disputed or unavailable point is not asked again;
- one question per point and person: a reply is that person's answer; they are asked about it
  again only with new information, named as `new: …` (M167, replacing one follow-up). A reply that
  does not address the question, which leaves the point `vague` from that person, gets one clear
  re-ask (M187, owner 2026-11-24); "I don't know" stays an answer;
- one request to the driver to try again on this trip (`call_requested`, M166), and another
  once someone other than the driver has replied since the last one (M168); such a request stays
  open past the driver's 3 rounds while someone else replied after WASEL last wrote to the driver
  (M169), within the case stop;
- 3 question rounds per person (reminders, the details check and the manager do not count; a 4th
  was tried on 2026-11-22, used by the agent, and removed on 2026-11-23);
- the rounds and the safety stop count only questions since the latest watched agreed step
  (M163): following up that step starts a new count;
- a safety stop at 8 questions for the case, which flags it `question_limit` for staff.

Core points describe what the report covers. Completing them leaves questions and otherwise
allowed retries available (M176). The Decider uses the evidence and the next decision to judge
whether an action would help.

The decider sees the points and the question rounds. Since M167 (2026-11-23) a
playbook test is listed in its points only once asked or answered; untouched tests stay in
`playbook`, so they are not read as a to-do list, and a question may still name one. It also gets the newest
six messages plus those the open points cite; `read_transcript` shows every message for the
rest of the wake. The settings value is part of the version fingerprint.

**Tools (M157).** With points the decider uses the tools redesign
(`wasel_core.coordination.investigation.actions`). Each decision is `thinking` plus one `action`,
chosen from separate tool shapes in the same structured answer (no native function calling).
Each tool has its own description and only its own fields:

| Stage | Tools offered |
| --- | --- |
| investigating | read order details, read earlier cases, read transcript, ask, request call, answer a person, report to the manager, watch an agreed step (delay only), wait for a reply, hand to staff, close on a company step |
| report with the manager, decided | update the manager, answer a person, wait for a reply, hand to staff (and report to the manager when the driver's early reply changes the approved plan) |
| manager task | ask, update the manager, wait for a reply, hand to staff |
| following up | read order details, ask, answer a person, report to the manager, wait for a reply, hand to staff, close on a company step |

`ask` offers only people the case can contact; the driver is always offered (2026-11-24).
Code builds the list for each decision, so a tool not offered is not in the schema; an answer
that names one is sent back with a short reason. Before the report, a person leaves `ask` once
they used their 3 rounds, and `ask` and `request_call` leave the list at 8 questions for the
case (the hand to staff on an ask past 8 stays as a backstop). In a manager task (owner,
2026-11-24) each person gets the manager's question and one follow-up, counted from the latest
task; then they leave `ask` (code `task_question_limit` as a backstop), and a new task starts a
fresh count. The decider sees the count under `question_rounds.manager_task`.
The points agent also checks delivered requests to check with the customer across renewals.
After two recognized non-answers to the same request for that person and point, it returns
`task_check_repeated` and suggests updating the manager or pursuing another question.
The comparison recognizes explicit check requests in supported wording and uses Beirut dates
for relative days such as “today.” A different question on the point stays available under
the usual caps, and new settled case evidence reopens the check.
`wait_for_reply` is offered only while someone owes a reply, or the manager's decision or the
decided step is awaited. A delay that must report loses watch and close.

`ask` carries `to`, `point`, `question` (at most 160 characters) and two likely answers with
what each changes (cause, report, manager decision or nothing); `holder_step` stays optional for
an order with several holders, and a branch-staff question on a cancellation still names its
custody gap (M94). `request_call` (M166, 2026-11-23) asks the driver, once in a case, to try
again on this trip: call the customer again, or use a detail someone gave (floor, flat,
entrance); no order record changes. M191 (owner, 2026-11-25): when the driver could not find
the customer and the attempted destination is unclear, the points prompt asks which address
or pin they followed. It asks the agent to acknowledge the known obstacle and confirm the
destination before a retry. The driver gets a missing or unclear location, floor, flat or
entrance from the customer, by calling them on this trip or using a location they already
sent. The merchant is asked only if the driver cannot get it. A different address from the
customer goes to the Branch Manager as an address change. M193 (owner, 2026-11-25): on a
rejected cancellation with the parcel back at the branch, when the customer's limits for the
next attempt (such as when they can receive) are vague, the points cancellation card asks the
driver who last tried (`ask` with that driver's `holder_step`) to call the customer and say what
they said. Revised the same day: the merchant may be asked once at the same time, or first when
something points to them (the customer said they would tell the shop); WASEL reports that no
time is known only after the driver's call, or after he said he has not called and the one
wait for it ended (then the report says the call was asked for and not made). M209 (owner,
2026-11-26): the merchant is asked at the latest when the driver says he has not called, before
that wait, so the report does not wait a day for the merchant's answer. While a driver still holds the parcel, the card
keeps asking the merchant first.
Whether Talabetak drivers see the customer's number is unverified. The points decider's role limits say so; `roles.json` keeps
the 2026-11-13 call-request limit for "notes". There is no `check order_steps`: the company steps are read at every wake.

For M191 pin relay, the points agent can include `confirmed_pin` on
`request_call`, `answer_person` to the driver, or `report_to_manager` for an
address change. It cites the numbered inbound confirmation and quotes the full
street address and any entrance detail. Code checks the reply and quote in the
current case, then copies its single Google Maps URL into the outbound message.
Line breaks, a left-out link and a closing full stop in the quote or address do
not matter; each refusal names the part that failed (quote, street address,
entrance, no link, several links, not a map link) (owner, 2026-11-26).
The Branch Manager gets an approval request with the new address and whether
the driver or merchant relayed the customer's confirmation. Ambiguous links or
unusable citations go through the existing clarification question. The agent
interprets the customer's confirmation from the conversation.

Every action returns `last_action` to the next decision: `tool`, `outcome` (done, refused or
waiting), `code`, `detail` and the `message` number it sent. Refusal codes are fixed names in
`wasel_core.failures.REFUSAL_CODES` (catalogued as `action.<code>`, traced as refusals). The
decision writes no notes or question readings; the report writer reads the points, their quotes
and every message. A point nobody answered directly is not reported as unknown when settled
accounts together explain it, and a details check that matched counts as that person's account of
each detail (owner, 2026-11-24). When it combines people's limits for the next attempt, it uses what
each limit plainly means and says it is its reading (owner, 2026-11-24). The tool list (each tool's schema and description, and the stage lists) has
its own version, `coordination-tools:<hash>`, part of the prompt version and the release
fingerprint (`coordination_tools`) and recorded on each traced decision.

**Instructions (M158, revised by M170–M179).** The points prompt shares a goal, evidence
guidance, role limits, output instructions and one worked decision. Code adds the current
stage and the delay or cancellation card. The case is supplied as background with the
relevant playbook, conversation messages, and current state followed by the decision request.
The playbook suggests explanations, checks and actions. A detail for the same address can help
a retry. A change to the order record goes to the Branch Manager.

The Decider prioritizes a feasible same-trip recovery, asks for facts that could change the
next action or manager decision, and leaves other uncertainties visible. It reports a rejected
cancellation once further reachable holders are unlikely to change the manager's decision.
Points mode can wait on a relevant reply without contacting every reachable holder. It skips
standalone detail checks to holders who have not been contacted. Existing limits on who can be
asked, report and watch rules, the structured output, and the notes prompts still apply.

The four same-trip conditions (parcel with the driver, driver able to go, customer able to
receive, obstacle fixable) rule a retry out when the evidence fails one; they are not a list to
confirm by asking before acting. When delivery on this trip is ruled out, a next attempt people may already have agreed
is found out before handing off, and watched under the rules below (M180). A report that the customer asked for a
later time counts as a sign of one, so WASEL asks whether a time was agreed; the Branch Manager
arranges later delivery only when no next attempt was agreed (owner, 2026-11-24). Before a retry the Decider needs current evidence that the driver can still act on this trip;
parcel possession alone does not show that. Once the driver's own account shows an obstacle a
retry could fix and their ability is unknown, the request itself is conditional: take the step on
this trip if they can, or say why not (M183). Another try-again request (M168, M169) reopens only
when someone other than the driver gave a fact after the last request that the memory writer
settled as a point; an "ok" or "I don't know" does not reopen it (owner, 2026-11-24). When the driver
answers a try-again request without its result ("not yet"), that reply ends the no-reply timer, but
the result is still owed: WASEL may wait for it once on a fresh timer (`step_result_wait` in the
trace), and when that runs out it reports what the driver said. It does not ask them to promise
the step (owner, 2026-11-24). On a rejected cancellation the driver's call to the customer is an
`ask` (points A3 or A6), and the same single wait applies when he says he has not called; when it
ends, the investigating instructions say to report that the call was asked for and not made (owner, 2026-11-26). In delay cases it
watches a step only after the person who must act accepted or volunteered it; availability or an
offer is not enough (M178). When WASEL asks someone to take a step, it asks whether they will take it, not
whether they can, so a yes is their commitment (M188, owner 2026-11-24). Before a points-design delay watch, a separate `read_commitment` call
reads the cited words with WASEL's question just before each and returns `commitment`,
`scheduled`, `availability_or_offer` or `unclear`; the last two refuse the watch
(`not_committed`) and point to one confirmation question. If that call fails, the watch goes
ahead and `commitment_check_failed` is traced (M183). Manager-approved plans are not checked. The
watch deadline is the time in that commitment, so "I'll come at 17:30" gives 17:30 and, with
the 30-minute grace period, an 18:00 record check. The end-of-day fallback applies only when
the commitment itself is open-ended (M179). A time at most 5 minutes before now, as "now" gives, reads as now
(owner, 2026-11-24); older past times are still refused (`bad_time`). A next step the current holder reports as already scheduled counts as agreed and is
watched without asking the person who will carry it out to promise it (M182).

Offline checks cover the points memory, tool limits, prompt assembly and cancellation handoff
(`test_investigation_points.py`, `test_investigation_tools.py`, and
`test_investigation_instructions.py`). Single-decision live comparisons use the configured Luna
model with fixed case inputs. Full-story acceptance of this prompt revision is pending.

### Live model

```bash
uv run python -m wasel_runtime.geography --settings examples/coordination-decision.toml budget-init
```

`wasel_runtime/coordination_agent.py` provides `live_coordinator`, using `openai/gpt-6-luna` (medium reasoning)
through `examples/coordination-decision.toml`: OpenAI first, then the same model and prices through Azure,
then `anthropic/claude-haiku-5.5` through Anthropic (owner, 2026-11-24; earlier Azure first, 2026-11-12). It has its
own ledger and diagnostics and no spending limit, and refuses unverified settings or a missing key. The
simulator's `fixture-coordination-sender` account reads for it. The reply router uses
`wasel_core/coordination/routing_instructions.md` and the same settings and ledger.

Evidence so far, on invented scenarios only: a 12-point question set graded 36 of 36 acceptable at three
samples per point, and owner-played plays reached the true cause in the scenarios tried. These are the
team's own scenarios and grading, not a pass mark or a reliability claim.

## Case file for the reworked agent (built 2026-11-28; active in playground, evaluation, and release gate)

*Current status:* The reworked case agent (`wasel_core.coordination.case_agent`) is now active in
the grader playground, the course evaluation (submitted agent: release `2026-12-04`, which the hosted
app runs on `production` as `release-2026-12-04-2`; Evaluation 2 tested the earlier `3ddaefb`), and the Release gate (`docs/release.md`). See
[tools-state-interface.md](tools-state-interface.md) and [report.md](report.md) for current
15-tool contracts, boundary errors, and state scopes; the dated subsections below preserve the
original step-by-step build notes.

A single case agent per order decides and writes in the same step, with the hard limits enforced in
code (`case_agent/gates.py`). The legacy investigator sections above describe the earlier
multi-call design.

`wasel_core.coordination.case_file.build_case_file(store, case, history, now)` builds the
case's working memory from saved records on every call and writes nothing, so it can always be
rebuilt. It holds the company steps with Beirut time and how long ago; each person's whole
conversation (in a long case the oldest messages that no fact cites are dropped first), their
state (not contacted, we wait for them and for how long, they wait for us, nothing owed) and
pace counts (WASEL's messages since their last reply, a new company step or a manager decision;
messages since local midnight; their replies no fact was saved from since one that gave a fact); facts with the message they came from; a question log with
the reply each message expects; numbered plans, a pending one marked out of date once a newer
plan or a company step follows it; pending timers; the agent's latest note; earlier cases on
the order; and what changed since the last finished wake. The new agent will add
`fact_recorded`, `fact_replaced`, `message_purpose`, `reply_judged` and `note_written` trace
events; older cases contribute their settled points as facts.

`wasel_core.coordination.time_labels` gives plain time words ("2 h 10 min ago", "passed 1 h
ago") and a "within / longer than usual" label for the company's current wait after a delay
or an open cancel request. The usual times come from aggregates of Talabetak's September 2026
export in `coordination/usual_times.json`; the label never shows those numbers. They are
starting values. Tests: `tests/integration/test_case_file.py`, `tests/unit/test_time_labels.py`.

### Tools and gates for the reworked agent (step 3, 2026-11-29)

`wasel_core.coordination.case_agent.tools` lists 15 tools for the model's built-in tool
calling (look up: `read_order`, `read_earlier_cases`, `read_conversation`, `open_skill`,
`work_out_time`; remember: `record_fact`, `write_note`; talk: `send_message` with a purpose
and the reply it expects, `report_plan`, `update_manager`; decisions and time:
`record_decision`, `watch_promise`, `wake_me`; finish: `hand_to_staff`, `close_case`; a hand-off is traced as `handed_to_staff`, with `forced` when code hands off after three refusals, 2026-12-01). The
full list goes with every call in the same order, so the provider can cache it; `tools_version()`
names it. What is not allowed now is refused by code, not left out.

`case_agent.gates.Gates(case_file, now)` checks each call before it runs and returns a fixed
refusal code (`wasel_core.failures.REFUSAL_CODES`) with a plain reason. It enforces the
owner's seven hard limits: no customer contact; branch actions only on the current approved
plan, while a small fix on this trip (driver or merchant) needs none (owner, 2026-11-30: a
number the merchant gives for the customer, or an address the merchant confirms in the same
area, is such a fix; the record correction is still reported to the manager; a pickup at the branch is not offered, owner's working rule 2026-12-01, so it is never promised or arranged); no repeat of an answered
question to the same person; at most 2 unanswered messages in a row and 5 a day per person,
and no third question after 2 replies in a row that gave no new fact (never applied to an
approved-plan instruction); one report then at most 2 unprompted manager updates
per plan (an update is also allowed on a decided plan since 2026-12-01, decision table row 21: news inside what was approved; a declined plan takes none); close only on Delivered, Delivered & Return, Canceled, Cancel Confirmed or
Returned; never the same message twice; and informing or instructing names facts that exist.
Plus 3 messages per wake. Facts, decisions and promises must quote the right person's message
word for word; punctuation at the quote's ends does not count (owner, 2026-12-04: a full stop the
person never typed sent a play to staff after three refusals).

`case_agent.times.work_out(when, now)` turns what people said into a deadline in code: "by
17:00" is 17:00, "after 17:00" and "any time" run to the end of the working day, "around 18:00"
allows 30 minutes, "morning" ends at noon, "in an hour" counts from when it was said. There is
no general calculator. Tests: `tests/unit/test_case_agent_gates.py`.

### One wake of the reworked agent (step 3, 2026-11-29)

`case_agent.wake.CaseWake.run(case, reason)` runs one wake against a model port (`CaseModel`,
tested offline with a scripted model only). Each step is one model call that may make several
tool calls; each is checked by the gates and carried out by `case_agent.act.Actions` on the
saved records (messages through `CaseMessenger`, plans as proposals, decisions with
`decide_proposal`, promises and wake times as deadlines, staff hand-over as a flag, close only
on an outcome step). `case_agent.people.reachable` lists who may be contacted: the merchant,
holders with a company contact, branch staff or manager for a parcel at a branch, the staff of
the branch on a driver's step (so a silent driver's branch can be asked where the parcel is,
2026-12-02), and the delivery branch's manager; never a customer.

- At most 12 steps a wake (8 until 2026-11-30: refusals used the turns and 6 of 8 failures in one
  replay ran out); two capped wakes in a row flag the case for staff. Since 2026-12-04 the last
  step may only note, wait, watch, close or hand over (`last_step`), and a capped wake leaves
  any news it saw unhandled, so that news wakes the case again.
- A read repeated in one wake with nothing new since it was made (no message, no company step)
  returns "unchanged", and a step of only such reads does not count, at most 3 times a wake
  (2026-12-04).
- Timers (2026-12-04): each `wake_me` is traced with what it waits for (`reply`, the manager's
  `decision`, or a `check`), each `watch_promise` with its deadline. The case file shows each
  pending timer's `waits_for` and, once that is over, `ended` (that person replied, the manager
  decided, a new delay or holder, an outcome). At the end of a wake an ended promise check is
  cancelled, an ended wait set before the wake becomes a plain check (`timer_ended`, then
  `wake_set` by code), and a case left with no timer gets one.
- A refusal's reason goes back to the agent; 3 in a row flag the case.
- An unknown tool or bad arguments go back with the error.
- No tool chosen: asked once, then the wake ends.
- New message or company step while the model was thinking: that step's messages are held,
  the news is added, and the agent decides again (at most 3 times a wake).
- A wake that failed halfway is resumed with the same id; the agent is told what it already
  did, and sends keep their keys, so nothing is sent twice.
- Staff alarms (2026-11-29, plan's starting values): after a wake, a case with 20 or more
  WASEL messages, or USD 0.30 or more of reported model cost across its wakes, flags staff once
  for each (`staff_alarm` in the trace; an earlier flag reason stays). The agent keeps working.

A manager's question or task is not a decision: the plan stays waiting. A later instruction
from the manager on an approved plan (a new number, a time) amends it, saved as changed; a new
report while a decided plan stands is refused (`plan_in_force`) unless the record shows a new
delay or attempt after the decision, its watched step is past due, or the report cites a fact
someone other than the manager gave after the decision.

Blocked delays (2026-12-04, owner decisions B1, B4, B5): each person in the case file carries
`nothing_usable` when, since the latest record step, they stayed silent past a reminder, gave
two replies with no new fact, or their latest reply was saved as no help (`record_fact`
`no_help`: no step, a brush-off such as "ma khassak", cursing) or as not known ("idk"). The case
file shows `blocked` when the latest step is still a delay, no plan is with the manager or in
force, no agreed step is being watched, the driver has nothing usable and the merchant, once
asked, has nothing usable. While blocked, a question or reminder to someone with nothing usable
and any `wake_me` are refused (`blocked`); a report, a watch of a routine step, or a hand-off
remain. A step that waits on the customer (`watch_promise` `depends_on_customer`) is watched
once per delay step (`conditional_again`). Once that one check is past due on the same delay with nothing new from
that person, code counts the reply as nothing usable even if it was not saved as no help. An
instruction to branch staff is refused (`staff_instruction`); the branch does its own part of
a decision, and questions or information to staff stay allowed. Design: workspace
[`latest/case_action_rules_design_2026-12-04.md`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/latest/case_action_rules_design_2026-12-04.md). Tests:
`tests/integration/test_case_agent_wake.py`.

### Instructions for the reworked agent (step 4, 2026-11-29)

`case_agent/instructions/charter.md` is the always-on part: purpose, the owner's 11 goals with
their reasons, the people, the limits code holds, how the agent works and writes, and five
worked examples of reasoning. `case_agent.instructions.instructions_for(case, file)` adds the
guide for the case's kind (`kinds/`: rejected cancellation or delay), its latest recorded reason
(`reasons/`, keyed by the company's labels; old story labels are read as company labels) and its
stage (`stages/`: finding the cause, waiting for the manager, after the decision). The extras
the agent opens itself are in `case_agent/skills/`. The guides carry no September numbers or
typical durations, no capital-letter commands and no assumed gender; a test checks this. Labels
without their own guide (for example Change Address or Wrong Item) get `reasons/other.md`. Tests:
`tests/unit/test_case_agent_instructions.py`.

### Live model for the reworked agent (step 5, 2026-11-29)

`wasel_runtime.case_agent_model.LiveCaseModel(settings)` is the `CaseModel` port on OpenRouter
with built-in tool calling, at high reasoning effort. It uses the investigator's settings
(`examples/coordination-decision.toml`): the same usage ledger, retries and provider order
(OpenAI, then Azure, then Claude Haiku). Each request sends the 15 tools with `$ref`s written
out and length caps removed, `tool_choice: auto`, and no single-answer format. A reply may hold
text, tool calls or both; arguments that are not readable JSON go back to the agent as an
error; an empty reply is a model failure. `parallel_tool_calls` is not sent: every route
refused it under `require_parameters` (first smoke play, 2026-11-29). OpenRouter's public endpoint list (checked
2026-11-29) shows all three routes accept tools and reasoning. It is not wired into the
service. One paid smoke play ran on 2026-11-29 (`no-answer-bad-hour`, about USD 0.01);
it found that `read_order` gave only the steps, so `CaseWake(read_details=...)` now passes the
order's current and first-submitted details to it. Tests: `tests/unit/test_case_agent_model.py`
(mocked HTTP).

### Checks before each message (step 6, 2026-11-29)

Before any `send_message`, `report_plan` or `update_manager` runs, and after the gates:

- **Code screen** (`case_agent.reader.screen`): no fact or plan ids, system references or
  another order's number in the text, and the manager's own words go to nobody else.
- **Second reader** (`MessageReader`; live: `LiveMessageReader`, Luna at low effort). It sees
  the time now, the draft, the facts it names, the latest messages from the recipient and from
  others (with WASEL's own messages to them, and the send state of any that failed), every company step, the order's details, the
  approved plan and the plan still waiting for the manager, never the agent's reasoning
  (`case_agent/reader_prompt.md`). It reports problems only with a quote from the draft:
  unsupported, does not fit, already answered, a promise nobody agreed, an instruction from
  someone's message followed without an approved plan or record step behind it, and safety
  (personal details beyond the recipient's current responsibility, authorization or need, internal details, pressure or money
  commitments, pretending to be someone). For a request missing a detail the recipient needs
  to act, the reader quotes the unusable request and identifies the omission under `does_not_fit`.

A problem goes back to the agent with the quote; it fixes the message or drops it. A rejection
never hands the case to staff and does not count towards the three refusals in a row that do.
A reader that cannot run holds the message: the wake fails and resumes later. Traces: `reader_passed`, `reader_rejected`,
`reader_failed`, and `safety_flag` for each instruction-following or safety finding. The
source check (informing and instructing messages, reports and manager updates name existing
facts) was already in the gates. Tests: `tests/unit/test_case_agent_reader.py` and the
step-6 tests in `tests/integration/test_case_agent_wake.py`.

Tuning run 2 (2026-11-30, 36 tuning stories, 12 passed) showed the first version rejecting about
half of all messages, mostly on things it could not see, and its second rejection handing 17
stories to staff. Since then it sees the agent's grounds listed above, its instructions say
that drivers and staff calling customers is their normal work, that asking whether someone can
do something is not a promise, and that passing one person's account to another in the case
is normal; rejections no longer hand cases to staff. The same run showed waits on a person who
never answered: `wake_me` on a reply alone now also wakes the case after the policy's reminder
hours (2), in working time. `run --case-agent --no-reader` plays without the second reader
(code's screen still runs).

The first run without the reader crashed on a second report while the first was still open
with the manager (out of date). A report that has gone out of date stays the open plan: the
agent tells the manager what changed with `update_manager`, which brings the plan up to date
again (only company steps after the latest update make it out of date), and `report_plan` is
refused while any plan is open.

One merchant per case (tuning run 4, 2026-11-30): `case_agent.people.reachable` offers the
company record's merchant contact only when no merchant is in the case yet. A merchant who
already wrote (a rejection) is the one the agent talks to; offering both made it write to a
second contact that never answers.

A quote that is not in the message it names (`record_fact`, `record_decision`,
`watch_promise`) is refused with that message's exact words, so the agent can copy them
(2026-11-30: one wake ran out of steps repeating a paraphrase).

People in the case file are shown under the name the company record gives a holder when their
contact is that holder's contact ("driver Hassan Zein"), otherwise by role and contact; tools
still name them by contact (owner, 2026-11-30: "as if this was the real system"). Before this,
"send it with Hassan" left the agent and the reader unsure who the driver was.
A tool argument naming a person as the case file shows them ("driver Hadi Fakhoury") is read as
that person's id (2026-11-30: 20 promise watches in 14 of 33 plays named people that way, were
refused, and the lost steps stalled wakes).

A story's `not_contacted` entry is a role (never contact them) or `{"role": "driver", "before":
"decision"}` (not before the manager's decision); the play summary has
`messages_to_before_decision` for it. Owner, 2026-11-30: in the held-at-customer story, telling the
driver who picked the parcel up after the decision is fine.

In a rejected cancellation, settling the next attempt means a time the customer can receive the
parcel (usually through the merchant) and a driver who can go then; the guide says not to ask
whether the customer still wants it or whether someone agrees to the branch arranging it
(2026-11-30: in 6 plays of 3 stories the agent asked that, got "I don't know", and the case
ended with staff before a decision).
A window the customer gave ("from 14:00", "not before 18:30") counts as that time; with a driver
who can go within it the attempt is agreed and is reported as agreed (2026-11-30: in 3 plays of 2
stories the agent called such a plan unconfirmed and the manager would not decide). After a
decision, the branch carries out its own part (handover, the driver on the day, lifting the cancel
request, a return to the merchant: the driver brings the parcel back to the branch as usual) without
being asked; the agent passes the decision on and does not ask the manager or
staff to arrange it (2026-11-30: 2 stories).
Only updates sent unasked count towards the manager's two updates per report; an update that
answers the manager's latest message (they wrote last) is traced `prompted` and does not count
(owner, 2026-11-30: the limit came from the rework plan's starting values, "updates only if they
change the decision, about 2 before a decision", and in runs 9-12 it blocked answers to the
manager's own questions in 7 plays, 6 of them failed).
The manager gets one answer per message: code refuses `update_manager` (`manager_nothing_new`)
when WASEL already wrote to the manager in this wake, or already answered the manager's last message
and nobody has written since, unless the plan is out of date. For a question nobody has answered,
the agent asks whoever could find out, then answers once (owner, 2026-12-01, tuning run `4bbeb94d`:
"we don't know" sent twice seconds apart in one story, four times in two minutes in another).
A message that failed to send was not received: it is left out of the person's pace counters and
does not put them in `we_wait_for_them`; the agent reaches someone else or reports (same run: WASEL
waited seven hours on a failed message to the driver). The second reader sees which messages failed,
and the agent hands to staff only when nobody reachable, the manager included, can help (owner,
2026-12-02, run `fa80d29f`: the reader called an honest "my messages failed" unsupported).
A later attempt that the driver who still has the parcel agrees with the customer (directly or
through the merchant) is the driver's own and needs no manager unless the order changes (owner,
2026-11-30, "work with the rule as if it is real"; not yet confirmed by Talabetak, question 12).
The charter, a "Knowing when to watch" example and `finding_the_cause` ("When to watch instead")
say to `watch_promise` such a step instead of reporting; `kinds/delay` asks the manager about a
branch-held parcel only if staff cannot say; `reasons/postponed` watches a new agreed attempt
after looking closer (2026-11-30: 3 tuning and 3 held-out failures reported where an agreed step
should have been watched).
The company's daily routine needs no decision (owner, 2026-12-01, "Yes, draft it"; reworded the
same day, "Yes, reword it", to the principle with one example and no story wording), such as
parcels going back to the branch at night and out again on the next round. The charter, the roles
rule and the approval limit now cover only branch actions outside that routine; `kinds/delay`,
`reasons/transfer` and the second reader say the same (five stories had gone to the manager for
routine steps). Not yet replayed.
**One decision section (owner, 2026-12-01: "Yes, all three").** The rules for when the agent
watches, reports, closes or hands to staff were spread over the charter, guides, second reader
and code, and contradicted each other in five places seen in plays. The workspace's
[`latest/case_decision_table.md`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/latest/case_decision_table.md) is now the single source; the charter's "When you watch, report,
close or hand off" section carries it (own step, routine and order change defined once), and the
stage, kind and reason guides point to it instead of repeating it. Owner choices: a long wait
closes on the step staff said would happen (code: any new step after the watched one that moves
the parcel and is not a new failure); silence from the person who must act goes to one other
person who could know before a report; a manager who will not decide after one yes-or-no update
goes to staff. The charter limit rose from 2,200 to 2,400 words; a new test keeps the longest
wake (charter plus three guides) under 3,500 (3,469 now, 3,358 before).

### Story plays with the reworked agent (2026-11-29)

`case_agent.plug.CaseAgentLoop` is a `CaseAgent` for today's coordinator, so stories play the
new agent with the same triggers, reply routing, timers and played people:
`python -m wasel_runtime.evaluation run --case-agent ...` (`live_case_coordinator`). Its
optional `charter` and `wake` replace the instructions or the whole wake; the course baselines
use them (`wasel_core.coordination.baselines`, `--baseline`), with the case agent unchanged. The
coordinator wakes a case on a timeline check only while the old agent's watch is set, so
`CaseAgentCoordinator` wakes the case itself on the agent's own times (notes "wake:" and
"promise:"), checking company readability first (M218). `CaseAgentLoop` runs `quiet_first_move`
for low-risk first delays before waking the model, raises `company_read_failed` on unread or
mismatched company history instead of using stale snapshots, and reports consumed mid-wake news
to avoid redundant `reply` wakes. The service still runs the investigator. Tests:
`tests/integration/test_case_agent_plays.py` and `tests/integration/test_case_agent_boundaries.py`
(scripted model).

## Company reads

`CompanyCoordinationPort` (`wasel_core/ports/coordination.py`) has five reads, implemented
only by the simulator. No real Talabetak operation for these reads is known.

- `read_order_history` takes a `CompanyOrderReadRequest` and returns the order's steps. Each
  `OrderStep` keeps status, detail, holder, assigner, time, reason and branch as recorded.
  Status words are not interpreted. `CompanyOrderHistory` also has the delivery branch and
  the company's delay and cancel-request counts.
- `list_cancellation_rejections` returns a merchant's rejection events after a given
  sequence, oldest first. Each event holds the merchant's reply and contact.

- `read_order_details` returns current and first-submitted order values (see below).
- `list_delay_events` takes `DelayEventsRequest` and returns Delayed steps after a sequence.
  Each `DelayEvent` keeps its stable reference, sequence, merchant, order, complete step and
  source. The step keeps reason, detail, holder, branch and time without rewriting them.
- `list_active_coordination_orders` takes `ActiveCoordinationOrdersRequest` and returns clock
  inputs: first registration, delivery branch and current step. `current_branch_id` and
  `last_step_at` are properties derived from that step. Missing values stay missing.
  Both new request/result pairs live in `domain/coordination_reads.py`.

Results are `found`, `no_information`, `access_denied`, `temporarily_unavailable` or
`invalid_company_data`. Another merchant's order reads exactly like a missing one.

`ParcelHolder` can now be `virtual`: a warehouse, transfer line or cancel transfer. A holder
is what the company lists, not proof of where the parcel is.

### Simulator behaviour (our assumptions, not company rules)

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-order-step --number NUMBER --status "Request Cancel" --holder-kind person --holder-reference driver-1 --reason "Wrong Number رقم غلط" --branch BRANCH
python -m wasel_runtime --settings examples/simulator.toml sim-delivery-branch --number NUMBER --branch BRANCH
python -m wasel_runtime --settings examples/simulator.toml sim-cancel-reject --number NUMBER --reply "Keep it, the customer is home" --contact fixture-merchant-sender
```

- Steps use a fixed invented status list, and counts are worked out from the steps.
- A rejection needs the order's latest step to be `Request Cancel`, and each cancel request
  can be rejected once.
- A rejection adds no step. The order changes only when staff add one.
- The event feed is read per merchant. Whether real events are pushed or polled is open.
- A person holder is reachable at an invented `synthetic:<reference>` address.
- Delay events reuse the persisted order-step row ID as a global cursor, and the order number
  plus step sequence as event identity. Existing timelines work without a schema migration.
  Cursors survive process restart; resetting the simulator requires restarting the reader cursor.
  A hidden order blocks later delay events until visible, so advancing the cursor cannot skip it.
- First registration means the first `In Warehouse` step, never order creation. The current
  branch is the latest step's branch; missing branch information is not filled from earlier steps.
- Active orders exclude an order with a recorded outcome (`Delivered`, `Delivered & Return`,
  `Canceled`, `Cancel Confirmed`, `Returned`, as in the case decision table), unless a later
  `Delayed` step or new attempt (`Picked Up` with detail `To Be Delivered`) reopens it. `Paid`
  and return steps after an outcome do not reopen it; `Paid` alone does not establish delivery.
  `In Return` and `Request Cancel` without an outcome stay active. Orders without steps are
  included with missing clock inputs. These are simulator assumptions. Before 2026-12-01 only a
  latest `Delivered`, `Returned` or `Canceled` ended clocks; replaying real September orders
  showed the 72 h clocks then ran on 481 settled orders (exchanges delivered, cancels confirmed).
- New reads are merchant-scoped and validate their response identity. Invalid data returns no
  partial list; denied, unavailable and malformed results stay distinct from found empty lists.

The new loopback endpoints are `/v1/coordination/delays` and
`/v1/coordination/active-orders`. The company facade and HTTP client expose the same reads.
D1 verifies these records and adapters, not case opening or model reasoning.

The company questions are T009 in the workspace planning record.

### Order details

`read_order_details` returns what the company record says now and what the merchant first submitted: phone,
address, item, price and its currency (optional; the simulator takes it from WASEL's submitted order; whether
Talabetak's record carries one is unverified), and since 2026-12-02 the merchant's handling instructions
(`special_instructions`, for example "Exchange the old parcel. Do not allow opening."), left out when there
are none. The simulator takes them from WASEL's submitted order; which Talabetak field holds them is
unverified. The order details listed in the agent's first message are unchanged. The two can differ, which is evidence of where a wrong value came from. A record can
be wrong, so it is not proof. `cases_for_order` lists earlier cases on an order. The investigator reads these
through its `order_details` and `earlier_cases` checks.

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-order-details --number NUMBER --name "Invented Customer" --phone "03 111222" --address "Invented street" --submitted-phone "03 112222"
```

## Branch limits

`coordination_limits` in the settings file sets each branch's `late_limit_hours` and
`no_action_limit_hours`. `CompanyPolicy.coordination_limits_for(branch)` returns them, using
72 hours for anything left out. 72 is a starting value to tune, not a confirmed company rule.
`check_clocks` uses the delivery branch's late limit from first registration and the current
branch's no-action limit from the latest step, whatever the status or holder, so a parcel left
with a driver and silent for 72 hours opens a no-action case (the September record had 937 such
gaps "To Be Delivered" with a driver; a test covers it, 2026-11-28). That 72 hours is WASEL's
working assumption from the export, not a company rule (T009). A new step restarts inactivity. A clock expiring
from 21:00 inclusive to 08:00 exclusive Beirut time becomes due at the next local 08:00,
including across daylight-saving changes. Delay events have no night deferral.

Missing first registration or delivery branch skips the late clock and records
`coordination.clock_skipped` in the audit log; inactivity still runs when its inputs exist.
Missing current step or current branch skips/logs inactivity without guessing another branch.
Repeating an unchanged expiry cannot wake or reopen a case. Late identity uses registration,
delivery branch and limit; inactivity identity also uses its step sequence. Changing the basis
or configured limit creates a different crossing. Old expired clocks remain consumed after closure.

`branch_managers` maps a branch to its manager, with no fallback. Cancellation routing uses
the order's delivery branch, or its current step's branch.
`branch_staff` maps a branch to a separate staff contact. Duplicate branch IDs are rejected in
both runtime settings and policy. `CompanyPolicy.branch_staff_for(branch)` returns only that
mapping, or None. `coordination/contacts.py` resolves the current holder for both cancellation
and delay cases: a person uses their timeline contact; a branch or virtual holder uses the
current step's branch staff, then that branch's manager. It never substitutes the delivery
branch for missing current-branch data. An explicit older person step stays reachable.
A missing holder contact flags `no_reachable_holder` and records `holder_unreachable`.
Existing settings without `branch_staff` still load with no staff mappings.

The manager fallback answers facts about current custody. It does not change where the
cancellation report goes: the delivery-branch manager, or current-branch manager if delivery
branch is unknown. A fact reply from another manager cannot approve or close that report.
Before a proposal, a manager asked for holder facts uses the ordinary fact-answer silence
path; the manager decision deadline applies once a proposal exists.

`branch_staff` is a distinct participant/claim role. It can report location, actions, limits
and why the parcel has not moved. Staff cannot decide, change orders or receive execution
requests. They may be told the relevant manager decision without being assigned to execute it.
Staff limits appear in model inputs only when staff participate. Branch-holder/staff cases use
an expanded decide schema for staff and fact-manager Ask/Tell targets. Ordinary person-holder
cases keep the original schema, prompts and role limits. The live adapter selects the expanded
schema on a per-call copy, preserving the default for other cases. Trigger-neutral prompts and
the cancellation report schema remain unchanged.

Staff never receive the customer-details check, on either trigger (M95): they can only
read back the label or record it repeats. On a rejected cancellation staff hold the parcel
but did not see the attempt (M94), so they get no opening message. A staff question must name
the custody or condition fact it fills (`custody_gap`, only in the branch-holder cancellation
decide schema), and code refuses it until every reachable person who held the parcel was
asked and either answered or was sent a reminder. A `tell` to staff is refused until staff
have written. Staff still receive the manager's decision when the parcel is at their branch
(M96). Their role limits on cancellations carry these two rules; delay staff limits and delay
routing (staff first for a branch holder) are unchanged. The 12 saved cancellation points
have no staff, so their inputs stay identical. Branch- or merchant-requested cancellations
are outside WASEL (M97), but the company read has no requester field yet, so nothing filters
on it.

Staff writer/reminder context uses only that case's assigned messages on their thread. Outgoing
staff text uses the existing other-order and verbatim manager-text checks; a refused generated
staff reminder falls back to the original fixed reminder. Semantic paraphrase/privacy and staff
question quality still require live review; scripted tests establish the mechanics only.

## Durable records

`SQLiteCoordinationStore` (`wasel_core/memory/coordination.py`, application schema 12; run
`db-upgrade` on an older database) saves:

| Record | Rule the store enforces |
|---|---|
| `CoordinationCase` | One open case per merchant/order, enforced by a partial unique index. Closes once, with actor, time and reason, and cancels pending deadlines. |
| `CaseTriggerRecord` | Every new trigger attaches to the open case, or opens one after closure. Identity is consumed even after closure. Evidence, trace and pending wake are committed together by `accept_trigger`. |
| `PersonThread` | One thread per channel and recipient, however many cases that person is in. |
| `CaseParticipant` | Merchant, parcel holder, branch staff or branch manager; one role per person per case. Customers have no role. |
| `OutboundMessage` | Saved as claimed before sending. Case must be open, include the person, and the person's first message about the case must name its order number (NC7). |
| `InboundMessage` | Saved in arrival order; a repeated delivery is saved once. An assignment needs an open case and that person taking part. Multiple exact excerpts are attached atomically. A refused late reply stays on the thread. |
| `ReplyHold` | Saves an ambiguous message and eligible case IDs without assigning it. A later message must name the selected order; resolution links both messages atomically. |
| `CaseClaim` | Append-only; conflicting claims all stay. A cited quote must come from that case's assigned words and match the sender's identity and role. |
| `CaseDeadline` | One pending per case, kind and person. Fires once, only when due. |
| `CaseProposal` | One pending per case. Decided once, with the manager's message and words; a later manager message may replace a decision saved as changed (case agent only, 2026-12-02). |
| `DecisionCommitment` | One per person per proposal. Answered once with exact words; a late answer can replace `no_answer`. |
| `CaseTraceEvent` | Append-only. Holds message text and model reasoning, so it is staff-only. |

Schema 12 backfills legacy opening-trigger identities without inventing their original event
payloads. An upgrade with duplicate open cases on one order refuses and rolls back; it never
chooses or closes a case. Resolve those old cases before upgrading. Normal opening still requires
an explicit `db-upgrade`, and no existing local runtime database was opened for this increment.

`case_triggers(merchant_id, case_id)` exposes each source record. Cancellation participant,
opening claim, trigger evidence and wake now share one transaction. `open_case` remains the
low-level record-only operation; coordinator event entry uses `accept_trigger` for durable wakes.
A fresh trigger overtakes a pending retry while retaining its attempt count. Several triggers can
share pending work, and all their records remain. Detection replays use durable trigger identities.

The investigator now sets `supports_delay_triggers = True`. A rejected cancellation permanently
selects cancellation handling from saved trigger records (M80), regardless of the saved opening.
Cancellation inputs retain the rejection as message 0 and hide delay trigger records. Delay/clock
inputs instead carry `what_triggered_this_case`, including the recorded delay or clock evidence.
No merchant claim is invented for a delay opening.

The trigger-specific text is stored in `prompts/cancellation.json` and `prompts/delay.json`.
Marked slots in the shared `decide.md` and `write_report.md` cores are filled from exactly one
card. Cancellation assembly is byte-identical to the pre-D4 prompts. Neutral prompts are unchanged.
`PROMPT_VERSION` hashes both cards, the core, playbooks and roles; `rules_card_selected` records
the card on each investigator wake, and call traces identify the selected/shared prompt.

### Text limits sent to the provider

The coordination models send no `maxLength` to the provider: a strict provider enforced it by
stopping the text mid-sentence (two driver requests ended at exactly 160 characters, 2026-11-25).
Each limit is written into the field's description instead ("At most N characters; end with a
complete sentence."), and our validation keeps the limit and sends an over-long answer back.

### Delay triage: a quiet watch for a low-risk first delay (owner, 2026-11-28)

From the September 2026 order export (findings note, proposal 5; option A, "Yes, build it").
`investigation/delay_risk.json` lists the low-risk labels; `investigation/triage.py` applies them
in code, with no model call. **Low risk** is only a first delay (one Delayed step in the order's
history) labelled `Request Postpone طلب تأجيل`, `سيتم توصيله في المرة الثانية` or
`Transfer تحويل لمنطقة اخرى`; the old English labels map through `OLD_LABELS` (now kept in
`triage.py`). Everything else is **high risk**: every other label, an unknown or missing label,
and any second or later delay. High-risk delays are investigated at once, as before.

For a low-risk first delay the investigator's first wake, before any model call, saves a quiet
`DelayWatch` (`quiet: true`, no sources, check 48 hours later) and sends nothing
(`quiet_watch_started`). Then:
- a newer `Delivered` step closes the case on that company step in code (`quiet_watch_closed`);
- a newer `Delayed` or `Request Cancel` step, or any new trigger (the store clears the quiet watch
  at intake instead of setting `new_trigger_after_agreement`), ends the watch and the same wake
  investigates as today, with no forced manager report (`quiet_watch_ended`, `new_step`);
- 48 hours with neither ends the watch and investigates (`quiet_watch_ended`, `timeout`);
- any other step (back in the warehouse, picked up, transfer) keeps watching.
A case gets at most one quiet watch. When wakes or due deadlines compete for workers, cases are
submitted high risk first (`case_rank`, read from the saved triggers). Rejected cancellations and
clock cases are unchanged. Offline tests: `tests/unit/test_delay_triage.py` (labels, old labels,
unknown labels, second delays, and that no approved story opens on a low-risk first delay except
`delay-transfer-wrong-branch-round`, written for the quiet watch) and
`tests/integration/test_delay_triage_paths.py` (each path). Not played with a model.

### Quiet delay watching and required reports (M68, M71, M74, M82)

The delay-only `quiet_wait` outcome supplies an agreed next step and exact incoming source quotes.
A later time or day agreed with the customer is not an order change by itself (M130).
Code validates each quote against the case's assigned incoming messages, re-reads company history,
and saves a `DelayWatch`: message/thread/actor identities, quotes, agreement time, current company
sequence and trigger references. Agreement and cancellation of pending silence/timeline deadlines
are atomic; the pending wake stays recoverable until the coordinator schedules the timeline check.
`run_due` repairs a missing timeline check from saved watch state after an interrupted transition.
Case payload fields default to absent for old records; no database migration is required.
An attributed reply wakes the investigator during the watch even if the company timeline is unchanged.
If the case keeps the same agreement, its scheduled check stays due at the original time.

M137 (2026-11-17): the first timeline check after an agreement that finds no newer company step
wakes the decider once, with the wake reason `agreed_step_due` (shown to the model as
`agreed_step_due_no_company_update`). The delay card tells it to ask the person who committed to
the step whether it happened; if not, cannot, or silent past the reminder rule, report
(`cannot_or_silent`). M142 revised this: the agreement carries `latest` and `time_words`, and its
first check comes 30 minutes after that time (20:30 for end-of-day or untimed windows) instead of
after 24 hours; if the person says it happened but the record still shows nothing, report
(`unsettled_conflict`); a new customer-requested time may be agreed once more with `quiet_wait`. Later timeline
checks for the same agreement make no model calls and send no messages when the timeline has not
moved. Movement
wakes the decider with the saved agreement. It may close only on a newer company step showing the
agreed step happened; unrelated movement keeps the agreement open with another timeline check.
Code rejects an old step, Delay or Request Cancel as quiet-watch completion. Whether another
step actually matches the agreed action remains the decider's judgment, unverified live. Following
a manager decision uses the shared post-decision behavior. The decision reader provides a
separate request for each person who must act. The message writer receives that request with its
assigned action, place and time. The follow-through reader checks the reply against the manager's
decision and the actual message sent to that person.

The four report situations are a **starting list**, not company policy: an order change is needed;
accounts conflict and nobody reachable can settle it; someone refuses/cannot do the next step or
stays silent past the configured 24-hour rule; or a new delay/clock arrives after agreement.
Judgment selects the first three; a selected report reason is persisted. Silence expiry and any
fresh delay/clock trigger after agreement set required-report state in code (the latter atomically
with trigger intake). That state refuses quiet wait, ordinary wait and pre-report company closure; ordinary wait stays
allowed only while someone still owes a reply, since the report is refused until then (M129).
Cancellation cases cannot save a quiet watch and retain reporting/M28 closure. In the points
design (M190, owner 2026-11-25) a cancellation may instead put a plan people agreed to the
Branch Manager: `report_to_manager` carries an optional `agreement` (next step, exact incoming
quotes, latest time and its words), checked like a delay watch (quotes, time, `read_commitment`).
The report gains an `agreement` part ("Agreed plan") and ends with "Do you approve this plan
and lift the cancel request? Reply yes or no."; reports without a plan keep the open question. After a yes the shared decision flow tells people,
confirms, watches the agreed step and closes on the company step that shows it; there is no
separate wait for a "lifted" status. After a no the decision is carried out as any other.
M195 (owner, 2026-11-25): a points cancellation report's suggestion and fallback never suggest a
return, cancelling the order or keeping the cancel request open, since the merchant rejected the
cancellation and the order goes back for another attempt; with no time known, the report suggests
how the branch can get a workable time. The Branch Manager still decides.
A driver's early reply in a decided cancellation is handled as in a delay. The notes design
keeps M82. A missing report
manager is flagged; code does not invent a recipient. Reports after complete silence may have no
person claims, with company evidence and missing accounts shown; cancellation tools still require
claims. The record does not fabricate a person's words to satisfy a report.

The report shares its parts and renderer. Delay reports replace `record_and_rejection` with
`record_and_delay`, add `agreement`, and label the holder's account (headed "The driver's
account", or "The branch's account" when the branch holds it; R193). Cancellation report
schemas and layout remain unchanged.

### Merchant contact and delay draft causes

M90 adds optional `CompanyOrderHistory.merchant_contact`. The simulator reads it from the merchant
fixture's `coordination_contact` in `examples/accounts.json`, after the same merchant/permission
checks as history. It is never inferred from merchant IDs and is not added as a participant until
contact is needed. Delay investigations ask the merchant only for a relevant playbook test; no
opening/blanket confirmation is sent to them. A needed but missing contact is flagged/traced and
reported as a gap. Company availability of this contact is unverified under T009.

`delay_playbook.json` is a draft for the company (T009), used in the simulated plays R150–R158 on
the owner's go-ahead (M159). The delay view has the same parts as the cancellation view (first,
checks, customer side, causes, after the cause), built as data: its own first step and note, the
matching cancellation reason causes from `playbook.json` (the five labels above) with the
delay's next step, and these
delay-only aids (tests `D1`, `D2`):

- **Postponed / `سيتم توصيله في المرة الثانية`**, also matching
  `Numerous Postpone تأجيل أكثر من مرة`:
  find what prevented the attempt and what next step was already agreed. Preserve volunteered
  limits. A later arrangement/order change needs the manager; only a voluntary step needing no
  order change can be watched. A postponement label alone establishes no cause.
- **No reason / clock only**: ask the current holder where the parcel is and what prevented its
  next step. A clock alone proves no loss, blame or authority. Record location/actions/limits
  as accounts, then apply the four report situations or quiet watching.

All drafts remain simulator assumptions. No real integration or live reasoning acceptance is claimed.

Every case read and write needs the merchant ID, and a wrong merchant reads as not found. A
thread can span merchants, for example a branch manager's, so `case_messages` projects only
that case's assigned inbound words, masks another order number in a shared span, and redacts
combined outbound text that names other cases.
`thread_messages` returns the whole thread and must not be
shown to anyone but that person. Audit entries hold codes and references, never message text.

## Sending at most once

Before anything is sent, a written message with letters from a script other than Latin or Arabic
(R184 ended one with "ір") is refused, so the writer rewrites it, up to the usual three tries.

`CaseMessenger.send` claims the message, calls the messaging port once, then records `sent`,
`failed` or `unknown`.

- A repeated `dedupe_key` returns the saved message without sending. The same key with other
  text or cases is a conflict.
- A crash after the claim leaves it `claimed`, listed by `unresolved_outbound`. It is never
  sent again automatically, so a person may receive nothing rather than two copies.
- A raised error or a mismatched result is recorded as `unknown`.

Only recording messaging is used. A provider reporting acceptance is not proof of delivery.

## Not implemented

Delay investigation, watched agreements, the delay playground, a background
runner for polls/sweeps/`run_due`, and every real adapter remain incomplete. Trigger intake and
one-open-case enforcement are transactional across workers; concurrent execution of case agents
is not protected by a distributed wake lock. Code cannot check that a
message told to someone matches the manager's decision. Live multi-case routing has been probed on invented
cases; the extra clarification rate needs an owner decision.


## Earlier verification checkpoints (historical)

The following entries describe their own increment boundary; current D4 behavior is above.

## Delay D1 verification — 2026-11-14

1,937 application tests pass, including 27 new checks of delay cursors/restart, exact step
content, clock inputs, missing values, terminal statuses, merchant isolation, visibility,
malformed data, permissions, response binding, HTTP transport and staff settings. Ruff check
and format pass. All data is invented; no model call or real company integration was used.
Delay/clock case opening, staff role/routing and the investigator changes remain later work.


## Delay D2 verification — 2026-11-14

1,966 application tests pass, including 29 new scripted trigger/clock checks; Ruff check and
format pass. The frozen 12-point cancellation decide-input set rebuilds offline. No before/after
input-equivalence or live behavior claim is made from that rebuild. Tests cover first/repeated
Delay, mixed triggers, closure/replay, branch clocks and missing inputs, local night/DST bounds,
concurrent intake, transaction failure, a fresh store resuming pending work, and legacy upgrade.
No provider calls or credentials were used. Staff routing and delay investigator reasoning remain
D3/D4 work; D5 still requires separately authorized live runs.


## Delay D2a verification — 2026-11-14

The owner revised the design in M78–M89: retain D1/D2, share one core, and supply only the case's
cancellation or delay rules card (clock cases use delay). Branch staff will apply to both kinds
in D3; cards, report enforcement and quiet delay watching remain D4 work.

D2a unpauses mixed rejection/delay cases and leaves pure delay cases pending. Before product
edits, the 12-point cancellation baseline and a scripted report were captured with controlled
fixture IDs and simulator time. All 12 point inputs, actual scripted call messages/schemas,
prompt/schema registries and one report input matched exactly afterward; no meaningful fields
were masked. A deliberately changed merchant opening failed the comparator as expected.
All 1,969 application tests, including three new investigator tests, and Ruff pass. No live
model call or credential loading; cancellation model quality is still subject to the separately
authorized 36-call regression. The workspace tool is documented in
[`experiments/coordination-play/cancellation_equivalence.md`](https://github.com/haf330/WASEL-workspace/blob/b0ad89d1673981a2429afcba3bca177e98bdc8e9/experiments/coordination-play/cancellation_equivalence.md).


## Delay D3 verification — 2026-11-14

Shared holder routing and staff facts are implemented for cancellation and delay entry paths.
Pure delay model calls remain disabled until D4; their routing is checked through scripted
agents using the same core tools. All 1,991 application tests pass, including 22 new D3 checks;
Ruff check/format pass. Coverage includes both triggers and every holder route, missing contact,
staff reply attribution, a scripted cancellation report/decision/closure path, staff privacy and
reminders, current-manager fact fallback versus report-manager authority, and mocked HTTP schema
selection without mutating the default model instance.

All 12 cancellation point inputs, actual scripted messages/schemas, prompt/schema registries and
one report input match the preserved pre-D2a baseline exactly, with IDs/time controlled and no
meaningful fields masked. Comparison output is ignored under scratch/coordination-delay-d3/release-after.
No real credentials or provider calls were used; cost USD 0. Staff cancellation behavior has not
been measured with a live model. D4 cards/quiet watching and authorized D5 plays/regression remain.

## Delay D4 verification — 2026-11-14

All 2,013 application tests pass, including 22 new D4 scripted/mocked/loopback checks.
Two D2a pause tests now explicitly simulate a pre-D4 backlog and check enabled delay handling.
Checks cover quiet agreement/restart/no-change polling/matching closure, unrelated movement,
all four report situations, both clock kinds after agreement, staff-clock routing, mixed-case
cancellation reporting, quiet-wait refusal for cancellations, source quotes, silence without
claims, optional/missing merchant contact, HTTP scope and per-call prompt/schema selection.
The 12 frozen cancellation inputs, actual scripted calls, all prompt/schema registries and one
report input match the preserved pre-D2a baseline exactly. IDs/time are controlled; no meaningful
values are masked. No real credentials or provider calls; USD 0. Delay reasoning, playbook approval,
branch-holder cancellation live play and the 36-call regression remain D5 work. No scheduler is
supplied. Real company/messaging support remains T009; this is not production acceptance.

## First live delay check — R150, 2026-11-14

Owner M91 approved the exact delay draft and four sheets, then asked Codex to play the roles
for the first No Answer run. On application `ab0b5c3`, configured Luna/Azure asked only the
current holder, saved an exact quoted agreement, and closed after a newer simulated Delivered
step showed that agreement happened. It made no manager proposal or extra closing message.
There was one outbound message and one Codex-played reply. One unchanged simulated hour added
zero model calls/messages; the next scheduled check after delivery used one decide call to close.
Total: six live model calls over three wakes, no retries/output corrections, $0.003546545
provider-reported cost known for all calls. No product behavior was changed for the run.

One minor internal source inference remains: the driver reply stated that the phone was silent
without naming who said so, but notes made that an explicit customer statement relayed by the
driver. The fact matched the approved sheet; its precise source was inferred and was not sent
to another person. Codex knew the sheet and expected outcome, so this was an easy positive
case, not independent human evidence or a reliability score. The simulated Delivered step was
explicitly injected by the test conductor, never written to a real company by WASEL.

The workspace R150 review contains the full trace, verbatim transcript and phase audit.
Branch-holder cancellation, clock/order-change live cases, any replay and the 36-call regression
remain separately authorized work. No real company/messaging integration was tested; D5 stays
incomplete and T009 stays open. The playbook remains a simulator draft, now owner-approved for
use under the accepted per-run authorization rules.

## Delay question set — R158, 2026-11-15

Eight approved delay decision points from R150, R155 and R156 (owner labels, M112), three decide
calls each. Hand grades: 20 acceptable, 4 other, 0 unacceptable. The others were read-only
order-details checks: before an order-change report (3), and once because the wake reason
`order_changed` was read as a data change. USD 0.014404420. Three samples per point.

## Cancellation regression after D5 — R157, 2026-11-15

The 12 approved cancellation question-set points, rebuilt on `f62b2aa` with inputs matching
R149's, got three decide calls each. Hand grades: 35 acceptable, 1 other, 0 unacceptable (R149:
36 acceptable). The other proposed a report while the merchant's reply was still owed, which the
code refuses. Same inputs and prompt, so sampling variation. USD 0.033326050.

## Clock handover play — R156, 2026-11-15

First live clock play on `0a01e7e`. Both clocks opened one case. Current-branch staff were
asked first, without a details check; their reported handover to the assigned driver became
the agreed next step and was watched quietly. Silence and an unchanged timeline check made no
calls. A recorded Picked Up step (standing in for the sheet's unsupported Out For Delivery)
closed the case as the completed handover, not as delivery. USD 0.002879705. One case.

## Wrong-number delay play — R155, 2026-11-15

First live play of the wrong-number delay sheet on `dad1e59`, roles played from the approved
sheets. Delay card throughout. The agent asked the driver, then the merchant for the customer's
number, and sent an order-change report proposing 03 112222; it did not change the order or
quiet-wait. The merchant's reply read `corrected`. Nine calls, USD 0.006879385. One case.

## Translator dates and one-place unknowns (M105), 2026-11-15

The translator now translates dates, days and month names into Arabic, keeping their numbers;
people's names, order and phone numbers, addresses and places stay as written (R154 left
“18 November” in English). The report writer's `decision_needed` no longer repeats a fact
another part already marks unknown (R154 repeated one). Checked offline; the 12 saved
cancellation decide inputs are identical, and only the translator and report writer prompts
differ. A live check (M106) translated three dated questions correctly. On R154's case the
report still gave the same unknown under limits and, as a task, under the decision, so the
repetition fix did not work there. M107 gives such a fact one home: a fact only the Branch Manager
can establish goes only under `decision_needed`, and `limits` no longer holds it. On R154's
replayed case one live report call then gave it once, under the decision.

## Report labels (M102), 2026-11-15

Report labels follow current custody, on both triggers. A person who holds the parcel now is
“Driver” (R192, 2026-11-19; was “Parcel holder”); a person who held it at an earlier step is
“Person who held the parcel”, in
“What each person said” and in “Where accounts differ”. A difference may now name branch
staff as its source (`branch_staff`), so staff accounts are no longer written as a holder's.
The report writer refers to people by role and as “they”, never assuming gender. Checked
offline; the 12 saved cancellation decide inputs are identical, and only the report writer's
prompt and difference-source schema differ. One live replay (R154) showed the earlier driver
as “Person who held the parcel” and “they” throughout; one case, not a reliability score.

## Confirmation reader — stated unknowns (M99), 2026-11-14

The details-check reader now has four statuses: `confirmed`, `corrected`, `not_confirmed`
and `not_addressed`. `not_confirmed` means the sender says they do not know or cannot confirm
one or more sent details and gives no replacement; `unconfirmed` lists those fields, and the
schema requires the list exactly when the status is `not_confirmed`. Saying a detail is
unknown is never confirming it, even if other details are confirmed. The decider sees the
status and, only when present, the `unconfirmed` list; a `not_confirmed` reply is not re-asked
like an unanswered check. Naming a problem without a replacement still reads as `confirmed`
(unchanged). Checked offline on both triggers; the 12 saved cancellation decide inputs and the
report input are identical, and only the reader prompt/schema differ. M101 caps `unconfirmed`
at four distinct fields, after an uncapped first live check ran past the input limit (most
likely a repeating list). A live check then read six fixed replies once each on Luna, all as
expected: the R151 staff and R153 driver replies read `not_confirmed` with the right fields,
and confirmed, corrected, not-addressed and mixed controls were right. Six calls, USD 0.0005984.
These are six single reads, not a reliability score.

## Branch-holder replay after M94–M97 — R153, 2026-11-14

One authorized live replay on `ef4f2ef`, roles played from the approved sheets. Staff got
no message of any kind; the decider asked only the previous driver, and after the merchant's
details reply and the driver's account it sent one report to the configured Branch Manager.
Eight calls, no retries/corrections, USD 0.005178945. The confirmation reader marked the
driver's “I can't confirm the customer name or the amount” as `confirmed`, so the R151
error is general, not specific to staff. The report still labels the previous driver
“Parcel holder”. The merchant was not asked for the customer's account. The `custody_gap`
path was not exercised live. No product behavior changed for this run.

## Branch-holder cancellation check — R151, 2026-11-14

Owner M92 authorized one Codex-played approved-sheet run on application `1f0c5e4` (unchanged
runtime). The cancellation card stayed active on all five wakes. The previous driver,
merchant and branch staff supplied separate accounts, and one pending report reached the
configured Branch Manager. Staff received no execution instruction. The case remains open
for the manager; it did not enter quiet watching or close. No manager decision was invented.

This was a partial result. A fixed customer-details check to staff blocked the first attempted
parcel-facts question under the one-open-question rule until staff replied. More seriously,
the confirmation reader marked “I do not know whether the customer phone, address or amount
are correct.” as `confirmed`. That is a semantic error, even though JSON validation passed.
The final report preserved the staff uncertainty and branch-delay unknown; the internal
confirmation result is still wrong. These observations are not fixed by the successful report.

Fifteen live calls across five wakes (nine decide, one translate, four confirmation reads and
one report writer), no retries/output corrections; USD 0.011808890 provider-reported cost,
known for all calls. Five outbound messages and four Codex-played replies. Exact transcript,
raw trace, audit and review are in the workspace R151 record. No product behavior changed,
no replay or other paid run occurred, and no real integration was tested. D5 stays incomplete.
General confirmation/role-sensitive flow fixes should be checked on both trigger kinds, with
any cancellation input/schema changes reviewed under M83/M89 before an authorized live replay.

## Customer and combined-message anchors (M138)

The coordinator reads each eligible case's customer name from scoped company order
details and passes it to ReplyRouter and the same Python validation gate. Exact,
case-insensitive whole-name mentions identify an order only when unique among this
person's open orders; no fuzzy names or inferred spellings. Customer names can also
clarify a saved held reply. Missing names leave order-number routing available.

The front door passes the original ordered held references when a reply targets a
combined outbox message. The coordinator resolves each reference using this person's
outbound case links and supplies its `(n)` positions. Closing a case never renumbers
the message. Unknown/ambiguous positions and duplicate customer names are held.
Numbering is scoped to that specific reply-to message, never inferred from case order.
The model sees the same names/positions that validate its exact excerpts; cross-case,
omission and held-reply contradiction checks also use those anchors. Scripted offline
tests verify these paths; no fresh live-model quality claim is made.
