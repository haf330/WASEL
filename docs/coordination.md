# Delivery coordination (Stage 4)

Local synthetic workflow, not production. An agent investigates rejected cancellations: it reads the
order data, compares values, keeps a working theory, questions the merchant, the people who held the parcel
and the Branch Manager, then gives the manager a conclusion with its evidence and a proposed solution. The manager
decides and applies it. Delay triggers are not built yet. No WhatsApp, CRM or company connection, and
WASEL changes no company records and never contacts customers.

## The agent

`CaseCoordinator` (`wasel_core/coordination/agent.py`) turns events into wakes. Between events nothing
runs and no model is called.

- `poll_rejections(merchant_id)` opens a case per new rejection and saves the merchant's reply as a
  claim. A repeated event opens nothing.
- `receive(recipient, text, dedupe_key=...)` saves a person's message once on their thread. A person
  the agent has not contacted is ignored; a reply when no case is open stays on the thread. With one
  open case, code attaches the reply without a routing call unless it explicitly names another order.
  With several open cases, one bounded model call proposes eligible cases and exact words; code checks
  each order, case and excerpt before attaching and waking them. An unclear or failed result stays
  saved but unassigned, and a fixed line asks for the order and issue. Other work on those cases
  continues. A later explicit clarification can attach the original and its clarification together.
- `run_due()` handles due deadlines, once each.

Each wake re-reads the company order, then `ToolLoopAgent` (behind the one-method `CaseAgent`
interface) lets the model propose one tool call at a time, up to 18 per wake. Saved records are the
agent's only memory, so a wake after a restart is like any other.

| Tool | What code checks |
|---|---|
| `read_case`, `read_order` | Nothing to check. These only read. |
| `read_order_details`, `read_earlier_cases` | Only this order and merchant. Details are saved as evidence the agent can cite: phone, address, item and price now and as first submitted, and any differences. |
| `compare_phones` | Each value must come from the company record or from someone's words in this case. Code says same, near, different or unreadable, and saves the result as evidence. |
| `update_theory` | At most six causes. A cause marked supported or ruled out must cite real evidence: `claim:N`, `evidence:N` or `step:N`. |
| `message_person` | The model gives a role, and optionally a step for someone who held the parcel, never an address. One message per person per wake, none while waiting on that person, and the order is re-read first. The text must name this order, no other order, not copy a manager's message, and not repeat exact words already sent to that person. A first message to someone with an unknown language needs English and Arabic. |
| `save_claim` | The quote must be exact words from an inbound message. Code attributes it. |
| `propose_to_manager` | Must cite a saved claim, and only one proposal waits at a time. After a decision, it needs new evidence. Code writes the company facts, attributions and silent people into fixed English sections. |
| `record_decision` | Only the Branch Manager's own message, after the proposal, with the exact deciding words. |
| `tell_decision` | Only after approve or change, to the merchant or a person who held the parcel, once each. It must say whether the decision asks them to act; if so, code adds a fixed question asking whether they will. The agent cannot sleep until the merchant has been told. Code cannot verify that the model's wording matches the decision, so live runs check it (M23). |
| `record_follow_through` | Their exact words, from someone asked to act: will apply or will not. Saved as their claim as well. |
| `close_case` | Needs a company step newer than the case opening, or the manager's exact words. Closing messages nobody. |
| `wait` | Refused if nothing would wake the case. Checked once if the manager just replied to a pending proposal. |

**One-decision agent.** `DecisionAgent` in `coordination/decision.py` is an alternative for the investigation stage, used with
`examples/coordination-decision.toml`. Code saves every reply as a claim, reads order details and earlier cases, and compares
phone numbers before calling the model. The model returns one decision: unlimited thinking, its causes with each one's deciding
fact, and ask, propose, wait or close. Code carries that out through the tools above, so their rules still apply, and code cites
every claim in the proposal. A proposal states a best explanation, which needs a supported cause, or "could not determine" with the
reason, in which case it names no cause. It also pushes back once if an open cause's deciding fact could still be asked. A refused decision
goes back to the model, up to four decisions a wake, then the case is flagged. Once a proposal exists, the step loop takes over.

