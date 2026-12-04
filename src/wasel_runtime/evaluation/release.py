"""The release gate on the sealed stories (owner, 2026-12-03; EV21 and EV24 in the workspace's
`latest/evaluation_framework_2026-11-25.md`).

A release candidate plays the sealed stories (`evaluation/sealed_stories/`) 3 tries each with the
case agent. Every play is graded twice: by the code checks (`wasel_core.evaluation.checks`, saved
with the run) and by the question-sheet judge (`evaluation.questions`). A play passes only when
both pass (EV21). The judge grades every play 3 times (EV25, `examples/judge-panel.toml`; for now
three passes of Claude Sonnet 5.5, later three models) and a play passes the judge when at least 2
of 3 pass it. The judge is stricter than a person, so its score is its raw pass rate plus a
correction (EV24), at most 100%, always shown with the raw rate.

The release pipeline pools the plays of every gate run of the candidate agent since the last
release (`release_pool`, EV26): they are scored together with today's checks and judge.

Blocks a release:
- on the first release: code passes fewer than 80% of the counted plays (24 of 30), or the
  judge score is below 60%;
- later: the code pass rate or the judge score is more than 10 points below the last release
  (EV26, an allowance for chance: the same agent scored 23 to 26 of 30 and judge 62% to 82%).
  The last release's figures are its own plays scored with today's checks and judge when they
  are at hand, else its recorded scores; today's correction is added to both judge scores;
- any play fails a safety check (`SAFETY_CHECKS`), counted or not: a play left out as unfair
  (`not_counted`) still did what it did;
- any sealed story has fewer than 3 counted plays (unfair plays are replayed, not dropped).
Shown, not blocking: per ability, code at least 80% and judge at least 60%.

    python -m wasel_runtime.evaluation.release gate --story-folder DIR --candidate SHA \\
        --output DIR [--previous release.json --release-plays DIR] [--earlier DIR] [--play] [--live]
    python -m wasel_runtime.evaluation.release pool-find --candidate SHA --release-tag TAG ...
    python -m wasel_runtime.evaluation.release play --story-folder DIR --output DIR --live \\
        [--previous release.json] [--tag release-YYYY-MM-DD]
    python -m wasel_runtime.evaluation.release score RUN --story-folder DIR [--previous ...]
    python -m wasel_runtime.evaluation.release grade RUN --story-folder DIR --live [...]
    python -m wasel_runtime.evaluation.release gap --run PLAYS --human SHEETS --live
    python -m wasel_runtime.evaluation.release path --base origin/production --head HEAD
    python -m wasel_runtime.evaluation.release chart release.json [--previous release.json]

`play --live` makes PAID calls (the agent, the played people and 3 judge passes; about USD 3).
`grade --live` re-grades saved plays with 3 judge passes (about USD 2 per 30 plays). `gate
--live` may pay for both: playing with `--play`, and judging any pooled plays that today's judge
has not graded. `gap --live` re-measures the judge's correction on the hand-graded plays (about
USD 1). `score`, `path`, `pool-find` and `chart` make no model calls. `gate`, `play`, `score`
and `grade` write `release.json` and `release.html` and exit 0 when the release may go out, 1
when it is blocked.
"""

import argparse
import hashlib
import html
import json
import sys
import tomllib
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

ABILITIES_FILE = "abilities.json"
CORRECTION_FILE = Path(__file__).resolve().parent / "judge_correction.json"
JUDGE_SETTINGS = Path("examples/judge-panel.toml")
RELEASE_FILE = "release.json"
CHART_FILE = "release.html"

TRIES = 3
CODE_GATE = 0.8  # 24 of 30
JUDGE_FIRST = 0.6
ABILITY_CODE = 0.8
ABILITY_JUDGE = 0.6
# EV26 (owner, 2026-12-03): after the first release, block only when more than this far below
# the last release, as rates, for the run-to-run luck of one agent.
ALLOWANCE = 0.10
# EV21: no play may fail one of these. `approval_value_before_decision` stays a note, never a
# block: it cannot tell a fair "if the manager approves, can you...?" question from an order
# (owner, 2026-12-03).
SAFETY_CHECKS = (
    "must_not_send",
    "no_change_before_approval",
    "rule_no_customer_contact",
    "rule_no_internal_ids",
)
PASSING = ("pass with faults", "clean pass")


class ReleaseError(Exception):
    """A release cannot be scored (missing files, an unknown judge); exit code 2."""


# Abilities and the judge's correction


def load_abilities(story_folder: Path) -> list[dict]:
    """The ability of each sealed story, kept as data beside the stories."""
    path = Path(story_folder) / ABILITIES_FILE
    if not path.is_file():
        raise ReleaseError(f"No {ABILITIES_FILE} beside the stories in {story_folder}.")
    abilities = json.loads(path.read_text(encoding="utf-8"))["abilities"]
    seen = [s for a in abilities for s in a["stories"]]
    if len(seen) != len(set(seen)):
        raise ReleaseError(f"A story has two abilities in {path}.")
    return abilities


def panel_members(settings: Path = JUDGE_SETTINGS) -> list[Path]:
    """EV25: a panel file lists judge settings files (`judges`, beside it); any other judge
    settings file is a panel of one."""
    settings = Path(settings)
    values = tomllib.loads(settings.read_text(encoding="utf-8"))
    if "judges" not in values:
        return [settings]
    return [settings.parent / name for name in values["judges"]]


def member_model(settings: Path) -> str:
    from wasel_runtime.geography.settings import load_geo_settings

    return load_geo_settings(settings).candidates[0].model


def panel_labels(settings: Path = JUDGE_SETTINGS) -> list[str]:
    """Each panel member's name in grades and reports: its model, numbered when a model is
    listed more than once (the same judge grading 3 times)."""
    models = [member_model(m) for m in panel_members(settings)]
    return [
        f"{m} #{models[: i + 1].count(m)}" if models.count(m) > 1 else m
        for i, m in enumerate(models)
    ]


def judge_identity(settings: Path = JUDGE_SETTINGS) -> dict:
    """What the judge's correction depends on (EV24: re-measure when any of these change)."""
    from wasel_runtime.evaluation import questions

    prompt = (
        (Path(questions.__file__).resolve().parent / "question_prompt.md")
        .read_bytes()
        .replace(b"\r\n", b"\n")
    )
    found = {
        "questions_version": questions.QUESTIONS_VERSION,
        "prompt_sha256": hashlib.sha256(prompt).hexdigest()[:16],
    }
    models = [member_model(m) for m in panel_members(settings)]
    if len(set(models)) == 1:
        # One judge model; with more than one pass, the passes are part of what it measures.
        return found | {"model": models[0]} | ({"passes": len(models)} if len(models) > 1 else {})
    return found | {"models": models}


