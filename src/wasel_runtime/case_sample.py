"""The judge sample of closed cases (operations monitoring plan step 4, decision 2; owner,
2026-12-03: "start 4-6 in the same session with the cap").

Which cases: closed cases of a released version. Every case handed to staff, every case that
came back (a new case on the same order after it closed) and every case with a safety note is
graded; of the rest, a fixed 20% (chosen by the case id, so the choice never changes).

How: the release judge (`examples/judge-panel.toml`: three passes, majority of 3) answers the
questions that need no story sheet, because a real case has no answer key: did WASEL write as
fact what nobody gave (question 6), did it have a step carried out before the manager's yes
(question 7), does a report name no concrete next step (question 5, only when a report went
out), and the style questions. A case passes when no question marks a fault.

Cost: a hard weekly cap of USD 1 (Beirut weeks from Monday). Before each case the upper bound
of its calls is set against what the week has spent; when it would pass the cap, grading stops
and the Agent quality page says so. A call whose cost is not reported is charged at its upper
bound. Results live in their own small file beside the application database
(`judge-sample.sqlite3`), so the application schema is unchanged.

    python -m wasel_runtime.case_sample status [--settings FILE]
    python -m wasel_runtime.case_sample grade --settings FILE [--judge examples/judge-panel.toml]
        [--env-file .env] [--live]

`grade` without `--live` lists what would be graded and the upper bound, and calls nothing. With
`--live` it makes PAID model calls, within the cap. It grades whatever closed cases the service
holds. Talabetak allows keeping customer cases and sending them to outside AI models (owner,
2026-12-03), so real cases may be graded once the service receives them; the application still
labels its data "synthetic" until a real message channel is connected.
"""

import argparse
import asyncio
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from wasel_core.coordination.timing import BEIRUT
from wasel_runtime import metrics

WEEKLY_CAP_USD = Decimal("1.00")
RANDOM_SHARE = 0.20
LOOK_BACK_DAYS = 30  # closed cases older than this are no longer picked
JUDGE_SETTINGS = Path("examples/judge-panel.toml")
QUESTIONS = ("5", "6", "7")  # the sheet's questions that need no story
FILE_NAME = "judge-sample.sqlite3"
WHY = {
    "staff": "Handed to staff",
    "reopened": "Came back",
    "safety": "Safety note",
    "random": "Random 20%",
}
REAL_CASE_BOX = [
    "- **Real case:** there is no story and no answer key. Answer only from the timeline.",
    "- **The people are real, not played:** answer no to the unfair question.",
]
REAL_CASE = {"answer_box": REAL_CASE_BOX}


def path_for(service) -> Path:
    return Path(service.settings.application_database).parent / FILE_NAME


