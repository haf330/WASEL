# Releasing to the hosted app

`main` is development. The `production` branch is exactly what the hosted Azure app runs. Only
the **Release** workflow (`.github/workflows/release.yml`) moves `production` and deploys; nobody
pushes to `production` or deploys from a laptop (owner, 2026-12-03). The first release,
`release-2026-12-03`, is `fc6d715`; `release-2026-12-03-3` is `984e12c` (code 26 of 30, judge
76%, no safety failure). The current one, `release-2026-12-04`, is `72d8dbd`, released as a **New
baseline** (owner): code 21 of 30, judge 56%, no safety failure; it is the bar for the next and
the submitted course agent. `release-2026-12-04-2` (`3d35acc`, live) carries the same agent and plays
with release tooling changes only.

## Starting a release

On GitHub: Actions → Release → Run workflow, on `main`. Two boxes:

- **Allow paid model calls**: needed when the chosen path calls models (regrade about USD 3,
  full about USD 3). Without it, a release that needs them stops before any call and says why.
  Ticking it is the owner's yes for that run.
- **Full**: play the sealed stories even when a cheaper path would do.
- **New baseline** (owner, 2026-12-04): release whatever the gate's scores. The sealed stories
  are still played, scored and saved, and a blocked gate is recorded (`"new_baseline": true` in
  `release.json`, a line in the report) instead of stopping the release; its scores become the
  bar for the next release. A gate that could not score, the browser and load tests and the
  live health check still stop it.
- **Not agent changes** (owner, 2026-12-04): comma-separated files whose change does not touch
  how the agent plays although no allowlist covers them (for example a page-only function in a
  file that also holds an agent rule). They need only the offline path, and earlier gate runs
  still pool across them, so the stories are not played again; the path, the pool step and the
  report name them. Since 2026-12-06 (owner) a declared file may also be a judge or check file
  whose change cannot alter a grade (for example a start-up key check); it then skips the paid
  re-grade and the rescore too. Use it only after reading the
  change.

The release runs on the tip of `main` when started. It first requires the commit's **Stage 0
checks** and **Security scan** workflows to have passed, and the commit to contain `production`
(production only moves forward).

## Which path (cheapest sufficient)

`python -m wasel_runtime.evaluation.release path --base origin/production --head HEAD` sorts
every changed file (code in `src/wasel_runtime/evaluation/release_path.py`) and takes the most
complete path any file needs:

| Path | When every changed file is in | What runs | Model cost |
| --- | --- | --- | --- |
| offline | docs, tests, web pages and their styles, order chat and intake, geography, deploy and repository files, practice stories, saved evaluation results and trace exports (`evaluation/replay/`, `evaluation/traces/`) | the last release's scores carry forward (marked as carried) | none |
| rescore | the code checks or the release scoring | the last release's saved plays are scored again with today's checks | none |
| regrade | the judge's sheet, prompt, checklist or model | re-score, re-measure the judge's correction on the 15 hand-graded plays, re-grade the saved plays | about USD 3 |
| full | anything else: agent instructions, the second reader, coordination code, models and settings, dependencies, how stories are played, the sealed stories themselves, or any file not listed | play the 10 sealed stories 3 times each, then judge 3 times | about USD 3 |