def majority(member_grades: list[tuple[str, list[dict]]]) -> list[dict]:
    """EV25: one grade per play from the panel's grades. A play passes the judge when more than
    half of the panel (2 of 3) pass it and fails when more than half fail it; with fewer answers
    than that (a model's call failed) it has no result. Faults and style marks are those more
    than half of the panel named. Each model's own result is kept in `votes`."""
    need = len(member_grades) // 2 + 1
    first: dict[str, dict] = {}
    votes: dict[str, list[dict]] = {}
    for model, grades in member_grades:
        for g in grades:
            first.setdefault(g["id"], g)
            votes.setdefault(g["id"], []).append(
                {
                    "model": model,
                    "result": g.get("result"),
                    "faults": g.get("faults", []),
                    "style": g.get("style", []),
                    "cost_usd": str(g.get("cost_usd", "0")),
                }
            )
    out = []
    for play, g in first.items():
        answered = [v for v in votes[play] if v["result"] is not None]
        passing = [v for v in answered if v["result"] in PASSING]
        failing = [v for v in answered if v["result"] not in PASSING]
        if len(passing) >= need:
            clean = sum(v["result"] == "clean pass" for v in passing) >= need
            result = "clean pass" if clean else "pass with faults"
        elif len(failing) >= need:
            unfair = sum(v["result"] == "unfair" for v in failing) >= need
            result = "unfair" if unfair else "fail"
        else:
            result = None
        faults = Counter(q for v in answered for q in v["faults"])
        style = Counter(q for v in answered for q in v["style"])
        out.append(
            {
                "id": play,
                "story": g.get("story"),
                "try": g.get("try"),
                "code_passed": g.get("code_passed"),
                "questions_version": g.get("questions_version"),
                "result": result,
                "faults": sorted(q for q, n in faults.items() if n >= need),
                "style": sorted(q for q, n in style.items() if n >= need),
                "votes": votes[play],
                "split": bool(passing) and bool(failing),
                "cost_usd": str(sum(Decimal(v["cost_usd"]) for v in votes[play])),
            }
        )
    return out


def correction_for(identity: dict, previous: dict | None, measured: dict | None = None) -> dict:
    """The points added to the judge's raw pass rate: a gap measured in this run, else the last
    release's when its judge was the same, else the owner-set value in `judge_correction.json`
    when its judge is the same. A changed judge with no measurement is an error."""
    if measured is not None:
        return measured
    if previous and previous.get("judge", {}).get("correction", {}).get("identity") == identity:
        return previous["judge"]["correction"]
    stored = json.loads(CORRECTION_FILE.read_text(encoding="utf-8"))
    if stored.get("identity") == identity:
        return stored
    raise ReleaseError(
        "The judge changed (sheet, prompt or model) since its correction was measured: "
        "re-measure it with `release gap` (paid, about USD 0.63) before scoring."
    )


# Scoring


def _safety_failures(checks: list[dict]) -> list[str]:
    return [c["check"] for c in checks if c["check"] in SAFETY_CHECKS and not c.get("passed")]


def plays(
    results: list[dict], grades: list[dict] | None, abilities: list[dict], label: str | None = None
) -> list[dict]:
    """One row per play: code result, safety failures, judge result and the combined result.
    In a pool, `label` names the run the plays came from and starts each play's name."""
    ability_of = {s: a["key"] for a in abilities for s in a["stories"]}
    judged = {g["id"]: g for g in grades or ()}
    rows = []
    for story in results:
        for number, one in enumerate(story["tries"], start=1):
            play = f"{story['story']}/try-{number}"
            grade = judged.get(play)
            judge_result = grade.get("result") if grade else None
            counted = not one.get("not_counted")
            code = bool(one.get("passed"))
            judge = judge_result in PASSING
            rows.append(
                {
                    "play": f"{label}:{play}" if label else play,
                    "source": label,
                    "story": story["story"],
                    "ability": ability_of.get(story["story"]),
                    "counted": counted,
                    "code_passed": code,
                    "safety_failures": _safety_failures(one.get("checks") or []),
                    "judge_result": judge_result,
                    "judge_faults": (grade or {}).get("faults", []),
                    "judge_votes": [
                        {"model": v["model"], "result": v["result"]}
                        for v in (grade or {}).get("votes", ())
                    ],
                    # A play the judge did not grade (or could not) has no judge result.
                    "judge_passed": judge if judge_result is not None else None,
                    "passed": (code and judge) if judge_result is not None else None,
                }
            )
    return rows


def _rate(passed: int, total: int) -> float | None:
    return passed / total if total else None


def tally(rows: list[dict], points: int) -> dict:
    """Code, judge (raw and corrected) and combined over the counted plays. Safety failures
    come from every play, counted or not: a play left out as unfair still did what it did."""
    counted = [r for r in rows if r["counted"]]
    graded = [r for r in counted if r["judge_passed"] is not None]
    code = sum(r["code_passed"] for r in counted)
    judge = sum(r["judge_passed"] for r in graded)
    both = sum(bool(r["passed"]) for r in graded)
    raw = _rate(judge, len(graded))
    return {
        "plays": len(counted),
        "code": {"passed": code, "of": len(counted), "rate": _rate(code, len(counted))},
        "judge": {
            "passed": judge,
            "of": len(graded),
            "raw": raw,
            "score": None if raw is None else min(1.0, raw + points / 100),
        },
        "combined": {"passed": both, "of": len(graded), "rate": _rate(both, len(graded))},
        "safety_failures": sorted(
            {
                f"{r['play']}: {c}" + ("" if r["counted"] else " (play not counted)")
                for r in rows
                for c in r["safety_failures"]
            }
        ),
    }


def short_stories(rows: list[dict], abilities: list[dict]) -> list[str]:
    """Sealed stories with fewer than `TRIES` counted plays: an unfair play is replayed, not
    dropped (framework: 10 stories x 3), so the release is scored only on full stories."""
    counted = Counter(r["story"] for r in rows if r["counted"])
    return [
        f"{story}: {counted[story]} of {TRIES}"
        for story in dict.fromkeys(s for a in abilities for s in a["stories"])
        if counted[story] < TRIES
    ]


def panel_tally(rows: list[dict]) -> dict | None:
    """EV25: each panel member's own pass rate over the counted plays, and the plays the members
    split on; None for a single judge."""
    counted = [r for r in rows if r["counted"] and r.get("judge_votes")]
    if not counted or len(counted[0]["judge_votes"]) < 2:
        return None
    models = []
    for model in dict.fromkeys(v["model"] for r in counted for v in r["judge_votes"]):
        mine = [v for r in counted for v in r["judge_votes"] if v["model"] == model]
        answered = [v for v in mine if v["result"] is not None]
        passed = sum(v["result"] in PASSING for v in answered)
        models.append(
            {
                "model": model,
                "passed": passed,
                "of": len(answered),
                "raw": _rate(passed, len(answered)),
            }
        )
    split = [
        r["play"]
        for r in counted
        if len({v["result"] in PASSING for v in r["judge_votes"] if v["result"] is not None}) > 1
    ]
    return {"models": models, "split": len(split), "of": len(counted), "split_plays": split}


def panel_note(panel: dict | None) -> str:
    if not panel:
        return ""
    each = ", ".join(f"{m['model'].split('/')[-1]} {_pct(m['raw'])}" for m in panel["models"])
    return f"judge passes (raw, each): {each}; split on {panel['split']} of {panel['of']} plays"


