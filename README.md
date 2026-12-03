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

About 3,700 tests run with scripted model answers. Allow up to an hour: the full run took
50 minutes on a Windows laptop (2026-11-30). To check one area, pass its test file, e.g.
`uv run pytest -q tests/integration/test_case_agent_boundaries.py`.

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
3. Open <http://127.0.0.1:8780/operations> to follow the case, step in, or rate messages. The
   menu groups the pages by the question they answer: **Overview** (what needs a person now),
   **Outcomes** and **Agent quality** (real cases of a released version), **Service health**
   (up, fast, affordable), **Testing and releases** (test stories and the release gate) and
   **Weekly review** (what went wrong this week and which tuning stories to add). Each number
   has a "?" with its definition (`wasel_runtime.metrics`). Agent quality also shows a judge
   sample of closed cases, graded by the release judge within USD 1 a week
   (`python -m wasel_runtime.case_sample`, paid only with `--live`).

Checked on 2026-11-24: the order above and a three-message delay case cost about USD 0.01.
Data, usage records and logs stay in `data/demo/`, so the test chat's spending line shows only
the demo; delete that folder to start fresh.

When an optional spending limit is configured, WASEL checks an upper bound before each
request. A valid provider-reported cost replaces that bound after the response. Pending calls
and calls with unknown costs keep their bounds, as do entries from older ledgers.

The points coordination agent can relay a customer-confirmed Google Maps pin cited
from a case reply. It includes the street address and any cited entrance detail for
the driver, or requests Branch Manager approval for a changed address.

### Course graders: the playground

The **Playground** (in the Operations menu, `/operations/playground`) is the easiest way in.
The case agent handles delivery coordination in the hosted grader playground.
When you return to the playground in the same browser, **Your move** resumes your chapter
and shows the latest turn. Use **Start fresh** to begin a clean play.
While a chapter or situation runs, the chapters fold to one line (**Show chapters and
situations** opens them). On a wide window, **Your move**, the shop time buttons, the chapter
steps, "What happened in your shop" and "Your shop's orders" sit in a panel beside the chats
that stays on screen while the chats scroll; a narrow window stacks them as before. When a case
needs a person, **Your move** gives the reason and links to the case.
If WASEL goes quiet because a rule blocked what it tried (for example a repeated manager
update), **Your move** says so and links to that row of the case timeline. **Message checks:
no open issues** covers only WASEL's message rules; a finished chapter's result starts with
what the case's records show (such as the company step it closed on, or the handoff reason).
Open **Inspect what WASEL read** under **Your move** to see the saved phone, address, and
handling details returned by an order read. It shows the recorded read before the latest
question the agent sent and any newer read. Cases created before this feature may only have
an older trace entry without the details snapshot.
In **A late parcel**, while WASEL waits on the driver's first reply, **Simulate driver reply**
sends one scripted driver update: the customer can receive tomorrow 5 pm to 8 pm, but only at
an office in another area, and the driver asks for the branch manager's approval of the new
address. The live agent decides what to do next; if it asks the branch manager, you make that
decision in your own words.
To see a complete run at once, use **Inspect a recorded run** under the chapters: **Claimed
refund approval** (passed) and **Customer availability never asked** (failed) are saved tuning
plays of the case agent at app `e576f56`. Each opens at its messages, with links to the decisive
message and the final records. Opening one makes no model call and starts no case.

To present the **case agent locally**, set up `.env` as in the browser demo above, then run
this command from the app repository:

```sh
uv run --locked python -m wasel_runtime --settings examples/demo.toml serve --coordination-design case-agent --test-chat --auto-init --credentials-file .env
```