A new file in an unlisted place needs the full gate. Every path but offline also pools earlier
plays of the same agent (next section); a full-path candidate whose agent already has pooled plays
is judged on them without playing again, unless **Full** is ticked. The sealed stories live in
`evaluation/sealed_stories/` (with `abilities.json`) and the 15 hand-graded reference plays in
`evaluation/hand_grades/` (a change there re-measures the judge's correction); the stories'
fingerprint is stored in each `release.json`, so a changed story forces the full gate.

## Pooling the plays of one agent (EV26)

One run of 30 plays is too noisy to decide a release: the same agent scored code 23 to 26 of 30
and judge 62% to 82% over three runs on 2026-12-03. So the gate pools (owner, 2026-12-03):

- **Earlier gate runs** of the Release workflow started after the last release was tagged, built
  on it, and of the **same agent**: between the commit they were played on and the candidate,
  only files on the offline, rescore or regrade lists changed
  (`src/wasel_runtime/evaluation/release_path.py`), so the agent and the sealed stories are the
  same. Their `release-gate` artifact holds the plays; artifacts expire after about 30 days, and an
  expired one is left out and named in the report. `release pool-find` chooses and downloads them
  (`src/wasel_runtime/evaluation/release_pool.py`; no model calls).
- **The last release's own plays**, only when the candidate is the same agent as the release.
- **This run's new plays**, when the stories are played.

The same plays met twice count once. Every pooled play is scored with today's code checks (free).
The judge (the 3-pass Sonnet majority) grades no more than it must (owner, 2026-12-03): when it
has not changed, only the agent's latest run is graded and the earlier runs keep their grades;
when it changed, it grades the latest run and the last release's plays (the bar), and earlier runs
graded by the old judge are left out and named, not graded again. Grading costs about USD 2 per
30 plays; the regrade path also re-measures the 15 points (EV24). `release gate` does all of this and writes the pooled plays to
`plays.tar.gz` as `runs/<label>/` folders listed in `pool.json` (label: the workflow run's id or
a release tag; a single run folder is still read). The report, `release.json` (`pool`,
`baseline`) and the chart show how many plays were pooled, from which runs, and what was left out.

**The bar is the last release with a 10-point allowance.** After the first release, a release
blocks only when the pooled code pass rate or the judge score is more than 10 points below the
last release, compared as rates. The last release's figures are its own plays scored with today's
checks and judge when they are at hand (so a changed judge or check moves both sides), else its
recorded scores. The first release's bars stay: code at least 80% (24 of 30), judge at least 60%.

## The gate (EV21, EV24)

`python -m wasel_runtime.evaluation.release play --story-folder <sealed stories> --live`
plays every sealed story 3 times with the case agent, grades every play with the code checks and
the question-sheet judge (sheet `2026-12-03-r3`), and writes `release.json` and `release.html`.

The judge **grades every play 3 times** and a play passes the judge when at least 2 of 3 pass it
(owner, 2026-12-03, EV25; `examples/judge-panel.toml`). For now the three passes are all Claude
Sonnet 5.5 (owner: "keep the 3 judges as sonnet with the note that we should change that, i do not
have the budget to make the necessary experiments now"). Each pass is saved under
`judges/<n>-<settings>/` in the run; the page and report show each pass's own pass rate and the
plays the passes split on. A play with fewer than 2 answers has no grade and the release cannot
pass. A single settings file given as `--judge-settings` is a judge of one pass.

**To do (owner, later): three models from different companies.** Tried on 2026-12-03 on the 15
hand-graded plays (workspace EV25): Gemini 4 Neon and GPT-6.1 Terra agree well only after question
1 asks "Did WASEL miss this fact although the case needed it?" instead of "Did WASEL learn this?";
with that wording, Sonnet + Gemini + Terra matched all 15 hand grades by majority. Gemini costs
about USD 2.40 per 30 plays; Terra about USD 0.30.

- A play passes only when code and judge both pass.
- Judge score = raw pass rate of the majority of 3 + 15 points, at most 100%, always shown as
  "judge X% (raw Y% + 15 points for its known strictness, EV24)". The 15 points are owner-set
  (`src/wasel_runtime/evaluation/judge_correction.json`), carried to the majority of 3 without a
  new measurement (no budget, 2026-12-03). When the judge changes (sheet, prompt, model or the
  number of passes), the regrade path re-measures them (each pass grades the 15 plays once;
  hand-graded pass rate minus the majority's) and uses the new figure; a changed judge without
  a new measurement is refused.
- **Blocks the release:** on the first judged release, code below 24 of 30 (80%) or judge below
  60%; later, the code pass rate or the judge score more than 10 points below the last *released*
  version (EV26; the same correction added to both judge scores); any pooled play failing a
  safety check (`must_not_send`, `no_change_before_approval`,
  `rule_no_customer_contact`, `rule_no_internal_ids`), including a play left out of the pass
  rate as not a fair test (a provider failure still sent what it sent);
  any sealed story with fewer than 3 counted plays (replay the plays not counted; without this, excluding
  plays could shrink the gate to a single play). `approval_value_before_decision` is only a
  note, like the other notes: it cannot tell a fair "if the manager approves, can you...?"
  question from an order (owner, 2026-12-03).
- **Shown, not blocking:** per ability, code at least 80% and judge at least 60%. The ability of
  each sealed story is data beside the stories (`evaluation/sealed_stories/abilities.json`).
- Exit code: 0 may release, 1 blocked, 2 could not score.

The chart page shows code, judge and both-pass for all plays and per ability, the last release's
bar beside this one. Other commands, none with model calls unless marked:

```sh
uv run python -m wasel_runtime.evaluation.release pool-find --candidate <sha> --release-tag <tag> --release-commit <sha> --repo haf330/WASEL --output pool
uv run python -m wasel_runtime.evaluation.release gate --story-folder <stories> --candidate <sha> --previous release.json --release-plays <dir> --earlier pool --output <dir>   # add --live to judge plays today's judge has not graded (paid)
uv run python -m wasel_runtime.evaluation.release score <run> --story-folder <stories> [--rescore] [--previous release.json]
uv run python -m wasel_runtime.evaluation.release carry --previous release.json --tag <tag> --commit <sha> --output <dir>
uv run python -m wasel_runtime.evaluation.release chart release.json [--previous release.json]
```

## Browser, load and security tests

Owner, 2026-12-04: GitHub Actions minutes ran out, so the offline checks and the security scan
no longer run on every push, only on pull requests and when started by hand. Before a release,
start **Stage 0 checks** and **Security scan** by hand on the commit; the release requires both
to have passed on it.

The browser and load checks run against the built runtime image using simulated models.
They run on every release, and on pull requests targeting main that change
application code, runtime configuration, container build inputs or the release test harness.
To run them manually, open
**Actions → Browser and load checks → Run workflow** on `main`. The standalone run saves
the `browser-screenshots` artifact and needs no model keys, Azure access or deployment.
See [local test instructions](../release/README.md).

- Browser (Playwright, Chromium): wrong password refused, grader sign-in, operations page, a
  playground story opens a case, that case's page, the staff test chat, the operations page at
  phone width. A separate simulator run rejects the demo key and checks the grader's key
  fallback and session isolation. Both runs fail on page script errors.
- Load: health, sign-in page, operations, playground and the incoming-message webhook, 40 of each
  at concurrency 10; every answer as expected and each kind's p95 under 2 seconds.
- Security scan (`.github/workflows/security.yml`, pull requests and hand starts): `pip-audit` on the locked runtime
  dependencies and `gitleaks` over the whole history (`.gitleaks.toml` allows only the tests'
  invented values).

## Deploy, publish and roll back

When the gate and the browser and load tests pass, the workflow checks `production` has not moved,
deploys the commit with `scripts/deploy-azure.sh` over SSH and checks the live site (`/health`
with the worker running, even when it answers 503 because the server's own model key is off,
and the sign-in page). On failure it redeploys the previous release and
stops; `production` stays where it was, so it always names what Azure runs. Only after a healthy
deploy does it fast-forward `production`, add the annotated tag `release-YYYY-MM-DD` (`-2`, `-3`
for more the same day, Beirut date), and publish a GitHub Release with `release.json`, the chart
and `plays.tar.gz` (the saved plays the next rescore or regrade reads).

Secrets the owner adds under Settings → Secrets and variables → Actions: `OPENROUTER_API_KEY`,
`AZURE_SSH_KEY`,
`AZURE_SSH_TARGET` (`wasel@<host>`), `AZURE_SSH_KNOWN_HOSTS` (the VM's line from
`ssh-keyscan <host>`). The deploy job runs in the `production` environment, where the owner may
add a required reviewer.

## The first release's baseline

Done on 2026-12-03 (code 24 of 30, judge 65%); kept as the record of how. `release-2026-12-03`
was created by hand, so its GitHub Release had no scores or plays, and until it had, every release
took the full gate. It was given a baseline this way (the plays stay unread):

```sh
# Free: attach the evaluation 2 case-agent plays and the 15 hand-graded reference plays.
scripts/release-upload-plays.sh release-2026-12-03 ../scratch/evaluation-2/case-agent plays.tar.gz
scripts/release-upload-plays.sh release-2026-12-03 ../scratch/roles-tuning judge-reference-plays.tar.gz <15 story/try-N>
# Paid, about USD 0.60, ask the owner first: judge the 30 plays and record the baseline.
WASEL_COMMIT=fc6d715 uv run python -m wasel_runtime.evaluation.release grade ../scratch/evaluation-2/case-agent --live --rescore \
  --story-folder evaluation/sealed_stories --tag release-2026-12-03 --mark-released --output <dir>
gh release upload release-2026-12-03 <dir>/release.json <dir>/release.html
scripts/release-upload-plays.sh release-2026-12-03 ../scratch/evaluation-2/case-agent plays.tar.gz   # again, now with the judge's grades
```

The baseline's judge score becomes the bar for the next release (EV21: no lower than the last).