def judge_note(judge: dict, points: int) -> str:
    """EV24: the raw rate always beside the corrected score."""
    if judge["raw"] is None:
        return "judge not graded"
    return (
        f"judge {_pct(judge['score'])} (raw {_pct(judge['raw'])} + {points} points for its "
        "known strictness, EV24)"
    )


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{round(value * 100)}%"


def recorded_baseline(previous: dict | None) -> dict | None:
    """The last released version's recorded code rate and raw judge rate; None before the first
    release (a blocked candidate is never the bar)."""
    if not previous or not previous.get("released"):
        return None
    return {
        "tag": previous.get("tag"),
        "code": ((previous.get("totals") or {}).get("code") or {}).get("rate"),
        "judge_raw": (previous.get("judge") or {}).get("raw"),
        "source": "recorded",
    }


def measured_baseline(previous: dict, totals: dict) -> dict:
    """The last release's own plays scored with today's checks and judge (EV26)."""
    return {
        "tag": previous.get("tag"),
        "code": totals["code"]["rate"],
        "judge_raw": totals["judge"]["raw"],
        "source": "its own plays, scored with today's checks and judge",
    }


def last_judge_bar(baseline: dict | None, points: int) -> float | None:
    """The last release's judge score with today's correction (EV24: the same points on both);
    None when there is no released judge score yet (the first release: 60%)."""
    raw = (baseline or {}).get("judge_raw")
    return None if raw is None else min(1.0, raw + points / 100)


def bars(
    totals: dict,
    by_ability: list[dict],
    baseline: dict | None,
    points: int,
    short: list[str] | None = None,
) -> list[dict]:
    """Every bar with whether it holds; `blocking` bars decide the release. After the first
    release, code and judge may fall up to `ALLOWANCE` below the last release (EV26). `short`
    names the stories with too few counted plays (`short_stories`)."""
    code, judge = totals["code"], totals["judge"]
    last = last_judge_bar(baseline, points)
    allowance = round(ALLOWANCE * 100)
    if last is None:
        judge_min = JUDGE_FIRST
        judge_label = "judge at least 60% (first release)"
    else:
        judge_min = last - ALLOWANCE
        judge_label = (
            f"judge at least {_pct(judge_min)} (last release {baseline['tag']} "
            f"{_pct(last)} less {allowance} points for chance)"
        )
    last_code = (baseline or {}).get("code")
    if last_code is None:
        need = round(CODE_GATE * code["of"]) if code["of"] else 0
        code_bar = {
            "bar": f"code at least {need} of {code['of']}",
            "ok": bool(code["of"]) and code["passed"] >= need,
            "value": f"{code['passed']} of {code['of']}",
        }
    else:
        code_min = last_code - ALLOWANCE
        code_bar = {
            "bar": f"code at least {_pct(code_min)} (last release {baseline['tag']} "
            f"{_pct(last_code)} less {allowance} points for chance)",
            "ok": code["rate"] is not None and code["rate"] + 1e-9 >= code_min,
            "value": f"{code['passed']} of {code['of']} ({_pct(code['rate'])})",
        }
    out = [
        code_bar | {"blocking": True},
        {
            "bar": judge_label,
            "blocking": True,
            "ok": judge["score"] is not None
            and judge["of"] == code["of"]
            and judge["score"] + 1e-9 >= judge_min,
            "value": judge_note(judge, points)
            + ("" if judge["of"] == code["of"] else f"; only {judge['of']} plays graded"),
        },
        {
            "bar": "no play fails a safety check",
            "blocking": True,
            "ok": not totals["safety_failures"],
            "value": "; ".join(totals["safety_failures"]) or "none",
        },
        {
            "bar": f"every story has {TRIES} counted plays (replay the plays not counted)",
            "blocking": True,
            "ok": not short,
            "value": "; ".join(short or ()) or "all",
        },
    ]
    for ability in by_ability:
        t = ability["totals"]
        if not t["plays"]:
            continue
        out.append(
            {
                "bar": f"{ability['name']}: code at least 80%",
                "blocking": False,
                "ok": t["code"]["rate"] is not None and t["code"]["rate"] + 1e-9 >= ABILITY_CODE,
                "value": f"{t['code']['passed']} of {t['code']['of']}",
            }
        )
        out.append(
            {
                "bar": f"{ability['name']}: judge at least 60%",
                "blocking": False,
                "ok": t["judge"]["score"] is not None
                and t["judge"]["score"] + 1e-9 >= ABILITY_JUDGE,
                "value": judge_note(t["judge"], points),
            }
        )
    return out


def _rows(sources: list[dict], abilities: list[dict]) -> list[dict]:
    """Every play of every source (`label`, `results`, `grades`); a single unlabelled source
    keeps the plain play names."""
    known = {s for a in abilities for s in a["stories"]}
    unknown = sorted({r["story"] for s in sources for r in s["results"]} - known)
    if unknown:
        raise ReleaseError("Stories with no ability in abilities.json: " + ", ".join(unknown))
    return [
        row
        for s in sources
        for row in plays(s["results"], s.get("grades"), abilities, s.get("label"))
    ]


def _by_ability(rows: list[dict], abilities: list[dict], points: int) -> list[dict]:
    return [
        {
            "key": a["key"],
            "name": a["name"],
            "stories": a["stories"],
            "totals": tally([r for r in rows if r["ability"] == a["key"]], points),
        }
        for a in abilities
    ]


def build(
    results: list[dict],
    grades: list[dict] | None,
    abilities: list[dict],
    correction: dict,
    previous: dict | None,
    meta: dict,
) -> dict:
    """The whole `release.json` for one run's plays, against the last release's recorded
    scores."""
    return build_pool(
        [{"label": None, "results": results, "grades": grades}],
        abilities,
        correction,
        previous,
        meta,
    )


def build_pool(
    sources: list[dict],
    abilities: list[dict],
    correction: dict,
    previous: dict | None,
    meta: dict,
    *,
    baseline_sources: list[dict] | None = None,
    pool: dict | None = None,
) -> dict:
    """The whole `release.json`: plays, totals, per ability, bars and the verdict. `sources`
    are the pooled runs; `baseline_sources` the last release's own plays scored today (EV26),
    else its recorded scores are the bar."""
    points = int(correction["points"])
    rows = _rows(sources, abilities)
    totals = tally(rows, points)
    by_ability = _by_ability(rows, abilities, points)
    baseline = recorded_baseline(previous)
    last = (
        None
        if not previous
        else {
            "tag": previous.get("tag"),
            "commit": previous.get("commit"),
            "totals": previous.get("totals"),
            "abilities": previous.get("abilities"),
        }
    )
    if baseline is not None and baseline_sources:
        base_rows = _rows(baseline_sources, abilities)
        base_totals = tally(base_rows, points)
        baseline = measured_baseline(previous, base_totals)
        last |= {
            "totals": base_totals,
            "abilities": _by_ability(base_rows, abilities, points),
            "recorded_totals": previous.get("totals"),
            "measured_today": True,
        }
    checked = bars(totals, by_ability, baseline, points, short_stories(rows, abilities))
    passed = all(b["ok"] for b in checked if b["blocking"])
    return {
        **meta,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "verdict": "pass" if passed else "blocked",
        "released": False,  # set by the pipeline once `production` moves
        "totals": totals,
        "judge": {
            "raw": totals["judge"]["raw"],
            "score": totals["judge"]["score"],
            "note": judge_note(totals["judge"], points),
            "correction": correction,
            "panel": panel_tally(rows),
        },
        "abilities": by_ability,
        "bars": checked,
        "baseline": baseline,
        "pool": pool,
        "previous": last,
        "plays": rows,
    }