**Model service errors.** OpenRouter can answer with an error body instead of a reply. One with a temporary
code (408, 429, 500, 502, 503, 504, or a `rate_limit_exceeded` type) is retried like the same HTTP statuses, with
the configured pauses; any other error body stays `model_refused_or_invalid_response`. The coordination model
tries the settings' candidates in order: when the first stays temporarily unavailable after its retries, the next
one is used, and a `model_fallback` event is recorded. `examples/coordination-decision.toml` lists GPT-6 Luna on
Azure, then the same model and prices through OpenAI (owner, 2026-11-12; OpenAI's data terms are not checked in
the project records, unlike Azure's).
It has run only on invented data, in single runs per scenario.

**Reviewer.** With `agent_kind="reviewed"`, a proposal is held while `coordination/review.py` makes two calls, on its own model when
`reviewer_settings_path` is given, such as `examples/coordination-reviewer-haiku.toml`. One forms a view from the evidence without seeing the agent's
causes, thinking or draft. The other audits the agent's whole path: whether each call was appropriate, how the result was interpreted, the next action,
and whether the conclusion matches the evidence. It accepts, or sends the agent back with findings and a fix, at most twice. The agent writes the
conclusion. Each send-back gives two more questions per person and three more decisions in that wake, and allows questions at the silence deadline for
that wake. The reviewer sends nothing itself. The manager sees any unresolved concerns, and both views if they still differ. If it fails after retries,
the proposal goes out labelled "Not reviewed". It has run only on invented data, in single runs, and its send-backs have not yet improved results.

**Investigation rules.** The agent must save two separate causes before its first question, and give its thinking
(facts established, what would test each cause, what does not fit) with every question and proposal. On the first wake
code asks once whether the merchant and everyone who held the parcel were asked. Before a proposal, the manager is
questioned only if the agent insists, after one refusal. It cannot propose while a reply is awaited, except at the 24-hour
silence wake, which also refuses new questions. Before any proposal goes out, code asks it once to check its best
explanation. A question must say what each answer would change. Each person gets three
questions per case until the manager decides; after that the limit no longer applies, because people may need
answers to carry out the decision. A message showing the company's phone number is refused until that person
has given a number themselves, so answers stay independent. A proposal needs a saved theory. The agent gets
a draft list of possible causes as hints (`cause_hints.md`). It is unreviewed by the owner and is not a list of
company rules.

**The proposal** leads with WASEL's conclusion, labelled as not a verified fact: the most likely cause or
"Could not determine the cause", then the proposed solution, what happened, what was ruled out, what is still
open, what was checked, every company step, who said what, conflicts and unknowns.

**Silence** (timings are settings, `coordination_timings`). A person gets one fixed reminder repeating
the question at 2 hours, with no model call. At 24 hours the agent proposes and lists who did not
answer. A manager gets one reminder at 2 hours, then at 24 hours the case is flagged and stays open.
Silence never decides anything.

**After a decision.** On approve or change, the agent tells people as the manager's decision. The case
stays open until a company step shows the change or the manager closes it; the timeline is re-read
daily with no model call unless it moved. A decline tells nobody.

**Who holds the parcel.** The holder can be anyone in the flow, a branch or a virtual holder. The agent
sees the current holder and every person who held the parcel, marked by whether they still do. It can
ask any of them what happened, and tell one a decision that asks them to act even if they no longer hold
it. Code reaches only people named in the company steps. A branch or virtual holder has no contact: the
manager of the delivery branch handles those.

**Follow-through.** After a decision, someone asked to act must say whether they will. A yes is their
claim and does not close the case; only a company step or the manager does. A no goes to the manager at
once with their exact words, and flags the case. Silence gets one reminder at 2 hours; at 24 hours the
manager is told and the case is flagged, with no model call. A late answer is still saved and passed on.
WASEL never arranges a replacement itself. A manager's reply with another plan goes through a new
proposal. Whether someone counts as asked to act is the model's judgment, and code cannot check it, but the agent is asked once before sleeping if nobody was asked to act on an approved decision.

**Staff changes win.** A deadline re-reads the order first. A new step replaces the reminder with a
wake, and a change during a wake refuses anything about to go out.

**Failures.** A provider outage or unreadable order keeps the work and retries after 15 minutes; after
three failures the case is flagged. A wake saved before running resumes after a crash without repeating
a message already claimed. Running out of steps flags the case. No Branch Manager in settings flags the
case and sends nothing.

Every wake, tool call, result, message and reported cost is saved in the case trace
(`case_trace`), and per wake in the diagnostics file.

### Live model

```bash
uv run python -m wasel_runtime.geography --settings examples/coordination-luna.toml budget-init
```

`wasel_runtime/coordination_agent.py` provides `live_coordinator`, using `openai/gpt-6-luna` through
`examples/coordination-luna.toml` with its own ledger and diagnostics and no spending limit. The
simulator's `fixture-coordination-sender` account reads for it. Instructions are in
`wasel_core/coordination/agent_instructions.md`; the separate reply router uses
`wasel_core/coordination/routing_instructions.md`. The router shares the agent's model settings and
usage ledger. Reasoning stays off because low showed no clear gain: on 12 invented hidden-cause scenarios × 3 runs,
off found the true cause in 26 of 36 and low in 22 of 36, while low had fewer misses (2 against 4) and
more workable solutions (32 against 30). That gap could be chance. Those scenarios and the scoring were
written by the coding agent, so this is a comparison, not a pass mark. For routing, eight invented patterns × 3 calls on the
final prompt scored 17/24 pass^1 and 4/8 pass^3; the seven misses were unnecessary holds,
with no wrong assignment observed. Owner acceptance of that question rate is pending.

## Company reads

`CompanyCoordinationPort` (`wasel_core/ports/coordination.py`) has two reads, implemented
only by the simulator. No real Talabetak operation for either is known.

- `read_order_history` takes a `CompanyOrderReadRequest` and returns the order's steps. Each
  `OrderStep` keeps status, detail, holder, assigner, time, reason and branch as recorded.
  Status words are not interpreted. `CompanyOrderHistory` also has the delivery branch and
  the company's delay and cancel-request counts.
- `list_cancellation_rejections` returns a merchant's rejection events after a given
  sequence, oldest first. Each event holds the merchant's reply and contact.

Results are `found`, `no_information`, `access_denied`, `temporarily_unavailable` or
`invalid_company_data`. Another merchant's order reads exactly like a missing one.

`ParcelHolder` can now be `virtual`: a warehouse, transfer line or cancel transfer. A holder
is what the company lists, not proof of where the parcel is.

### Simulator behaviour (our assumptions, not company rules)

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-order-step --number NUMBER --status "Request Cancel" --holder-kind person --holder-reference driver-1 --reason "Wrong Number" --branch BRANCH
python -m wasel_runtime --settings examples/simulator.toml sim-delivery-branch --number NUMBER --branch BRANCH
python -m wasel_runtime --settings examples/simulator.toml sim-cancel-reject --number NUMBER --reply "Keep it, the customer is home" --contact synthetic:merchant
```

- Steps use a fixed invented status list, and counts are worked out from the steps.
- A rejection needs the order's latest step to be `Request Cancel`, and each cancel request
  can be rejected once.
- A rejection adds no step. The order changes only when staff add one.
- The event feed is read per merchant. Whether real events are pushed or polled is open.
- A person holder is reachable at an invented `synthetic:<reference>` address.

The company questions are T009 in the workspace planning record.

### Order details and comparing values

`read_order_details` returns what the company record says now and what the merchant first submitted: phone,
address, item and price. The two can differ, which is evidence of where a wrong value came from. A record can
be wrong, so it is not proof. `wasel_core/coordination/compare.py` compares phone numbers exactly, in any common
format, and reports `same`, `near` (a likely typo), `different` or `unreadable`. It says nothing about which is
right. `cases_for_order` lists earlier cases on an order.

The agent reads these through `read_order_details`, `read_earlier_cases` and `compare_phones`.

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-order-details --number NUMBER --name "Invented Customer" --phone "03 111222" --address "Invented street" --submitted-phone "03 112222"
```

## Branch limits

`coordination_limits` in the settings file sets each branch's `late_limit_hours` and
`no_action_limit_hours`. `CompanyPolicy.coordination_limits_for(branch)` returns them, using
72 hours for anything left out. 72 is a starting value to tune, not a confirmed company rule.
Nothing reads these limits yet; the clocks are a later increment. `branch_managers` maps a branch to
its manager, with no fallback. The order's delivery branch is used, or its current step's branch.

## Durable records

`SQLiteCoordinationStore` (`wasel_core/memory/coordination.py`, application schema 11; run
`db-upgrade` on an older database) saves:

| Record | Rule the store enforces |
|---|---|
| `CoordinationCase` | The same trigger reference opens one case. Closes once, with actor, time and reason, and cancels its pending deadlines. |
| `PersonThread` | One thread per channel and recipient, however many cases that person is in. |
| `CaseParticipant` | Merchant, parcel holder (anyone named as a holder, shown as "person who held the parcel") or branch manager, one role per case. Customers have no role. |
| `OutboundMessage` | Saved as claimed before sending. Case must be open, include the person, and the text must name its order number. |
| `InboundMessage` | Saved in arrival order; a repeated delivery is saved once. An assignment needs an open case and that person taking part. Multiple exact excerpts are attached atomically. A refused late reply stays on the thread. |
| `ReplyHold` | Saves an ambiguous message and eligible case IDs without assigning it. A later message must name the selected order; resolution links both messages atomically. |
| `CaseClaim` | Append-only; conflicting claims all stay. A cited quote must come from that case's assigned words and match the sender's identity and role. |
| `CaseDeadline` | One pending per case, kind and person. Fires once, only when due. |
| `CaseProposal` | One pending per case. Decided once, with the manager's message and words. |
| `DecisionCommitment` | One per person per proposal. Answered once with exact words; a late answer can replace `no_answer`. |
| `CaseTraceEvent` | Append-only. Holds message text and model reasoning, so it is staff-only. |

Every case read and write needs the merchant ID, and a wrong merchant reads as not found. A
thread can span merchants, for example a branch manager's, so `case_messages` projects only
that case's assigned inbound words, masks another order number in a shared span, and redacts
combined outbound text that names other cases.
`thread_messages` returns the whole thread and must not be
shown to anyone but that person. Audit entries hold codes and references, never message text.

## Sending at most once

`CaseMessenger.send` claims the message, calls the messaging port once, then records `sent`,
`failed` or `unknown`.

- A repeated `dedupe_key` returns the saved message without sending. The same key with other
  text or cases is a conflict.
- A crash after the claim leaves it `claimed`, listed by `unresolved_outbound`. It is never
  sent again automatically, so a person may receive nothing rather than two copies.
- A raised error or a mismatched result is recorded as `unknown`.

Only recording messaging is used. A provider reporting acceptance is not proof of delivery.

## Not implemented

Delay and limit triggers, the playground, a background runner that
calls `run_due`, and every real adapter. Two coordinators running at once on one database are not
protected from each other. Reply language is a model preference: Arabic and Arabizi merchants can
receive English. Code cannot check that a message told to someone matches the manager's decision.
Live multi-case routing has been probed on invented cases; the extra clarification rate needs
an owner decision before calling Increment 3 complete.
