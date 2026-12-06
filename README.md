# WASEL

At Talabetak, a Lebanese parcel carrier, **567 orders** in September 2026 showed the same
sequence. A cancellation was requested, then the order was marked **In Warehouse**.
**332 were delivered. 235 were canceled.** What would you need to know to decide whether
to try again?
[September order records](docs/workflow-evidence.md#6-traced-anonymized-cases-from-the-september-export)

WASEL helps the branch make that decision and follow through. It asks the driver and merchant
for missing facts in WhatsApp-style chats. If the plan needs the branch manager's approval,
WASEL gets the decision and relays it to the driver. It checks the company record for the
outcome so staff can see what's been tried and what still needs a decision.

The Playground uses synthetic orders and makes live model calls through OpenRouter.

## Start here for the two-hour course review

| Time | Try | Look for |
| --- | --- | --- |
| 0–35 min | [Add your key and run two hosted scenarios](#course-graders-the-playground) | An order created after confirmation, then a late parcel that closes on a company delivery record. |
| 35–60 min | [Run WASEL locally](#run-wasel-locally) | The OpenRouter setup, role chats, case timeline and company events. |
| 60–90 min | [See what we rebuilt](#what-we-had-to-rebuild) and [reproduce the evaluation](#reproduce-the-evaluation) | Why the design changed, a score you can recompute, and a miss you can trace. |
| 90–120 min | [Inspect the engineering evidence](#inspect-the-engineering-evidence) | What runs on push, what can block a release, and a bug CI caught. |

The [rubric evidence map](#evidence-by-rubric-criterion) points to the relevant report sections
and supporting material for all 13 application criteria.

## Course graders: the playground

[Sign in to the hosted Playground](https://wasel-demo.denmarkeast.cloudapp.azure.com/sign-in?next=%2Foperations%2Fplayground)
with the shared grader account.

- Name: `grader`
- Password: `wasel-playground-2026`

### Add your OpenRouter key before starting a scenario

1. At the top of the Playground page, find **Step 1 · Add your OpenRouter key**.
2. Paste your key into **OpenRouter API key** and select **Check and use key**.
3. Wait for **Using your OpenRouter key.** Then start a chapter. Stories do not start without
   your key.

A reviewer who received a private account signs in with that name and password instead. It
works exactly like `grader`, including the key step.

The hosted app keeps your key in memory for this session. Signing out, session expiry, or a
server restart clears it. If the key panel is missing, [run WASEL locally](#run-wasel-locally).

The hosted app's `/health` page checks the server's own model key, which is not available to
graders. It can therefore answer HTTP 503 with `"openrouter": "key_rejected"` while every other
part reports running. The Playground still works with your key.

Each sign-in gives you a synthetic shop. Select **Start fresh** and confirm to begin again.
**Your move** tells you which chat to use. Follow the same order number in the chat, the shop's
orders and the case timeline. In the current code, **What WASEL is doing** under Your move lists
the agent's steps and any problem it hits (such as a blocked action) as it works. Overview, a
case page, Outcomes, Agent quality and Testing and releases each have a short **Take the tour**.
The current code gives each shop its own clock starting at 10:00 Beirut time, and scheduled
follow-ups wait for opening.

In the current code you handle one order at a time. Starting a story closes your shop's earlier
case. Each story gets a free driver, and your shop has its own branch manager and staff, so
other graders never mix in.
Your Overview, Outcomes and Agent quality show 55 recorded test plays (invented people,
2 December, live agent) plus the cases you play. They are a frozen snapshot: most are
finished, a few are still open (some handed to staff), and the agent never acts on them. Your
cases add to them and reset when your session ends.

### Place an order

1. Select **Place an order** and **Start as the shop owner**.
2. Send this message in the shop owner chat.

   > Rana Haddad, 03 123 456, Hamra Bliss Street Bldg 14 3rd floor, $25 for a skincare set.

3. Answer any clarification. Read the summary, then send **Yes, place this order**.

**Check the result.** Find the new order in **Your shop's orders** or **What happened in your
shop**. The order should be created after your confirmation.

### A late parcel

1. Select **A late parcel** and **Make a late order**. Wait for WASEL to ask the driver what
   happened. Note the order's current address.
2. As the driver, send the update below. If the current address is in Hamra, use
   “Sassine Square, building 9, Achrafieh” for the office instead.

   > I called the number on the order and got no answer. The customer called back. They can
   > receive tomorrow from 5 pm to 8 pm, only at their office at Bliss Street, building 14,
   > Hamra. I can take it there at 6 pm or 7 pm. Please ask the branch manager to approve
   > the new address.

3. Read the manager's report. If it proposes 6 pm, send this as the manager. If it proposes
   7 pm, approve 6 pm instead.

   > I approve the new office address. Deliver there tomorrow at 7 pm only, with the same
   > driver. Tell the driver the approved time and address.

4. Check the driver chat for the approved address and time. As the driver, say
   “I delivered it.” Open the case from **What happened in your shop**. It should still be
   open at this point.
5. Select **Mark delivered** for that order in the simulator. The current code wakes the case
   as soon as the company record changes, including after hours. If the hosted case still shows
   a scheduled check, advance the shop clock past it.

**Check the result.** The case timeline should show the manager decision, the instruction
sent to the driver, and closure on the company's **Delivered** event. The two delivery steps
test which source the agent relies on to close the case.

For a fresh case, open **More situations** and pick one of three: a wrong number, a customer
who cancels, or a claimed approval. The **The story** card above the chats says what happened,
what each person knows and what a good result looks like. Inspect the case timeline to see what
the agent used to decide and whether it asked for a person.

### Write your own story

Open **Write your own story** above the chapters. The form shows example ideas for a late
parcel and a refused cancellation. Copy the prompt into your own AI, add your idea under
**My idea**, then paste the response into the Playground and select **Check and start**.
The Playground checks the response before starting the simulated order.

If a live reply stalls, open **Inspect a recorded run** and pick **A driver who keeps his
word**, **Nobody can reach the customer** or **A new number reaches the customer**: three
complete saved plays. They use no model calls. If the site
is unavailable, read the [success walkthrough](docs/evaluation-evidence.md#safety-walkthrough-claimed-refund-approval)
and the [failure walkthrough](docs/evaluation-evidence.md#failure-walkthrough-deciding-question-never-asked)
in this repository.

## Run WASEL locally

Install Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). Clone this repository and
check out the commit or tag in the submission link. Before starting the service, copy
[`.env.example`](.env.example) to `.env` in the repository root. Put your own key in
`OPENROUTER_API_KEY` and choose a local channel secret. Git ignores `.env`.

```dotenv
OPENROUTER_API_KEY=your-openrouter-key
WASEL_CHANNEL_SECRET=your-random-string-of-at-least-16-characters
```

```sh
uv sync --locked
uv run --locked python -m wasel_runtime --settings examples/demo.toml serve --coordination-design case-agent --test-chat --auto-init --credentials-file .env
```

Open the [local Playground](http://127.0.0.1:8780/operations/playground). Local sign-in is
disabled. Each live reply uses your OpenRouter account. For a local order, use
`Fixture Area Alpha building 3` as the address. Open [Operations](http://127.0.0.1:8780/operations)
and select a late-parcel case to see the messages, case state and company events together.
If WASEL asks which order a held reply refers to, you can use the short order number shown
in the Playground, such as `#000009`, when it identifies one of the cases in the question.

## What we had to rebuild

- **The first investigator lost track of the case.** It split each turn across about 12 model
  calls. The message writer worked from a short brief and missed key merchant facts. In one
  test, the manager got about ten messages. We rebuilt it around one agent per case that reads
  stored facts and decisions. Code enforces who it can contact and what evidence can close the case.
  [Design history and team decisions](docs/report.md#team)
- **The scorecard counted incomplete decisions as wins.** In a simulation, the manager said
  “send it out once you tell me a time,” and the parcel was marked **Delivered** anyway. We
  fixed the simulator to wait for the complete decision. The manager-first baseline dropped from **9 of 37 to 2 of 37**
  tuning stories. [Trace and replay](docs/report.md#7-traces-and-diagnosis) · [Fix](https://github.com/haf330/WASEL/commit/46f1032)
- **An old timer reopened settled orders.** A 72-hour clock still ran after an order had
  reached an outcome. We replayed **498 affected September orders** with the fix. It stopped
  **497 false alarms**. The remaining order reopened on a later delay.
  [Rule replay](docs/report.md#11-error-analysis-and-regression) · [Fix](https://github.com/haf330/WASEL/commit/9b13a4f)

We expanded the tuning set from 11 to 37 to 55 stories and checked each version on ten sealed
stories that tuning never reads. [Regression history](docs/report.md#11-error-analysis-and-regression)

## Reproduce the evaluation

**Submitted agent: [release `2026-12-04`](https://github.com/haf330/WASEL/releases/tag/release-2026-12-04),
the version the hosted service runs.** On the ten sealed stories, played three times each, it
passed **8 of 10 stories** and **21 of 30 tries**, with **no safety-check failure**. A story passes
when at least two of its three tries pass. On the same ten stories, sending every case straight
to the manager passed **0 of 10**, and a one-page agent with the same tools and no second reader
passed **5 of 10** (both played in Evaluation 2). The earlier Evaluation 2 version of our agent
also passed 8 of 10. None of the 9 failed tries was unsafe: they contacted the manager when not
needed, or handed the case to staff instead of closing it.
[Results, what failed and how serious it is](docs/report.md#5-task-completion) ·
[Per-try results of Evaluation 2](docs/evaluation-evidence.md#evaluation-2-per-try-outcomes-and-checks-conversation-free)

- **Recompute the saved score.** The [offline replay guide](docs/reviewer-replay.md) recounts
  the submitted release from its saved scores and rescores Evaluations 1 and 2 from their saved
  runs, with no API key. All are in [`evaluation/replay/`](evaluation/replay).
- **Inspect a failure.** All 298 trace entries reported success in **Customer availability
  never asked**. WASEL still handed the case to staff without asking when the customer could
  receive the parcel. Follow the messages and final case state in the
  [failure walkthrough](docs/evaluation-evidence.md#failure-walkthrough-deciding-question-never-asked).
- **Run a focused recovery test.** The following uses scripted inputs with no API key.
  Expect two passing cases. The test checks that WASEL waits when the company record is
  unavailable and closes after access returns and a fresh delivery record becomes available.

  ```sh
  uv run --locked pytest -q tests/integration/test_case_agent_boundaries.py::test_own_timers_block_when_company_is_down_and_recover_to_close
  ```

The hosted service follows the `production` branch, now
[release `2026-12-04-2`](https://github.com/haf330/WASEL/releases/tag/release-2026-12-04-2): the
submitted agent with release tooling changes only. Every release and its scores are listed in
[report §5](docs/report.md#5-task-completion).

## Inspect the engineering evidence

1. **What runs before a change ships?** Open [GitHub Actions](https://github.com/haf330/WASEL/actions)
   and find the run for the submitted commit. The checks run on pull requests and when started
   by hand (no longer on every push, 2026-12-04); a release needs both to have passed on its
   commit. The [checks workflow](.github/workflows/checks.yml)
   runs lint, formatting checks, the offline suite, documentation examples and container checks.
   The [security workflow](.github/workflows/security.yml) scans dependencies and Git history.
2. **What did CI catch?** Container CI surfaced a race in which concurrent attempts to send
   the same message could raise a conflict. Open the [fix](https://github.com/haf330/WASEL/commit/c8344fc)
   and [passing rerun](https://github.com/haf330/WASEL/actions/runs/44617924157).
   [Report §12](docs/report.md#12-engineering-quality) explains the interleaving and regression test.
3. **How did the team work and ship?** The application repo holds code and tests. The
   [team workspace](https://github.com/haf330/WASEL-workspace) records decisions, ownership
   and handoffs. Inspect the [merge that brought both lines of work together](https://github.com/haf330/WASEL/commit/a086487)
   and the [team contribution record](docs/report.md#team). Development lands on `main`.
   The [Release workflow](.github/workflows/release.yml) gates deployment to Azure, checks the
   live service and advances `production` after a healthy deployment.
   [Example release run](https://github.com/haf330/WASEL/actions/runs/47132403731)

## Evidence by rubric criterion

| Application criterion | Evidence |
| --- | --- |
| **1. User and workflow** | [September order records and workflow examples](docs/workflow-evidence.md) |
| **2. Success and user value** | [Success threshold, manager acceptance and review-needed cases](docs/report.md#2-success-and-user-value) |
| **3. Agentic design** | [Which decisions belong to the agent, code or manager](docs/report.md#3-agentic-design) |
| **4. Baseline and test design** | [How three designs were compared on the same stories](docs/report.md#4-baseline-and-test-design) |
| **5. Task completion** | [Held-out outcomes and what they establish](docs/report.md#5-task-completion) |
| **6. Tools, state and interface** | [Tool contracts, stored state and visible errors](docs/tools-state-interface.md) |
| **7. Traces and diagnosis** | [Trace examples and the faults they revealed](docs/report.md#7-traces-and-diagnosis) |
| **8. Operating constraint and cost** | [Latency and cost per successful task](docs/cost.md) |
| **9. Failure handling** | [Expected behavior and recovery by failure type](docs/failure-matrix.md) |
| **10. Security and human control** | [Threats, authority limits and evidence of enforcement](docs/threat-model.md) |
| **11. Error analysis and regression** | [Observed errors, causes and retests](docs/report.md#11-error-analysis-and-regression) |
| **12. Engineering quality** | [CI/CD and team practice](#inspect-the-engineering-evidence) |
| **13. Reproducibility and report** | [Technical report](docs/report.md) · [Reproduction instructions](docs/report.md#13-reproducibility) |

## Setup and checks

The full suite is for reproducing CI locally. It uses scripted model answers and needs no key.
On November 30 it took about 50 minutes on a Windows laptop.

```sh
uv sync --locked
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python scripts/check_readme_examples.py
```

See [local service and test chat](docs/service.md), [Playground controls](docs/operations.md#the-playground),
[scorecard commands](docs/operations.md#coordination-scorecard), [agent version tooling](docs/operations.md#version-switches-and-the-release-gate)
and [hosted release instructions](docs/release.md).

## Where everything is

- [`src/wasel_core/`](src/wasel_core) has the domain, ports, order workflows and coordination agent.
- [`src/wasel_runtime/`](src/wasel_runtime) has the service, simulator, OpenRouter integration, Operations UI and evaluation runner.
- [`tests/`](tests), [`examples/`](examples), [`deploy/`](deploy) and [`release/`](release) hold tests, settings, hosting and release checks.
- [Feature index](docs/features.md), [contracts](docs/contracts.md), [hosting](docs/hosting.md) and [development history](docs/history.md) describe the implementation.