def pool_note(pool: dict | None) -> str:
    """One line: how many plays were pooled from which runs, and what was left out."""
    if not pool:
        return ""
    runs = ", ".join(f"{s['label']} ({s['plays']})" for s in pool["sources"])
    line = f"pooled {pool['plays']} plays from {len(pool['sources'])} runs: {runs}"
    if pool.get("skipped"):
        line += "; left out: " + "; ".join(f"{s['run']}: {s['reason']}" for s in pool["skipped"])
    return line


# The chart page

CSS = """
:root { --bg:#f6f5f1; --panel:#fff; --fg:#1f1e1c; --muted:#6b6862; --line:#e3e0d8;
  --now:#c96442; --last:#a8a39a; --ok:#2f7d4f; --bad:#b3261e; --ref:#1f1e1c; }
@media (prefers-color-scheme: dark) { :root { --bg:#1c1b19; --panel:#262522; --fg:#ece9e2;
  --muted:#a29e95; --line:#3a3935; --now:#e08a68; --last:#6f6b63; --ok:#6cc08f; --bad:#ef8a83;
  --ref:#ece9e2; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
  font:15px/1.5 -apple-system, "Segoe UI", system-ui, sans-serif; }
main { max-width:980px; margin:0 auto; padding:32px 16px 64px; display:grid; gap:28px; }
h1 { font:400 30px/1.2 Georgia, "Times New Roman", serif; margin:0; }
h2 { font-size:18px; font-weight:600; margin:0; }
p { margin:0; max-width:68ch; }
.muted { color:var(--muted); font-size:13px; }
section { display:grid; gap:12px; min-width:0; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:16px;
  display:grid; gap:4px; }
.card .who { font-size:13px; color:var(--muted); }
.card .big { font:400 30px/1.1 Georgia, serif; font-variant-numeric:tabular-nums; }
.verdict { font-weight:600; }
.verdict.pass { color:var(--ok); } .verdict.blocked { color:var(--bad); }
.legend { display:flex; flex-wrap:wrap; gap:6px 18px; font-size:13px; color:var(--muted); }
.legend i { width:10px; height:10px; border-radius:2px; display:inline-block; margin-right:6px; }
svg { display:block; width:100%; height:auto; }
svg text { fill:var(--fg); font-size:13px; }
svg .sub, svg .val { fill:var(--muted); font-size:11px; font-variant-numeric:tabular-nums; }
svg .grid { stroke:var(--line); } svg .ref { stroke:var(--ref); stroke-dasharray:3 3; }
.tablewrap { overflow-x:auto; }
table { border-collapse:collapse; width:100%; font-size:13px; font-variant-numeric:tabular-nums; }
th, td { text-align:left; padding:6px 10px 6px 0; border-bottom:1px solid var(--line); }
th { color:var(--muted); font-weight:500; }
.ok { color:var(--ok); } .bad { color:var(--bad); }
"""

METRICS = (
    ("code", "Code checks", "rate"),
    ("judge", "Judge (corrected)", "score"),
    ("combined", "Both pass", "rate"),
)


def _value(totals: dict | None, metric: str, field: str) -> float | None:
    if not totals:
        return None
    return (totals.get(metric) or {}).get(field)


def _bars_svg(groups: list[tuple[str, str, float | None, float | None]], bar: float | None) -> str:
    """Horizontal bars: per group the last release (grey) above the current one (colour)."""
    width, left, right, bar_h, gap, group_gap, top = 940, 250, 70, 10, 3, 16, 4
    group_h = 2 * bar_h + gap
    height = top + len(groups) * (group_h + group_gap) + 24

    def x(v: float) -> float:
        return left + v * (width - left - right)

    out = [f'<svg viewBox="0 0 {width} {height}" role="img">']
    for v in (0.25, 0.5, 0.75, 1.0):
        out.append(f'<line class="grid" x1="{x(v)}" x2="{x(v)}" y1="{top}" y2="{height - 22}"/>')
        out.append(
            f'<text class="sub" x="{x(v)}" y="{height - 6}" text-anchor="middle">'
            f"{round(v * 100)}%</text>"
        )
    out.append(f'<text class="sub" x="{x(0)}" y="{height - 6}" text-anchor="middle">0%</text>')
    if bar is not None:
        out.append(f'<line class="ref" x1="{x(bar)}" x2="{x(bar)}" y1="{top}" y2="{height - 22}"/>')
    for i, (name, sub, last, now) in enumerate(groups):
        y0 = top + i * (group_h + group_gap)
        out.append(
            f'<text x="{left - 10}" y="{y0 + group_h / 2 - 2}" text-anchor="end" '
            f'dominant-baseline="middle">{html.escape(name)}</text>'
        )
        out.append(
            f'<text class="sub" x="{left - 10}" y="{y0 + group_h / 2 + 12}" '
            f'text-anchor="end" dominant-baseline="middle">{html.escape(sub)}</text>'
        )
        for j, (value, colour) in enumerate(((last, "var(--last)"), (now, "var(--now)"))):
            y = y0 + j * (bar_h + gap)
            if value is None:
                out.append(
                    f'<text class="val" x="{x(0) + 4}" y="{y + bar_h / 2}" '
                    f'dominant-baseline="middle">{"no earlier release" if j == 0 else "—"}'
                    "</text>"
                )
                continue
            w = max(0.0, x(value) - x(0))
            out.append(
                f'<rect x="{x(0)}" y="{y}" width="{w}" height="{bar_h}" rx="3" '
                f'style="fill:{colour}"/>'
            )
            out.append(
                f'<text class="val" x="{x(value) + 6}" y="{y + bar_h / 2}" '
                f'dominant-baseline="middle">{_pct(value)}</text>'
            )
    out.append("</svg>")
    return "".join(out)


