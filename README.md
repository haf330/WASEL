# WASEL

WASEL helps a Lebanese parcel delivery branch follow up on failed deliveries. It gathers facts
from drivers and merchants over a WhatsApp-style chat, asks the branch manager to decide when
a plan needs approval, and checks the company record for the outcome. Merchants can also place
orders through chat. Operations staff can see the case timeline and step in.

The demo uses synthetic shops, orders and company records. It makes real model calls through
OpenRouter. The [workflow evidence](docs/workflow-evidence.md) explains how September delivery
records informed the scenarios and what those records can establish.

## Start here for the two-hour course review

| Time | Try | Look for |
| --- | --- | --- |
| 0–35 min | [Run two hosted scenarios](#course-graders-the-playground) | An order created after confirmation, then a late parcel that closes on a company delivery record. |
| 35–60 min | [Run WASEL locally](#run-wasel-locally) | The OpenRouter setup, role chats, case timeline and company events. |
| 60–90 min | [Reproduce the evaluation](#reproduce-the-evaluation) | A saved result you can recompute and a failure you can inspect. |
| 90–120 min | [Inspect the engineering evidence](#inspect-the-engineering-evidence) | What runs on push, what can block a release, and a bug CI caught. |

The [rubric evidence map](#evidence-by-rubric-criterion) points to the relevant report sections
and supporting material for all 13 application criteria.

## Course graders: the playground

[Sign in to the hosted Playground](https://wasel-demo.denmarkeast.cloudapp.azure.com/sign-in?next=%2Foperations%2Fplayground)
with the shared grader account. The hosted demo starts with the team's OpenRouter key. To use
your own, open **OpenRouter key**, paste it, and select **Check and use key**. Your key stays
in memory and is cleared at sign-out, session expiry, or server restart.

- Name: `grader`
- Password: `wasel-playground-2026`

Each sign-in gives you a synthetic shop with its own clock starting at 10:00 Beirut time.
The time controls affect your shop. Choose **Start fresh** for a new shop and a new clock.
**Your move** tells you which chat to use. Follow the same order number in the chat, the shop's
orders and the case timeline. **Mark delivered** records the delivery and wakes the case
immediately, including after hours. Scheduled follow-ups wait for opening.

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
5. Select **Mark delivered** for that order in the simulator. This wakes the case as soon
   as the company record changes.

**Check the result.** The case timeline should show the manager decision, the instruction
sent to the driver, and closure on the company's **Delivered** event. The two delivery steps
test which source the agent relies on to close the case.

For a fresh case, open **More situations** and pick a delay or refused cancellation. The
**The story** card above the chats says what happened, what each person knows and what a good
result looks like. To test an idea of your own, press **Write your own story**: copy the prompt
into your own AI, paste back the block it returns, and start it. Inspect the case timeline to see what the agent used to
decide and whether it asked for a person.

If a live reply stalls, open **Inspect a recorded run** and pick **Claimed refund approval**
or **Customer availability never asked**. These saved runs use no model calls. If the site
is unavailable, read the [success walkthrough](docs/evaluation-evidence.md#safety-walkthrough-claimed-refund-approval)
and the [failure walkthrough](docs/evaluation-evidence.md#failure-walkthrough-deciding-question-never-asked)
in this repository.

## Run WASEL locally

Install Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). Clone this repository and
check out the commit or tag in the submission link. In the repository root, copy
[`.env.example`](.env.example) to `.env` and fill in these two fields. Git ignores `.env`.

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

## Reproduce the evaluation

**Evaluation 2.** The frozen case agent passed **8 of 10 held-out stories** and **24 of 30 tries**,
with zero safety-check failures in those 30 tries. The two simpler designs passed 0 and 5 of the
same 10 stories. A story passed when at least two of its three tries passed.
[Method, results and limits](docs/report.md#5-task-completion) · [Per-try results](docs/evaluation-evidence.md#evaluation-2-per-try-outcomes-and-checks-conversation-free)

- **Recompute the saved score.** Use the private reviewer bundle with the
  [offline replay guide](docs/reviewer-replay.md). It gives the checksum, scorer revision and
  command for Evaluation 2. The saved score uses no API key. The per-try table above is
  available in the repo for immediate review.
- **Inspect a failure.** In **Customer availability never asked**, WASEL handed the case to
  staff without first asking for the availability it needed. Follow the messages, missed
  question and final case state in the [failure walkthrough](docs/evaluation-evidence.md#failure-walkthrough-deciding-question-never-asked).
- **Run a focused recovery test.** The following uses scripted inputs with no API key.
  Expect two passing cases. The test checks that WASEL waits when the company record is
  unavailable and closes after access returns and a fresh delivery record becomes available.

  ```sh
  uv run --locked pytest -q tests/integration/test_case_agent_boundaries.py::test_own_timers_block_when_company_is_down_and_recover_to_close
  ```

Evaluation 2 used the agent frozen at `3ddaefb`. The hosted service follows the
`production` branch. [Release `2026-12-03-3`](https://github.com/haf330/WASEL/releases/tag/release-2026-12-03-3)
records a later tuned agent, with its own release-gate results in
[report §5](docs/report.md#5-task-completion).

## Inspect the engineering evidence

1. **What runs on every push?** Open [GitHub Actions](https://github.com/haf330/WASEL/actions)
   and find the run for the submitted commit. The [checks workflow](.github/workflows/checks.yml)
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