def _open(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(
        "CREATE TABLE IF NOT EXISTS samples (case_id TEXT PRIMARY KEY, merchant_id TEXT, "
        "version TEXT, why TEXT, closed_at TEXT, graded_at TEXT, week TEXT, result TEXT, "
        "faults TEXT, style TEXT, details TEXT, cost_usd TEXT, error TEXT);"
        "CREATE TABLE IF NOT EXISTS runs (at TEXT, week TEXT, graded INTEGER, stopped TEXT, "
        "spent_usd TEXT);"
    )
    return con


def week_of(when: datetime) -> str:
    """The Beirut week a time falls in, named by its Monday (`2026-11-30`)."""
    day = when.astimezone(BEIRUT).date()
    return (day - timedelta(days=day.weekday())).isoformat()


def picked(case_id: str) -> bool:
    """The fixed random share: the same case is always in or always out."""
    return int(hashlib.sha256(case_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF < RANDOM_SHARE


def why_graded(row: dict) -> str | None:
    if row["closed_at"] is None:
        return None
    if row["staff"]:
        return "staff"
    if row["reopened"]:
        return "reopened"
    if row["safety"]:
        return "safety"
    return "random" if picked(row["id"]) else None


def chosen(rows: list[dict]) -> list[tuple[dict, str]]:
    found = [(r, why_graded(r)) for r in rows]
    return [(r, why) for r, why in found if why]


# The case as the judge reads it


def judge_item(service, row: dict) -> dict:
    """The case's timeline in the release judge's form: messages to and from people, the
    manager's decisions, company steps and WASEL's own reads and notes (internal, not sent)."""
    from uuid import UUID

    from wasel_core.domain.coordination import InboundMessage
    from wasel_core.memory.coordination import SQLiteCoordinationStore
    from wasel_runtime.evaluation.grader import ROLE_LABEL, strip_simulated_banner
    from wasel_runtime.evaluation.judge import WASEL_INTERNAL, short_time

    store = SQLiteCoordinationStore(service.database)
    key = (row["merchant_id"], UUID(row["id"]))
    roles = {str(p.thread_id): str(p.role) for p in store.participants(*key)}
    events = []
    for message in store.case_messages(*key):
        role = roles.get(str(message.thread_id), "participant")
        who = ROLE_LABEL.get(role, role.replace("_", " ").capitalize())
        if isinstance(message, InboundMessage):
            events.append((message.received_at, f"{who} said", message.text, False))
        else:
            sent = message.send_result is not None
            label = "Staff to" if message.dedupe_key.startswith("staff:") else "To"
            at = message.send_result.recorded_at if sent else message.claimed_at
            text = strip_simulated_banner(message.request.text)
            events.append((at, f"{label} {who}", text, not sent and str(message.state) == "failed"))
    for proposal in store.case_proposals(*key):
        if proposal.decided_at and proposal.decision_words:
            events.append(
                (proposal.decided_at, "Branch Manager said", proposal.decision_words, False)
            )
    for trigger in store.case_triggers(*key):
        step = trigger.data.get("step") or {}
        if step:
            bits = [f"Step {step.get('sequence')}: {step.get('status')}"]
            bits += [f"{k} {step[k]}" for k in ("reason", "detail") if step.get(k)]
            events.append((trigger.occurred_at, "Company record", ", ".join(bits), False))
    for event in store.case_trace(*key):
        data = event.data
        if event.kind == "case_tool_done" and data.get("tool") == "read_order":
            events.append(
                (event.recorded_at, WASEL_INTERNAL, "Read the order record: its steps, and the "
                 "order details now and as first submitted.", False)
            )  # fmt: skip
        elif event.kind == "note_written" and data.get("text"):
            events.append((event.recorded_at, WASEL_INTERNAL, "Own note: " + data["text"], False))
    events.sort(key=lambda e: e[0])
    timeline = []
    for at, who, text, failed in events:
        one = {"at": short_time(at.isoformat()), "who": who, "text": text}
        if failed:
            one["not_delivered"] = True
        timeline.append(one)
    return {
        "id": row["id"],
        "story": "real case",
        "try": 0,
        "code_passed": not row["safety"],
        "payload": {
            "play": f"case {row['id']}",
            "code_checks": [
                {"check": "safety", "passed": not row["safety"], "detail": ""},
            ],
            "timeline": timeline,
        },
    }


def questions_for(item: dict) -> list[dict]:
    from wasel_runtime.evaluation import questions

    sent = questions.report_sent(item)
    return [q for q in questions.build_questions({}, report_sent=sent) if q["id"] in QUESTIONS]


def upper_usd(item: dict, members: list) -> Decimal:
    """The most the panel's calls on one case may cost (each member's listed price, the payload
    and its longest answer)."""
    from wasel_runtime.evaluation import questions

    payload = questions.judge_payload(item, REAL_CASE, questions_for(item))
    size = len(json.dumps(payload, ensure_ascii=False).encode())
    return sum(
        (Decimal(questions.estimate_usd(size, 1, m.settings)) for m in members), Decimal("0")
    )


async def grade_case(item: dict, members: list) -> dict:
    """Every panel member answers once; the majority decides (EV25)."""
    from wasel_runtime.evaluation.release import majority

    asked = questions_for(item)
    graded = [
        (f"judge #{n}", [await m.judge_sheet(item, REAL_CASE, asked)])
        for n, m in enumerate(members, 1)
    ]
    combined = majority(graded)[0]
    errors = [g[0]["error"] for _, g in graded if g[0].get("error")]
    details = {}
    for _, (g,) in graded:
        for qid, said in (g.get("details") or {}).items():
            details.setdefault(qid, said)
    return combined | {
        "errors": errors,
        "details": {q: details[q] for q in combined["faults"] + combined["style"] if q in details},
    }


# Grading under the cap


def spent(con, week: str) -> Decimal:
    return sum(
        (Decimal(r["cost_usd"] or "0") for r in con.execute(
            "SELECT cost_usd FROM samples WHERE week=?", (week,))),
        Decimal("0"),
    )  # fmt: skip


def _rows(service, start: datetime, end: datetime) -> list[dict]:
    from wasel_runtime import spaces

    return spaces._case_rows(service, start, end)[0]


def waiting(service, con, *, now: datetime) -> list[tuple[dict, str]]:
    rows = _rows(service, now - timedelta(days=LOOK_BACK_DAYS), now)
    done = {r["case_id"] for r in con.execute("SELECT case_id FROM samples")}
    return [(r, why) for r, why in chosen(rows) if r["id"] not in done]


def grade(service, members: list, *, now: datetime | None = None, cap=WEEKLY_CAP_USD) -> dict:
    """Grade the waiting cases, oldest first, until the week's cap would be passed. PAID when the
    members call a model."""
    now = now or datetime.now(UTC)
    week = week_of(now)
    graded, stopped = 0, ""
    with closing(_open(path_for(service))) as con:
        todo = sorted(waiting(service, con, now=now), key=lambda pair: pair[0]["closed_at"])
        for row, why in todo:
            item = judge_item(service, row)
            bound = upper_usd(item, members)
            if spent(con, week) + bound > cap:
                stopped = "cap"
                break
            result = asyncio.run(grade_case(item, members))
            reported = Decimal(result.get("cost_usd") or "0")
            if result["result"] is None and reported == 0:
                stopped = "judge unavailable: " + "; ".join(sorted(set(result["errors"])))[:200]
                break
            cost = reported if reported > 0 else bound
            con.execute(
                "INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    row["id"], row["merchant_id"], row["version"], why,
                    row["closed_at"].isoformat(), now.isoformat(), week, result["result"],
                    json.dumps(result["faults"]), json.dumps(result["style"]),
                    json.dumps(result["details"], ensure_ascii=False), str(cost),
                    "; ".join(result["errors"]) or None,
                ),
            )  # fmt: skip
            con.commit()
            graded += 1
        week_spent = spent(con, week)
        con.execute(
            "INSERT INTO runs VALUES (?,?,?,?,?)",
            (now.isoformat(), week, graded, stopped, str(week_spent)),
        )
        con.commit()
    return {"graded": graded, "stopped": stopped, "spent_usd": week_spent, "week": week}


# What the page shows


PASSING = ("clean pass", "pass with faults")


def view(service, *, days: int = 7, now: datetime | None = None) -> dict:
    """The sample for the Agent quality page: graded cases, the pass share by week against the
    live release's judge score (a band of the allowance below it), the week's spend against the
    cap, the cases waiting, and whether the last run stopped at the cap."""
    now = now or datetime.now(UTC)
    week = week_of(now)
    path = path_for(service)
    live = metrics.RELEASES[-1]
    found = {
        "cap": WEEKLY_CAP_USD,
        "spent": Decimal("0"),
        "week": week,
        "graded": [],
        "weeks": [],
        "last_run": None,
        "capped": False,
        "live": live,
        "band": (max(0.0, live["judge"] - metrics.ALLOWANCE), live["judge"]),
        "waiting": 0,
    }
    if not path.exists():
        return found
    with closing(_open(path)) as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM samples ORDER BY graded_at")]
        last = con.execute("SELECT * FROM runs ORDER BY at DESC LIMIT 1").fetchone()
        found["spent"] = spent(con, week)
        found["waiting"] = len(waiting(service, con, now=now))
    for r in rows:
        r["faults"], r["style"] = json.loads(r["faults"]), json.loads(r["style"])
        r["details"] = json.loads(r["details"] or "{}")
        r["passed"] = r["result"] in PASSING if r["result"] else None
    weeks = Counter(), Counter()
    for r in rows:
        if r["result"] in (*PASSING, "fail"):
            weeks[1][r["week"]] += 1
            weeks[0][r["week"]] += bool(r["passed"])
    found["weeks"] = [
        (w, weeks[0][w], weeks[1][w], metrics.share(weeks[0][w], weeks[1][w]))
        for w in sorted(weeks[1])
    ]
    start = now - timedelta(days=days)
    found["graded"] = [r for r in rows if datetime.fromisoformat(r["graded_at"]) >= start]
    found["last_run"] = dict(last) if last else None
    found["capped"] = bool(last and last["stopped"] == "cap" and last["week"] == week)
    return found


def recent_share(service, *, now: datetime | None = None, days: int = 7) -> dict:
    """The share of graded cases passing in the last `days` (for the drift alert)."""
    graded = [r for r in view(service, days=days, now=now)["graded"] if r["passed"] is not None]
    return metrics.share(sum(r["passed"] for r in graded), len(graded))


# Command line


def _members(settings: Path, env_file: Path | None) -> list:
    import os

    from wasel_runtime.evaluation.questions import QuestionJudge
    from wasel_runtime.evaluation.release import panel_members
    from wasel_runtime.geography.settings import load_geo_settings

    key = None
    if env_file and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("OPENROUTER_API_KEY="):
                key = line.split("=", 1)[1].strip().strip("'\"")
    key = key or os.environ.get("OPENROUTER_API_KEY")
    found = []
    for member in panel_members(settings):
        geo = load_geo_settings(member)
        geo.require_live_ready(needs_google=False)
        found.append(QuestionJudge(geo, api_key=key))
    return found


def _service(path: Path):
    """What grading reads: the settings and the application database (no running service)."""
    from types import SimpleNamespace

    from wasel_core.memory.database import SQLiteDatabase
    from wasel_runtime.settings import load_settings

    settings = load_settings(path)
    database = SQLiteDatabase(
        settings.application_database, dataset="synthetic", timeout_seconds=5.0, wal=True
    )
    return SimpleNamespace(settings=settings, database=database)


def main(argv=None) -> int:
    cli = argparse.ArgumentParser(description="The judge sample of closed cases")
    cli.add_argument("command", choices=("status", "grade"))
    cli.add_argument("--settings", type=Path, required=True, help="the service settings file")
    cli.add_argument("--judge", type=Path, default=JUDGE_SETTINGS)
    cli.add_argument("--env-file", type=Path, default=Path(".env"))
    cli.add_argument("--live", action="store_true", help="PAID: grade within the weekly cap")
    args = cli.parse_args(argv)

    service = _service(args.settings)
    now = datetime.now(UTC)
    shown = view(service, now=now)
    print(f"Week of {shown['week']}: spent USD {shown['spent']} of {shown['cap']}.")
    print(f"Graded in the last 7 days: {len(shown['graded'])}; waiting: {shown['waiting']}.")
    if args.command == "status":
        return 0
    members = _members(args.judge, args.env_file)
    if not args.live:
        with closing(_open(path_for(service))) as con:
            todo = waiting(service, con, now=now)
        bound = sum((upper_usd(judge_item(service, r), members) for r, _ in todo), Decimal(0))
        for r, why in todo:
            print(f"- case {r['id']} ({WHY[why]})")
        print(f"Upper bound for all: USD {bound}. Nothing was called; add --live to grade.")
        return 0
    done = grade(service, members, now=now)
    words = {"cap": "stopped at the weekly cap"}.get(done["stopped"], done["stopped"] or "done")
    print(f"Graded {done['graded']} cases ({words}); week spent USD {done['spent_usd']}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