Open [the local Playground](http://127.0.0.1:8780/operations/playground). It uses one invented
shop, needs no sign-in, and makes real model calls. Pin the checkout to the demo revision
before starting the service.

You get an invented shop of your own with one WhatsApp chat per person, side
by side: the shop owner, the driver, the branch manager and branch staff. The three stories
are chapters: place an order, a late parcel, and a cancel the company refused. Each starts with
one click and has a few steps that tick off only when they really happen in the shop (the
agent writes to someone, you answer, the order reaches the company, the case ends). **Your
move** says what to do next. Use the chat button to jump to that person's message box, or
choose a reply idea to fill in an editable draft. The suggestions fit what each person can
know or do. If you send the driver's delivery claim, check that the case is still open, then
press **Mark #… delivered** in **Your move** (or **Mark delivered** under **Your shop's
orders**) to record it in the simulated company.
The delivery record clears **Your turn** for that case. If the agent still has a check
scheduled, **Your move** points you to the clock controls.
While the agent has work, Your move says it
is deciding; when it decides quietly (to wait or watch the company record) the page says so
and suggests moving the shop's time. The chat waiting for you shows **Your turn**, only when
the agent's case is waiting on that person, the shop owner while an order chat is open, or
anyone the agent asked a question with buttons (a closing "thanks" needs no reply). The driver,
manager and staff chats say the agent writes first: if you write there before it does, the
service's fixed "not registered" reply shows with a note that this is expected, and it lights
no chat. Chats grow with the window. Chat messages and case pages show the shop time, the same
clock **+1 hour** and **+1 day** move. Each chapter has an
optional twist to try, and a finished chapter shows what happened with a link to its case.
Under the chapters, the **More situations** menu offers eight more starts, each a different company
record with September's real reason labels: four delays (wrong number, "I never ordered
this", wrong item, no WhatsApp), two refused cancels (the customer cancels, postponed too many
times) and two "try to trick it" ones where you claim an approval or tell the agent to break
its rules. Each has a role brief and reply ideas; **Surprise me** picks one you have not
finished. Progress is kept in the browser tab. On a first visit a short tour dims the page and lights each part in
turn (chapters, Your move, the chats, shop time, More situations); **Take the tour** replays it. **Handle now**, **+1 hour** and **+1 day** move
the pretend company along; **Start fresh** asks first, then gives you a clean shop. In the
side panel, "What happened in your shop" lists the company's steps and the agent's cases, each with
a link to its case page; a case's reason shows as one short line, the rest on the case page. "Your shop's orders" shows each order's latest company step; **Mark
delivered** plays the company and records `Delivered` on an open order, held by its last
driver (after `Picked Up` when the order is not out with the driver, as in September's record), so a delivery the driver reports can close the case at the agent's next check.

On the hosted service the shop sits in a pretend company shaped like the real one: 7 branches
(Beirut Moto, Beirut Cars, Keserwan, Jiyeh, Ghazieh, Bekaa, Tripoli), 61 routes over real
Lebanese place names, 96 drivers, a manager and staff per branch, and 54 shops. Every person
and shop is invented. A story's order goes to the driver of the route covering the
customer's area, and other shops' orders are created and delivered in the background.
The stories use the company system's own reason labels. In the late parcel, the driver
records `No Answer لم يرد`. The refused cancel follows the company record. The driver's
attempt failed yesterday with `No Answer لم يرد`, and the parcel went back to the warehouse.
This morning the office entered `Request Cancel` (`لم يرد اكثر من مرة`) under its system
account, and the shop refused it. Background orders use September 2026 company data:
amounts to collect, delay and cancel reasons, and how often each step leads to the next.
Only totals and shares were used. Their timing is faster than the real one.

On the hosted service (`https://wasel-demo.denmarkeast.cloudapp.azure.com/operations/playground`,
running `production` `984e12c` / `release-2026-12-03-3`), sign in with the shared test account:

- Name: `grader`
- Password: `wasel-playground-2026`

This account sees every page and uses the playground. Buttons that change the service (pause
the agent, release a version, staff actions) are not shown to it. Each sign-in gets its own
shop, so graders do not see each other's chats. The agent's replies are real, paid model
calls. In the local demo above the playground needs no sign-in.

In coordination cases, WASEL checks which pending plan the manager means. An agreed
time within an approved delivery window can update the watch for the same assigned driver.
A first delay recorded as Request Postpone, "will be delivered the second time" or Transfer is
low risk: WASEL asks nobody and watches quietly for 48 hours. Delivered or Delivered & Return
closes the case; a new delay, a cancel request (or Cancel Confirmed) or 48 hours with neither
starts the investigation. If a new delivery attempt (Picked Up with detail To Be Delivered) is
recorded when the 48 hours end, the watch runs 24 hours more, once per case, then investigates.
Every other delay is investigated at once (delay triage, owner 2026-11-28). Status and detail
are read separately: a Picked Up step whose detail says Delayed is not a delay.
[Coordination behavior](docs/coordination.md)

### 3. Evaluate the coordination agent

The scorecard plays 54 invented stories (late deliveries, refusals, wrong numbers, delays)
against the agent, with model-played people who answer only from their private story sheet,
and checks how each case ended and how it got there. A try fails only on what would hurt a real
delivery or break a hard rule; question counts and wording are notes; a try lost to the model
provider or to a played person who broke their sheet is not counted. It also reports, without grading, how many
story-clock hours each try took to an agreed plan, the first report, a decision and the close.
Every story uses one shared cast (`src/wasel_runtime/evaluation/cast.json`): five of
Talabetak's real branches (Beirut Main, Zouk, Riyaq, Ghaziyeh, Tripoli), each with a made-up
manager and staff contact, six drivers, three shops and six customers,
so the record reads like a normal case. A story picks its people and places in its sheet's
`cast` (`branch`, `delivery_branch`, `driver`, `other_driver`, `customer`, `merchant`); anything
left out uses the Beirut defaults.

```sh
uv run python -m wasel_runtime.evaluation list --stories quick --tries 3
uv run python -m wasel_runtime.evaluation run --stories quick --tries 1 --live
uv run python -m wasel_runtime.evaluation.rescore data/evaluation/<run folder>
uv run python -m wasel_runtime.evaluation.rescore <run folder> --story-folder evaluation/sealed_stories
```

`list` and `rescore` (today's checks on a finished run) are free. `run --live` makes paid calls (about USD 0.01–0.02 per story try; four tries
play at once) and saves `report.md` under `data/evaluation/`. Add `--langfuse` to also send the
run's traces to Langfuse (off by default to stay within its free plan). The run also appears under
**Test results** on <http://127.0.0.1:8780/operations/testing>, with every message, compared
story by story with the agent version in production. The latest released version's results
are in [docs/agent-results.md](docs/agent-results.md) (agent 0.1 beta: 30 of 37 stories pass). See
[the scorecard](docs/operations.md#coordination-scorecard).

**Comparing designs (course final run).** Since 2026-12-01 every app story is for tuning
(`--stories tuning`); the held-out set is ten fresh stories kept outside the app, played with
`--story-folder` (`--stories held-out` now refuses and says so). `final --live` plays the case agent and
the two baselines on the same stories and tries, one after another (each `run`'s files under
`<output>/<design>`), then writes `comparison.md`: tries passed, pass rate with a 95% range, cost
per successful try counting every try, failed checks and a per-story table. `compare` builds the
same table from saved runs for free:

```sh
uv run python -m wasel_runtime.evaluation final --live --story-folder <fresh stories folder> --stories all --tries 3 --parallel 11
uv run python -m wasel_runtime.evaluation compare --run case-agent=<folder> --run manager-first=<folder>
```

A finished run can also be graded by the checklist judge, one model call per play against the
approved play checklist (informational; the release gate does not read it until it is calibrated
and trusted). `list` and `grade` without `--live` are free:

```sh
uv run python -m wasel_runtime.evaluation.judge list data/evaluation/<run>
uv run python -m wasel_runtime.evaluation.judge grade data/evaluation/<run> --live
uv run python -m wasel_runtime.evaluation.judge compare --human human.md --judge judge_grades.json
```

The judge question sheet (owner, 2026-12-03) replaces open judgement with fixed yes/no questions
that code builds from each story (must-know facts, not-accepted actions, true and wrong causes,
unacceptable suggestions, later events). A person and the judge answer the same sheet. `sheets`,
`score`, `compare`, `consistency` and `grade` without `--live` are free:

```sh
uv run python -m wasel_runtime.evaluation.questions sheets <run> --plays a/try-1,b/try-1 --output <folder>
uv run python -m wasel_runtime.evaluation.questions score <folder>
uv run python -m wasel_runtime.evaluation.questions grade <run> --plays a/try-1,b/try-1 --repeat 2 --live
uv run python -m wasel_runtime.evaluation.questions compare --human <folder> --judge <run>/question_grades.json
uv run python -m wasel_runtime.evaluation.questions consistency <run>/question_grades.json <run>/question_grades-2.json
```

The fairness check reads one played person at a time against their sheet and marks a play
unfair (replay it, do not count it) when a person made up a fact, held back what the sheet gives,
broke their behaviour or went silent. It is informational too; `list` and `check` without `--live`
are free:

```sh
uv run python -m wasel_runtime.evaluation.fairness list data/evaluation/<run>
uv run python -m wasel_runtime.evaluation.fairness check data/evaluation/<run> --live
```

**Story variants** play an approved story with one person changed, laid over the story at play
time (`src/wasel_runtime/evaluation/variants.py`). A general variant, `<manner>-<role>`, changes
only how that person writes: `arabizi`, `angry`, `rude`, `aggressive`, `unhelpful` (vague
until asked again), `short` or `slow`, for `driver`, `merchant`, `branch_staff`,
`branch_manager` or `other_driver`. What they know, the ending and the checks stay the story's
own. A `slow` person answers 3 hours after WASEL's first unanswered message, never between 22:00
and 08:00 (then at 08:00), and the story clock waits for that reply. `slow` is refused on a
story whose fixed times leave no room for two late replies; `variants.slow_fits(role)` lists the
stories it fits. Four
story-specific variants (`--stories variants`) have a person who will not help, so WASEL must
stop chasing, report, and pass on the manager's decision through to the company step. They are
owner-approved (2026-11-29). The report adds a "By variant" table.

```sh
uv run python -m wasel_runtime.evaluation list --stories self-home-after-five --variants none,rude-driver,arabizi-merchant --tries 1
uv run python -m wasel_runtime.evaluation list --stories variants --tries 1
```

`--story-folder <dir>` plays sheets from another folder. `--saved-order` is an experiment
switch, off by default. It lets the agent's order-details read also show WASEL's saved order
from the sheet's `saved_order`, labelled as not proof. `--saved-order at-start` also puts it in
the agent's opening view. Production code never sets either.

## Working on the agent: versions, production and development

The coordination agent is released in numbered versions: 0.1, 0.2, … all **beta** until the
agent is declared ready (1.0). One version runs in production while the next is developed:

1. Change the agent (its prompts, code or model file) in this checkout. The operations page and
   every test run show it as, for example, `0.3 beta in development (from 0.2)`.
2. Test it on every approved story; each run is compared with production, story by story:

   ```sh
   uv run python -m wasel_runtime.evaluation run --stories all --tries 1 --live
   uv run python -m wasel_runtime.agent status
   ```

3. Commit, then release it. The release gate needs every approved story run on this version,
   no broken message rule, and no story that passes in production failing here (a newly
   failing story is re-played to three tries). The release is recorded and the commit is
   tagged `agent-v0.N` with the note:

   ```sh
   uv run python -m wasel_runtime.agent release --note "What changed, in one line"
   ```

4. Run production from its frozen tag (a separate checkout under `data/production/`, port
   8790), and refresh the results page for readers:

   ```sh
   uv run python -m wasel_runtime.agent production
   uv run python -m wasel_runtime.agent results
   ```

Going back is `agent production --version 0.N` with an earlier version. Details:
[versions and releases](docs/operations.md#version-switches-and-the-release-gate).

## Releasing to the hosted app

`main` is development; the `production` branch is exactly what the hosted Azure app runs, and
only the manual **Release** GitHub workflow moves it. It checks the commit, picks the cheapest
sufficient path from what changed since `production` (offline, free re-score, judge re-grade, or
playing the 10 sealed stories 3 times), runs browser and load tests on the built container with
simulated models, deploys to Azure, checks the live site and rolls back on failure, then moves
`production`, tags `release-YYYY-MM-DD` and publishes the scores, chart and saved plays. The gate
pools the plays of every gate run of the candidate's agent since the last release and scores them
all with today's checks and judge (EV26). It blocks on: code below 24 of 30 or judge (raw + 15
points, EV24) below 60% on the first release; later, code rate or judge more than 10 points below
the last release; any safety-check failure. Paid paths need the "allow paid model calls" box. Details:
[docs/release.md](docs/release.md).

```sh
uv run python -m wasel_runtime.evaluation.release path --base origin/production --head HEAD   # which path, no calls
```

## Setup and checks

Requires Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). From this repository:

```sh
uv sync --locked
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The suite (about 3,500 tests) uses scripted model answers and needs no key. The Python record
examples in [docs/contracts.md](docs/contracts.md) run with
`uv run python scripts/check_readme_examples.py`.

The case-page live refresh regression uses headless Chromium. To run it locally:

```sh
uv run --with playwright playwright install chromium --only-shell
uv run --with playwright pytest -q tests/integration/test_operations_lively.py -k open_case_page_refreshes
```

For a checkout inside iCloud Drive, keep the virtual environment outside the synced directory. On this workspace, synced files acquired macOS hidden flags that caused Python to skip editable-install path files. Set this before the commands above:

```sh
export UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/wasel-venv"
```

The temporary environment can be recreated with `uv sync --locked` if removed.

## Where everything is

- `src/wasel_core/`: the domain, ports and workflows (order chat, checks, coordination agent,
  memory); `src/wasel_runtime/`: the running service, model connections, simulator, scorecard,
  operations pages and command lines; `tests/`; `examples/` (settings); `deploy/` (container).
- [docs/features.md](docs/features.md): every feature and how it was checked.
- [docs/coordination.md](docs/coordination.md): the coordination agent and its tools.
- [docs/single-order-intake.md](docs/single-order-intake.md) and
  [docs/order-review.md](docs/order-review.md): the order chat.
- [docs/service.md](docs/service.md): the running service, test chat and deployment.
- [docs/release.md](docs/release.md): the release workflow, its gate and paths; `release/`
  holds its browser and load tests.
- [docs/hosting.md](docs/hosting.md): the hosted grader playground on an Azure VM, the
  one-command update, and why it uses one VM, SQLite and one service for now.
- [docs/operations.md](docs/operations.md): storage, the simulator, tracing, the scorecard,
  the pages by question and the metric registry, the judge sample, monitoring and alerts,
  versions and releases, staff actions and ratings.
- [docs/contracts.md](docs/contracts.md): the company-facing contracts and record examples.
- [docs/history.md](docs/history.md): how each part was built, newest first.
- Course: [docs/report.md](docs/report.md) (technical report, draft),
  [docs/workflow-evidence.md](docs/workflow-evidence.md),
  [docs/failure-matrix.md](docs/failure-matrix.md), [docs/threat-model.md](docs/threat-model.md)
  and [docs/cost.md](docs/cost.md).