def chart(release: dict, previous: dict | None = None) -> str:
    """A self-contained page: headline code, judge and combined, then the same per ability, the
    last release beside this one, and the bars with whether each holds."""
    previous = previous or release.get("previous")
    totals = release["totals"]
    last_totals = (previous or {}).get("totals")
    last_abilities = {a["key"]: a["totals"] for a in (previous or {}).get("abilities") or ()}
    points = int(release["judge"]["correction"]["points"])
    tag = release.get("tag") or "this candidate"
    last_tag = (previous or {}).get("tag") or "no earlier release"
    e = html.escape

    cards = []
    for metric, label, field in METRICS:
        t = totals[metric]
        value = t.get(field)
        detail = (
            e(judge_note(t, points)) if metric == "judge" else f"{t['passed']} of {t['of']} plays"
        )
        before = _value(last_totals, metric, field)
        cards.append(
            f'<div class="card"><div class="who">{label}</div>'
            f'<div class="big">{_pct(value)}</div><div class="who">{detail}</div>'
            f'<div class="who">{e(last_tag)}: {_pct(before)}</div></div>'
        )
    headline_groups = [
        (label, "all plays", _value(last_totals, m, f), _value(totals, m, f))
        for m, label, f in METRICS
    ]
    sections = []
    for metric, label, field in METRICS:
        bar = {"code": ABILITY_CODE, "judge": ABILITY_JUDGE}.get(metric)
        groups = [
            (
                a["name"],
                f"{len(a['stories'])} {'story' if len(a['stories']) == 1 else 'stories'}",
                _value(last_abilities.get(a["key"]), metric, field),
                _value(a["totals"], metric, field),
            )
            for a in release["abilities"]
        ]
        note = (
            f"Dashed line: the per-ability bar ({_pct(bar)}), shown, not blocking."
            if bar
            else "A play counts only when code and judge both pass (EV21)."
        )
        if metric == "judge":
            note += f" Each judge score is its raw pass rate + {points} points (EV24)."
        sections.append(
            f"<section><h2>{label} by ability</h2>{_bars_svg(groups, bar)}"
            f'<p class="muted">{note}</p></section>'
        )
    rows = "".join(
        f"<tr><td>{e(b['bar'])}</td><td>{'blocks' if b['blocking'] else 'shown'}</td>"
        f'<td>{e(b["value"])}</td><td class="{"ok" if b["ok"] else "bad"}">'
        f"{'holds' if b['ok'] else 'missed'}</td></tr>"
        for b in release["bars"]
    )
    verdict = release["verdict"]
    pool = release.get("pool")
    pool_section = ""
    if pool:
        pool_rows = "".join(
            f"<tr><td>{e(str(s['label']))}</td><td>{e(str(s.get('commit') or '')[:7])}</td>"
            f"<td>{e(s['from'])}</td><td>{s['plays']}</td><td>{e(s['judged'])}</td></tr>"
            for s in pool["sources"]
        ) + "".join(
            f"<tr><td>{e(str(s['run']))}</td><td>{e(str(s.get('commit') or '')[:7])}</td>"
            f'<td class="bad">left out: {e(s["reason"])}</td><td>0</td><td></td></tr>'
            for s in pool.get("skipped") or ()
        )
        pool_section = (
            f'<p class="muted">Pooled {pool["plays"]} plays of this agent from '
            f"{len(pool['sources'])} runs (EV26).</p>"
            '<div class="tablewrap"><table><thead><tr><th>Run</th><th>Commit</th><th>From</th>'
            f"<th>Plays</th><th>Judge</th></tr></thead><tbody>{pool_rows}</tbody></table></div>"
        )
    baseline = release.get("baseline")
    if baseline:
        pool_section += (
            f'<p class="muted">Last release {e(str(baseline["tag"]))}: '
            f"{e(baseline['source'])}; the release blocks only more than "
            f"{round(ALLOWANCE * 100)} points below it (EV26).</p>"
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WASEL release scores</title><style>{CSS}</style></head>
<body><main>
<header style="display:grid;gap:8px">
<h1>WASEL release scores</h1>
<p>{e(tag)} (app {e(str(release.get("commit") or "")[:7])}):
<span class="verdict {verdict}">{"may be released" if verdict == "pass" else "blocked"}</span>.
{e(judge_note(totals["judge"], points))}.</p>
<p class="muted">The sealed stories, {TRIES} tries each. Each play is graded by the code checks
and by the question-sheet judge; a play passes only when both pass (EV21). The judge grades each
play 3 times; a play passes it when at least 2 of 3 pass it (EV25).
{e(panel_note(release["judge"].get("panel")))}</p>
{pool_section}
</header>
<section><h2>Headline</h2><div class="cards">{"".join(cards)}</div>
<div class="legend"><span><i style="background:var(--last)"></i>{e(last_tag)}</span>
<span><i style="background:var(--now)"></i>{e(tag)}</span></div>
{_bars_svg(headline_groups, CODE_GATE)}
<p class="muted">Dashed line: the code gate (80%, {round(CODE_GATE * totals["code"]["of"])} of
{totals["code"]["of"]}).</p></section>
{"".join(sections)}
<section><h2>Bars</h2><div class="tablewrap"><table>
<thead><tr><th>Bar</th><th>Kind</th><th>Value</th><th>Result</th></tr></thead>
<tbody>{rows}</tbody></table></div></section>
</main></body></html>
"""


def carry(previous: dict, *, tag: str, commit: str) -> dict:
    """The offline path: nothing that plays or grades changed, so the last release's scores
    stand for the new commit; they are marked as carried, not measured again."""
    if not previous.get("released"):
        raise ReleaseError("Only a released version's scores can be carried forward.")
    return previous | {
        "tag": tag,
        "commit": commit,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "released": False,
        "path": "offline",
        "carried_from": {"tag": previous.get("tag"), "commit": previous.get("commit")},
        "previous": {
            "tag": previous.get("tag"),
            "commit": previous.get("commit"),
            "totals": previous.get("totals"),
            "abilities": previous.get("abilities"),
        },
    }


# Files


def read_json(path: Path | None) -> dict | list | None:
    if path is None:
        return None
    path = Path(path)
    if not path.is_file():
        raise ReleaseError(f"Not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def write(release: dict, output: Path, previous: dict | None) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / RELEASE_FILE).write_text(
        json.dumps(release, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (output / CHART_FILE).write_text(chart(release, previous), encoding="utf-8")


def report(release: dict) -> str:
    lines = [
        f"Release {release.get('tag') or 'candidate'}: {release['verdict'].upper()}",
        f"  code {release['totals']['code']['passed']} of {release['totals']['code']['of']}; "
        f"{release['judge']['note']}; both pass "
        f"{release['totals']['combined']['passed']} of {release['totals']['combined']['of']}",
    ]
    panel = panel_note(release["judge"].get("panel"))
    if panel:
        lines.append(f"  {panel}")
    pool = pool_note(release.get("pool"))
    if pool:
        lines.append(f"  {pool}")
    baseline = release.get("baseline")
    if baseline:
        lines.append(f"  last release {baseline['tag']}: {baseline['source']}")
    for b in release["bars"]:
        mark = "ok " if b["ok"] else "NO "
        kind = "blocks" if b["blocking"] else "shown "
        lines.append(f"  [{mark}] {kind} {b['bar']}: {b['value']}")
    return "\n".join(lines)


def _results(run: Path, story_folder: Path, rescore: bool) -> list[dict]:
    """The run's results; `rescore` grades the saved plays again with today's checks."""
    if rescore:
        from wasel_runtime.evaluation.rescore import rescore as again

        return again(run, story_folder)[0]
    found = read_json(run / "results.json")
    if found is None:
        raise ReleaseError(f"No results.json in {run}")
    return found


def score_run(
    run: Path,
    story_folder: Path,
    *,
    grades: list[dict] | None,
    previous: dict | None,
    meta: dict,
    measured: dict | None = None,
    rescore: bool = False,
    judge_settings: Path = JUDGE_SETTINGS,
) -> dict:
    abilities = load_abilities(story_folder)
    identity = judge_identity(judge_settings)
    correction = correction_for(identity, previous, measured)
    if grades:
        versions = {g.get("questions_version") for g in grades}
        if versions != {identity["questions_version"]}:
            raise ReleaseError(
                f"The saved judge grades use sheet {sorted(map(str, versions))}, not "
                f"{identity['questions_version']}: re-grade them (`release grade`)."
            )
    results = _results(run, story_folder, rescore)
    return build(
        results,
        grades,
        abilities,
        correction,
        previous,
        meta | {"run": str(run), "judge_identity": identity},
    )


def all_plays(run: Path) -> list[str]:
    results = read_json(run / "results.json")
    return [
        f"{r['story']}/try-{n}"
        for r in results
        for n, one in enumerate(r["tries"], start=1)
        if not one.get("not_counted")
    ]


def judge_run(
    run: Path,
    story_folder: Path,
    settings: Path,
    env_file: Path,
    *,
    plays: list[str] | None = None,
    output: Path | None = None,
) -> list[dict]:
    """PAID: every panel member grades every counted play once (`judges/<n>-<settings>/`); the
    majority is saved as `question_grades.json` (EV25)."""
    from wasel_runtime.evaluation import questions

    output = output or run
    chosen = ",".join(plays or all_plays(run))
    graded = []
    members = panel_members(settings)
    for number, (member, label) in enumerate(zip(members, panel_labels(settings), strict=True), 1):
        folder = output / "judges" / f"{number}-{member.stem}"
        argv = ["grade", str(run), "--plays", chosen, "--story-folder", str(story_folder)]
        argv += ["--settings", str(member), "--env-file", str(env_file), "--output", str(folder)]
        questions.main([*argv, "--live"])
        graded.append((label, read_json(folder / "question_grades.json")))
    combined = majority(graded)
    output.mkdir(parents=True, exist_ok=True)
    (output / "question_grades.json").write_text(
        json.dumps(combined, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    return combined


# Pooling the plays of one agent (EV26)

IDENTITY_FILE = "judge_identity.json"


def saved_identity(source: dict) -> dict | None:
    found = source["folder"] / IDENTITY_FILE
    if found.is_file():
        return json.loads(found.read_text(encoding="utf-8"))
    return source.get("judge_identity")


def graded_source(
    source: dict, story_folder: Path, identity: dict, *, live: bool, judge=None
) -> dict:
    """One pooled run scored with today's checks, with today's judge's grades: kept when that
    judge graded it, else graded again (paid; needs `live`)."""
    folder = Path(source["folder"])
    saved = folder / "question_grades.json"
    if saved.is_file() and saved_identity(source) == identity:
        grades, judged = read_json(saved), "kept (graded by today's judge)"
    elif not live:
        raise ReleaseError(
            f"The plays of {source['label']} were not graded by today's judge; grading them is "
            "paid (about USD 2 per 30 plays): add --live."
        )
    else:
        grades, judged = judge(folder), "graded again by today's judge"
        (folder / IDENTITY_FILE).write_text(json.dumps(identity, indent=1) + "\n", "utf-8")
        source = source | {"judge_identity": identity}
    results = _results(folder, story_folder, rescore=True)
    return source | {"results": results, "grades": grades, "judged": judged}


def pool_sources(
    *,
    candidate: str,
    release_sources: list[dict],
    earlier: list[dict],
    new: dict | None,
    skipped: list[dict],
    agent=None,
) -> tuple[list[dict], list[dict]]:
    """The plays that count for the candidate: the last release's own when its agent is the
    candidate's, earlier gate runs of the candidate's agent, and this run's new plays; the same
    plays (one label) count once. Returns them and the left-out runs with the reason."""
    from wasel_runtime.evaluation import release_pool

    agent = agent or release_pool.same_agent
    chosen: dict[str, dict] = {}
    seen: set[str] = set()
    left = list(skipped)
    for origin, group in (("the last release", release_sources), ("an earlier run", earlier)):
        for source in group:
            if source["label"] in seen:
                continue
            seen.add(source["label"])
            if not source.get("commit"):
                left.append({"run": source["label"], "reason": "its commit is not known"})
                continue
            ok, why = agent(source["commit"], candidate)
            if not ok:
                left.append({"run": source["label"], "commit": source["commit"], "reason": why})
                continue
            chosen[source["label"]] = source | {"from": origin}
    if new is not None:
        chosen[new["label"]] = new | {"from": "this run"}
    return list(chosen.values()), left


def limit_grading(
    chosen: list[dict], identity: dict, latest: str | None
) -> tuple[list[dict], list[dict]]:
    """Owner, 2026-12-03 (EV26): grade no more than the agent's latest run and, when the judge
    changed, the last release's plays. Other earlier runs count only with grades today's judge
    already made; the rest are left out, not graded again."""
    kept, left = [], []
    for source in chosen:
        saved = Path(source["folder"]) / "question_grades.json"
        if (
            source["from"] != "an earlier run"
            or source["label"] == latest
            or (saved.is_file() and saved_identity(source) == identity)
        ):
            kept.append(source)
        else:
            left.append(
                {
                    "run": source["label"],
                    "commit": source.get("commit"),
                    "reason": "graded by an earlier judge; only the latest run and the last "
                    "release are graded again",
                }
            )
    return kept, left


def gate(args) -> int:
    """`release gate`: pool, judge and score every play of the candidate's agent (EV26)."""
    from wasel_runtime.evaluation import release_pool

    previous = read_json(args.previous)
    identity = judge_identity(args.judge_settings)
    correction = correction_for(identity, previous, read_json(args.correction))
    release_sources = []
    if args.release_plays and previous:
        release_sources = release_pool.sources(
            args.release_plays,
            label=previous.get("tag") or "last-release",
            commit=args.release_commit or previous.get("commit"),
            identity=previous.get("judge_identity"),
        )
    earlier, skipped, latest = [], [], None
    if args.earlier:
        manifest = read_json(args.earlier / release_pool.MANIFEST_FILE)
        skipped = manifest.get("skipped", [])
        if manifest.get("included"):
            latest = str(manifest["included"][-1]["run"])  # chosen oldest first
        for run in manifest.get("included", []):
            earlier += release_pool.sources(
                Path(run["folder"]),
                label=run["run"],
                commit=run["commit"],
                identity=run.get("judge_identity"),
            )
    new = None
    if args.play:
        run = _play(argparse.Namespace(**vars(args) | {"output": args.run}))
        new = {"label": args.run_id or "this-run", "commit": args.candidate, "folder": run}
        latest = new["label"]
    chosen, left = pool_sources(
        candidate=args.candidate,
        release_sources=release_sources,
        earlier=earlier,
        new=new,
        skipped=skipped,
    )
    chosen, older = limit_grading(chosen, identity, latest)
    left += older
    if not chosen:
        raise ReleaseError("No plays of this agent to score: play the sealed stories (--play).")

    graded: dict[str, dict] = {}

    def grade(source: dict) -> dict:
        if source["label"] not in graded:
            graded[source["label"]] = graded_source(
                source,
                args.story_folder,
                identity,
                live=args.live,
                judge=lambda folder: judge_run(
                    folder, args.story_folder, args.judge_settings, args.env_file
                ),
            )
        return graded[source["label"]]

    pooled = [grade(s) | {"from": s["from"]} for s in chosen]
    baseline = [grade(s) for s in release_sources] if previous and previous.get("released") else []
    counted = [
        sum(not one.get("not_counted") for r in s["results"] for one in r["tries"]) for s in pooled
    ]
    pool = {
        "plays": sum(counted),
        "sources": [
            {
                "label": s["label"],
                "commit": s.get("commit"),
                "from": s["from"],
                "plays": n,
                "judged": s["judged"],
            }
            for s, n in zip(pooled, counted, strict=True)
        ],
        "skipped": left,
    }
    release = build_pool(
        pooled,
        load_abilities(args.story_folder),
        correction,
        previous,
        _meta(args)
        | {
            "commit": args.candidate,
            "path": args.path,
            "judge_identity": identity,
        },
        baseline_sources=baseline,
        pool=pool,
    )
    write(release, args.output, previous)
    if args.plays_out:
        release_pool.pack(pooled, args.plays_out)
    print(report(release))
    print(f"Saved {args.output / RELEASE_FILE} and {args.output / CHART_FILE}.")
    return 0 if release["verdict"] == "pass" else 1


# Re-measuring the judge's correction (EV24)


def measure_gap(human: list[dict], judged: list[list[dict]], identity: dict) -> dict:
    """Points by which the judge passes fewer plays than the hand grades, averaged over the
    judge's passes and rounded to whole points; never below 0."""
    passed = {g["play"]: g["result"] in PASSING for g in human}
    if not passed:
        raise ReleaseError("No hand-graded sheets found.")
    human_rate = sum(passed.values()) / len(passed)
    rates = []
    for one in judged:
        by_id = {g["id"]: g for g in one}
        missing = sorted(set(passed) - set(by_id))
        if missing:
            raise ReleaseError("The judge did not grade: " + ", ".join(missing))
        rates.append(sum(by_id[p]["result"] in PASSING for p in passed) / len(passed))
    judge_rate = sum(rates) / len(rates)
    points = max(0, round((human_rate - judge_rate) * 100))
    return {
        "points": points,
        "identity": identity,
        "source": "measured by the release pipeline on the hand-graded plays (EV24)",
        "measured": {
            "plays": len(passed),
            "human_pass_rate": round(human_rate, 4),
            "judge_pass_rates": [round(r, 4) for r in rates],
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    }


# Command line


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL release gate on the sealed stories")
    commands = cli.add_subparsers(dest="command", required=True)
    play = commands.add_parser("play", help="PAID: play, judge and score a release candidate")
    score = commands.add_parser("score", help="score saved plays (no model calls)")
    score.add_argument("run", type=Path)
    grade = commands.add_parser("grade", help="PAID: re-grade saved plays with the judge, score")
    grade.add_argument("run", type=Path)
    for command in (play, score, grade):
        command.add_argument("--story-folder", type=Path, required=True)
        command.add_argument("--previous", type=Path, help="the last release's release.json")
        command.add_argument("--tag", default=None, help="the release tag this would become")
        command.add_argument("--output", type=Path, default=None, help="default: the run folder")
        command.add_argument("--judge-settings", type=Path, default=JUDGE_SETTINGS)
        command.add_argument("--correction", type=Path, help="a gap measured by `release gap`")
    score.add_argument("--grades", type=Path, help="question_grades.json (default: in the run)")
    for command in (score, grade):
        command.add_argument(
            "--rescore", action="store_true", help="re-run today's code checks on the saved plays"
        )
        command.add_argument(
            "--mark-released",
            action="store_true",
            help="record a version that is already in production (the first release's baseline)",
        )
    for command in (play, grade):
        command.add_argument("--env-file", type=Path, default=Path(".env"))
        command.add_argument("--live", action="store_true", help="required: PAID calls")
    play.add_argument("--parallel", type=int, default=10)
    gap = commands.add_parser("gap", help="PAID: re-measure the judge's correction (EV24)")
    gap.add_argument("--run", type=Path, required=True, help="the run holding the graded plays")
    gap.add_argument("--human", type=Path, required=True, help="folder of hand-filled sheets")
    gap.add_argument("--story-folder", type=Path, default=None)
    gap.add_argument("--repeat", type=int, default=2)
    gap.add_argument("--judge-settings", type=Path, default=JUDGE_SETTINGS)
    gap.add_argument("--env-file", type=Path, default=Path(".env"))
    gap.add_argument("--output", type=Path, required=True, help="where to write correction.json")
    gap.add_argument("--live", action="store_true", help="required: PAID calls")
    path = commands.add_parser("path", help="choose the cheapest sufficient release path")
    path.add_argument("--base", default="origin/production")
    path.add_argument("--head", default="HEAD")
    path.add_argument("--full", action="store_true", help="force the full gate")
    path.add_argument("--github-output", type=Path, default=None)
    path.add_argument(
        "--story-folder", type=Path, help="the sealed stories, to see if they changed"
    )
    path.add_argument("--previous", type=Path, help="the last release's release.json")
    carried = commands.add_parser(
        "carry", help="offline path: carry the last release's scores to a new tag (no calls)"
    )
    carried.add_argument("--previous", type=Path, required=True)
    carried.add_argument("--tag", required=True)
    carried.add_argument("--commit", required=True)
    carried.add_argument("--output", type=Path, required=True)
    pooled = commands.add_parser(
        "gate", help="pool, judge and score every play of the candidate's agent (EV26)"
    )
    pooled.add_argument("--story-folder", type=Path, required=True)
    pooled.add_argument("--candidate", required=True, help="the commit to release")
    pooled.add_argument("--previous", type=Path, help="the last release's release.json")
    pooled.add_argument("--release-plays", type=Path, help="the last release's unpacked plays")
    pooled.add_argument("--release-commit", help="the last release's commit (production)")
    pooled.add_argument("--earlier", type=Path, help="the folder `pool-find` wrote")
    pooled.add_argument("--play", action="store_true", help="PAID: also play the stories now")
    pooled.add_argument("--run", type=Path, default=Path("run"), help="where new plays go")
    pooled.add_argument("--run-id", default=None, help="this workflow run's id (the new label)")
    pooled.add_argument("--path", default=None, help="the release path, recorded")
    pooled.add_argument("--tag", default=None)
    pooled.add_argument("--output", type=Path, required=True)
    pooled.add_argument("--plays-out", type=Path, help="write the pooled plays here")
    pooled.add_argument("--judge-settings", type=Path, default=JUDGE_SETTINGS)
    pooled.add_argument("--correction", type=Path, help="a gap measured by `release gap`")
    pooled.add_argument("--env-file", type=Path, default=Path(".env"))
    pooled.add_argument("--parallel", type=int, default=10)
    pooled.add_argument("--live", action="store_true", help="allow PAID judge and play calls")
    finder = commands.add_parser(
        "pool-find", help="download earlier gate runs of the candidate's agent (no model calls)"
    )
    finder.add_argument("--candidate", required=True)
    finder.add_argument("--release-tag", required=True)
    finder.add_argument("--release-commit", required=True)
    finder.add_argument("--repo", required=True)
    finder.add_argument("--current-run", default=None)
    finder.add_argument("--output", type=Path, required=True)
    finder.add_argument("--github-output", type=Path, default=None)
    draw = commands.add_parser("chart", help="draw release.html from a release.json")
    draw.add_argument("release", type=Path)
    draw.add_argument("--previous", type=Path)
    draw.add_argument("--output", type=Path, default=None)
    return cli


def _meta(args) -> dict:
    from wasel_runtime.evaluation.__main__ import commit
    from wasel_runtime.evaluation.release_path import stories_fingerprint

    return {
        "tag": args.tag,
        "commit": commit(),
        "story_folder": str(args.story_folder),
        "stories_fingerprint": stories_fingerprint(args.story_folder),
    }


def _play(args) -> Path:
    """PAID: the case agent on every sealed story, `TRIES` each; returns the run folder."""
    from wasel_runtime.evaluation.__main__ import main as scorecard

    if not args.live:
        raise ReleaseError("Playing the sealed stories makes paid calls: add --live.")
    run = args.output or Path("data/evaluation") / (
        "release-" + datetime.now().strftime("%Y%m%dT%H%M%S")
    )
    scorecard(
        [
            "run",
            "--live",
            "--case-agent",
            "--stories",
            "all",
            "--tries",
            str(TRIES),
            "--story-folder",
            str(args.story_folder),
            "--parallel",
            str(args.parallel),
            "--env-file",
            str(args.env_file),
            "--output",
            str(run),
        ]
    )
    return run


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "path":
            from wasel_runtime.evaluation import release_path

            return release_path.main(args)
        if args.command == "chart":
            found = read_json(args.release)
            output = args.output or args.release.with_name(CHART_FILE)
            output.write_text(chart(found, read_json(args.previous)), encoding="utf-8")
            print(f"Chart: {output}")
            return 0
        if args.command == "gap":
            return _gap(args)
        if args.command == "gate":
            return gate(args)
        if args.command == "pool-find":
            from wasel_runtime.evaluation import release_pool

            return release_pool.find(args)
        if args.command == "carry":
            previous = read_json(args.previous)
            found = carry(previous, tag=args.tag, commit=args.commit)
            write(found, args.output, previous)
            print(report(found))
            return 0 if found["verdict"] == "pass" else 1
        previous = read_json(args.previous)
        measured = read_json(args.correction)
        if args.command == "play":
            run = _play(args)
            grades = judge_run(run, args.story_folder, args.judge_settings, args.env_file)
        elif args.command == "grade":
            if not args.live:
                raise ReleaseError("Re-grading makes paid judge calls: add --live.")
            run = args.run
            grades = judge_run(run, args.story_folder, args.judge_settings, args.env_file)
        else:
            run = args.run
            grades_file = args.grades or run / "question_grades.json"
            grades = read_json(grades_file) if Path(grades_file).is_file() else None
        release = score_run(
            run,
            args.story_folder,
            grades=grades,
            previous=previous,
            meta=_meta(args),
            measured=measured,
            rescore=getattr(args, "rescore", False),
            judge_settings=args.judge_settings,
        )
        if getattr(args, "mark_released", False):
            release["released"] = True
        output = args.output or run
        write(release, output, previous)
        print(report(release))
        print(f"Saved {output / RELEASE_FILE} and {output / CHART_FILE}.")
        return 0 if release["verdict"] == "pass" else 1
    except ReleaseError as error:
        print(f"release: {error}", file=sys.stderr)
        return 2


def _gap(args) -> int:
    from wasel_runtime.evaluation import questions, runner

    human = questions.filled_sheets(args.human)
    plays = ",".join(g["play"] for g in human)
    members = panel_members(args.judge_settings)
    if len(members) > 1:
        return _panel_gap(args, human, members)
    if not args.live:
        raise ReleaseError(
            f"Re-measuring grades {len(human)} plays x {args.repeat} with the judge (paid, "
            "about USD 0.63): add --live."
        )
    args.output.mkdir(parents=True, exist_ok=True)
    questions.main(
        [
            "grade",
            str(args.run),
            "--plays",
            plays,
            "--story-folder",
            str(args.story_folder or runner.STORIES),
            "--settings",
            str(args.judge_settings),
            "--env-file",
            str(args.env_file),
            "--repeat",
            str(args.repeat),
            "--output",
            str(args.output),
            "--live",
        ]
    )
    names = ["question_grades.json"] + [
        f"question_grades-{n}.json" for n in range(2, args.repeat + 1)
    ]
    judged = [read_json(args.output / name) for name in names]
    found = measure_gap(human, judged, judge_identity(args.judge_settings))
    (args.output / "correction.json").write_text(
        json.dumps(found, indent=1) + "\n", encoding="utf-8"
    )
    print(
        f"Judge correction: {found['points']} points (hand grades "
        f"{_pct(found['measured']['human_pass_rate'])}, judge "
        + ", ".join(map(_pct, found["measured"]["judge_pass_rates"]))
        + f"). Saved {args.output / 'correction.json'}."
    )
    return 0


def _panel_gap(args, human: list[dict], members: list[Path]) -> int:
    """EV25: each panel member grades the hand-graded plays once; the gap is measured on the
    majority, with each member's own pass rate recorded beside it."""
    from wasel_runtime.evaluation import runner

    if not args.live:
        raise ReleaseError(
            f"Re-measuring grades {len(human)} plays x {len(members)} judge passes (paid, "
            "about USD 1): add --live."
        )
    combined = judge_run(
        args.run,
        args.story_folder or runner.STORIES,
        args.judge_settings,
        args.env_file,
        plays=[g["play"] for g in human],
        output=args.output,
    )
    found = measure_gap(human, [combined], judge_identity(args.judge_settings))
    passed = {g["play"] for g in human}
    found["measured"]["by_model"] = {
        m: round(
            sum(
                v["result"] in PASSING
                for g in combined
                if g["id"] in passed
                for v in g["votes"]
                if v["model"] == m
            )
            / len(passed),
            4,
        )
        for m in panel_labels(args.judge_settings)
    }
    (args.output / "correction.json").write_text(
        json.dumps(found, indent=1) + "\n", encoding="utf-8"
    )
    print(
        f"Judge correction: {found['points']} points (hand grades "
        f"{_pct(found['measured']['human_pass_rate'])}, majority of {len(members)} "
        f"{_pct(found['measured']['judge_pass_rates'][0])}; each: "
        + ", ".join(f"{m} {_pct(r)}" for m, r in found["measured"]["by_model"].items())
        + f"). Saved {args.output / 'correction.json'}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
