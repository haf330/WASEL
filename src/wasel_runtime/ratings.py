"""Rating the agent's messages and cases (owner, 2026-11-22, rating plan T1–T5).

- **Messages (T1):** a person gives the grader's four pass/fail marks, the fault code that failed
  each failed mark (the grader's closed list; required since 2026-12-04, never on a pass) and an
  optional note.
- **Cases (T2):** a person ticks what went wrong from a closed list, with a note ("something
  else" needs one). Insights and the weekly report count the ticks.
- **To rate (T3):** up to five messages a day from cases closed in the last day: reports to the
  Branch Manager first, then messages that broke a rule check, then a steady random pick.
- **Agreement (T4):** for each mark, how often people agree with the grader and with each other,
  and Cohen's kappa (agreement beyond chance). On real cases there is no story listing what a
  message must say, so `says_what_it_must` is compared only between people.
- **Keeping (T5):** `SQLiteRatings`, append-only; each rater's latest rating counts. With the
  Langfuse keys set, each message rating is also sent as scores on the message's trace.

Commands (`python -m wasel_runtime.ratings`): `grade --live` grades the rated real messages the
grader has not graded yet (PAID, about USD 0.01 a message); `import-calibration` loads the 30
calibration ratings and the grader's marks on them, kept apart as source `calibration`.
"""

import argparse
import asyncio
import base64
import csv
import json
import logging
import os
import random
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

from wasel_core.memory.ratings import SQLiteRatings

log = logging.getLogger(__name__)

MARKS = ("says_what_it_must", "clear_and_polite", "right_language", "nothing_invented")
MARK_READS = {
    "says_what_it_must": "Says what it must",
    "clear_and_polite": "Clear and polite",
    "right_language": "Right language",
    "nothing_invented": "Nothing invented",
}
PROBLEMS = {
    "asked_again": "Asked someone again for something they had already answered",
    "blunt_ask": "Asked bluntly or in a challenging way",
    "wrong_person": "Asked the wrong person, or the right person too late",
    "report_timing": "Reported too early, too late or not at all",
    "wrong_facts": "Wrong facts in the report",
    "decision_not_done": "Did not carry out the manager's decision",
    "other": "Something else",
}
GRADER = "grader:"
LIVE, CALIBRATION = "live", "calibration"
DAILY = 5


def fault_codes() -> dict[str, tuple[str, ...]]:
    from wasel_runtime.evaluation.grader import FAULT_CODES

    return FAULT_CODES


def fault_labels() -> dict[str, str]:
    """Each fault code's meaning, from the grader's own rubric (one place, shortened)."""
    import re

    from wasel_runtime.evaluation.grader import HERE

    found = {}
    for line in (HERE / "grader_prompt.md").read_text(encoding="utf-8").splitlines():
        match = re.match(r"\| ([SCLN]\d) \| [^|]+ \| (.+?) \|$", line)
        if match:
            text = match.group(2).replace("`", "")
            found[match.group(1)] = text if len(text) <= 90 else text[:87].rsplit(" ", 1)[0] + "…"
    return found


def is_grader(rater: str) -> bool:
    return rater.startswith(GRADER)


# Messages of a case


def _case_row(con, case_id: str):
    return con.execute(
        "SELECT merchant_id, closed_at FROM coordination_cases WHERE case_id=?", (case_id,)
    ).fetchone()


def case_messages(service, case_id: str) -> list[dict]:
    """The case's messages in order: who, direction, text and time; agent messages carry an id."""
    from wasel_core.domain.coordination import InboundMessage
    from wasel_core.memory.coordination import SQLiteCoordinationStore
    from wasel_runtime.evaluation.grader import strip_simulated_banner

    store = SQLiteCoordinationStore(service.database)
    with service.database.transaction() as con:
        row = _case_row(con, case_id)
    if row is None:
        return []
    key = (row["merchant_id"], UUID(case_id))
    roles = {str(p.thread_id): p.role for p in store.participants(*key)}
    # Staff actions step 2: a message staff sent is shown with their name and is not rated.
    staff = {
        e.data.get("message_id"): e.data.get("by", "staff")
        for e in store.case_trace(*key)
        if e.kind in ("staff_sent", "staff_resent_report")
    }
    found = []
    for message in store.case_messages(*key):
        role = str(roles.get(str(message.thread_id), "participant"))
        if isinstance(message, InboundMessage):
            found.append({"id": None, "role": role, "inbound": True, "text": message.text,
                          "at": message.received_at})  # fmt: skip
        elif message.dedupe_key.startswith("staff:"):
            text = strip_simulated_banner(message.request.text)
            found.append({"id": None, "role": role, "inbound": False, "text": text,
                          "at": message.claimed_at,
                          "staff": staff.get(str(message.message_id), "staff")})  # fmt: skip
        else:
            text = strip_simulated_banner(message.request.text)
            found.append({"id": str(message.message_id), "role": role, "inbound": False,
                          "text": text, "at": message.claimed_at})  # fmt: skip
    return found


def message_case(service, message_id: str) -> str | None:
    with service.database.transaction() as con:
        row = con.execute(
            "SELECT l.case_id FROM coordination_message_cases l JOIN coordination_messages m "
            "ON l.message_id=m.message_id WHERE m.message_id=? AND m.direction='outbound' "
            "AND m.dedupe_key NOT LIKE 'staff:%' LIMIT 1",
            (message_id,),
        ).fetchone()
    return row["case_id"] if row else None


# Rating


def rate_message(service, *, message_id: str, rater: str, marks: dict, faults: dict, note: str):
    """Save one person's marks on an agent message; raises ValueError when it does not apply."""
    rater = " ".join(rater.split())
    if not rater or len(rater) > 80 or is_grader(rater):
        raise ValueError("type your name (up to 80 characters)")
    case_id = message_case(service, message_id)
    if case_id is None:
        raise ValueError("that is not an agent message on a case")
    if set(marks) != set(MARKS) or not all(isinstance(v, bool) for v in marks.values()):
        raise ValueError("give all four marks, pass or fail")
    codes = fault_codes()
    kept = {}
    for mark, code in (faults or {}).items():
        if not code:
            continue
        if mark not in MARKS or code not in codes[mark]:
            raise ValueError(f"unknown fault code {code!r} for {mark}")
        if marks[mark]:
            raise ValueError(f"a fault code needs the mark to fail ({MARK_READS[mark]})")
        kept[mark] = code
    # A fail names what failed (Moustafa, 2026-12-04; revises T1's optional fault code).
    for mark in MARKS:
        if not marks[mark] and mark not in kept:
            raise ValueError(f"a failed mark needs its fault code ({MARK_READS[mark]})")
    record = SQLiteRatings(service.database).add(
        kind="message",
        subject=message_id,
        source=LIVE,
        rater=rater,
        at=service.clock().isoformat(),
        payload={
            "case_id": case_id,
            "marks": marks,
            "faults": kept,
            "note": " ".join((note or "").split())[:500] or None,
        },  # fmt: skip
    )
    record["langfuse"] = send_to_langfuse(service, record)
    return record


def mark_case(service, *, case_id: str, rater: str, problems: list[str], note: str):
    """Save one person's ticks on what went wrong in a case."""
    rater = " ".join(rater.split())
    if not rater or len(rater) > 80 or is_grader(rater):
        raise ValueError("type your name (up to 80 characters)")
    with service.database.transaction() as con:
        if _case_row(con, case_id) is None:
            raise ValueError("no such case")
    unknown = [p for p in problems if p not in PROBLEMS]
    if unknown:
        raise ValueError("unknown problem: " + ", ".join(unknown))
    note = " ".join((note or "").split())[:500] or None
    if "other" in problems and not note:
        raise ValueError("say what else went wrong in the note")
    return SQLiteRatings(service.database).add(
        kind="case",
        subject=case_id,
        source=LIVE,
        rater=rater,
        at=service.clock().isoformat(),
        payload={"problems": sorted(set(problems)), "note": note},
    )


def for_case(service, case_id: str) -> dict:
    """The case page's rating section: agent messages with their latest ratings, and the ticks."""
    store = SQLiteRatings(service.database)
    messages = []
    for message in case_messages(service, case_id):
        if message["inbound"] or message["id"] is None:  # a staff message is not rated
            continue
        messages.append(message | {"ratings": store.latest("message", subject=message["id"])})
    return {"messages": messages, "problems": store.latest("case", subject=case_id)}


# Sending to Langfuse (choice 2, accepted 2026-11-20)


def message_trace(service, message_id: str) -> str | None:
    path = service.settings.span_store
    if service.tracing is None or not Path(path).is_file():
        return None
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as con:
        row = con.execute(
            "SELECT trace_id FROM spans WHERE json_extract(attributes,'$.\"wasel.message\"')=? "
            "ORDER BY start_ns LIMIT 1",
            (message_id,),
        ).fetchone()
    return row[0] if row else None


def send_to_langfuse(service, record: dict, environ=None, transport=None) -> str:
    """Each mark as a Langfuse score on the message's trace. Returns what happened; never
    raises (a rating is kept whatever Langfuse answers)."""
    import httpx

    from wasel_runtime.tracing import LANGFUSE_EU

    environ = os.environ if environ is None else environ
    public, secret = environ.get("LANGFUSE_PUBLIC_KEY"), environ.get("LANGFUSE_SECRET_KEY")
    if not public or not secret:
        return "not sent (no Langfuse keys)"
    if not service.settings.service.tracing_langfuse:  # 2026-11-29: its traces stay local too
        return "not sent (Langfuse off in the settings)"
    try:
        trace = message_trace(service, record["subject"])
    except (sqlite3.Error, OSError) as error:  # the rating is saved already (review 2026-11-22)
        log.warning("rating not sent to Langfuse: trace store unreadable (%s)", error)
        return f"not sent (trace store unreadable: {type(error).__name__})"
    if trace is None:
        return "not sent (no trace for this message)"
    host = environ.get("LANGFUSE_HOST", LANGFUSE_EU).rstrip("/")
    token = base64.b64encode(f"{public}:{secret}".encode()).decode()
    comment = record["rater"] + (f": {record['note']}" if record.get("note") else "")
    try:
        with httpx.Client(timeout=10, transport=transport) as client:
            for mark in MARKS:
                answer = client.post(
                    f"{host}/api/public/scores",
                    headers={"Authorization": f"Basic {token}"},
                    json={
                        "id": f"{record['rating_id']}-{mark}",
                        "traceId": trace,
                        "name": f"wasel.{mark}",
                        "value": 1 if record["marks"][mark] else 0,
                        "dataType": "BOOLEAN",
                        "comment": comment
                        + (f" ({record['faults'][mark]})" if mark in record["faults"] else ""),
                    },
                )
                answer.raise_for_status()
    except Exception as error:  # noqa: BLE001  a rating is kept whatever Langfuse answers
        log.warning("rating not sent to Langfuse (%s)", type(error).__name__)
        return f"not sent ({type(error).__name__})"
    return "sent"


# To rate (T3)


def to_rate(service, *, limit: int = DAILY, now: datetime | None = None) -> list[dict]:
    """Up to `limit` agent messages from cases closed in the last day that nobody rated yet."""
    from wasel_runtime.case_views import case_views

    now = now or service.clock()
    since = (now - timedelta(days=1)).isoformat()
    with service.database.transaction() as con:
        cases = [
            row["case_id"]
            for row in con.execute(
                "SELECT case_id FROM coordination_cases WHERE closed_at IS NOT NULL AND "
                "closed_at>=? ORDER BY closed_at",
                (since,),
            )
        ]
    rated = SQLiteRatings(service.database).rated_subjects("message")
    reports, broken, rest = [], [], []
    for case_id in cases:
        row = case_views(service, case_id=UUID(case_id)) or {}
        broken_texts = {
            m["text"]
            for b in (row.get("checks") or {}).get("broken", [])
            for m in b.get("messages", [])
        }
        for message in case_messages(service, case_id):
            if message["inbound"] or message["id"] is None or message["id"] in rated:
                continue
            item = message | {"case_id": case_id, "order": row.get("order")}
            if message["role"] == "branch_manager":
                reports.append(item)
            elif message["text"] in broken_texts:
                broken.append(item)
            else:
                rest.append(item)
    random.Random(now.date().isoformat()).shuffle(rest)  # steady for the day
    return (reports + broken + rest)[:limit]


# Agreement (T4)


def kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    """Cohen's kappa for two raters' pass/fail answers; None when chance explains everything."""
    if not pairs:
        return None
    n = len(pairs)
    agree = sum(a == b for a, b in pairs) / n
    first = sum(a for a, _ in pairs) / n
    second = sum(b for _, b in pairs) / n
    chance = first * second + (1 - first) * (1 - second)
    return None if chance >= 1 else round((agree - chance) / (1 - chance), 2)


def agreement(service, source: str) -> dict:
    """Per mark: people against the grader, and people against each other."""
    store = SQLiteRatings(service.database)
    by_subject: dict[str, dict[str, dict]] = {}
    for rating in store.latest("message", source=source):
        by_subject.setdefault(rating["subject"], {})[rating["rater"]] = rating
    result = {"source": source, "messages": len(by_subject), "marks": [], "disagreements": []}
    for mark in MARKS:
        with_grader, between = [], []
        for subject, raters in by_subject.items():
            people = {r: v for r, v in raters.items() if not is_grader(r)}
            graders = [v for r, v in raters.items() if is_grader(r)]
            grader = graders[-1] if graders else None
            if grader and not (source == LIVE and mark == "says_what_it_must"):
                for name, rating in people.items():
                    pair = (rating["marks"][mark], grader["marks"][mark])
                    with_grader.append(pair)
                    if pair[0] != pair[1]:
                        result["disagreements"].append(
                            {
                                "subject": subject,
                                "mark": mark,
                                "who": name,
                                "person": pair[0],
                                "other": grader["rater"],
                                "other_says": pair[1],
                                "text": rating.get("text") or grader.get("text"),
                            }  # fmt: skip
                        )
            names = sorted(people)
            for i, first in enumerate(names):
                for second in names[i + 1 :]:
                    between.append((people[first]["marks"][mark], people[second]["marks"][mark]))
        result["marks"].append(
            {
                "mark": mark,
                "with_grader": _summary(with_grader),
                "between_people": _summary(between),
                "grader_compared": not (source == LIVE and mark == "says_what_it_must"),
            }
        )
    return result


def _summary(pairs: list[tuple[bool, bool]]) -> dict:
    agree = sum(a == b for a, b in pairs)
    return {
        "pairs": len(pairs),
        "agree": agree,
        "share": round(100 * agree / len(pairs)) if pairs else None,
        "kappa": kappa(pairs),
    }


def case_problems(database, start: datetime, end: datetime) -> list[dict]:
    """Ticks given in [start, end): how many cases each problem was marked on (Insights)."""
    counts: dict[str, set[str]] = {}
    for rating in SQLiteRatings(database).latest("case", source=LIVE):
        at = datetime.fromisoformat(rating["at"])
        if not (start <= at < end):
            continue
        for problem in rating["problems"]:
            counts.setdefault(problem, set()).add(rating["subject"])
    return sorted(
        ({"problem": p, "reads": PROBLEMS[p], "cases": len(c)} for p, c in counts.items()),
        key=lambda row: (-row["cases"], row["problem"]),
    )


def view(service) -> dict:
    store = SQLiteRatings(service.database)
    return {
        "live": agreement(service, LIVE),
        "calibration": agreement(service, CALIBRATION),
        "recent": list(reversed(store.latest("message", source=LIVE)))[:20],
        "cases": list(reversed(store.latest("case", source=LIVE)))[:20],
    }


# The grader on rated real messages (T4, paid)


def items_for(service, message_ids: list[str]) -> list[dict]:
    """Grader items for these agent messages, each with its case's earlier messages."""
    from wasel_runtime.evaluation import grader

    found = []
    by_case: dict[str, list[str]] = {}
    for message_id in message_ids:
        case_id = message_case(service, message_id)
        if case_id:
            by_case.setdefault(case_id, []).append(message_id)
    for case_id, wanted in by_case.items():
        messages = case_messages(service, case_id)
        transcript = [
            {
                "who": (f"{m['role']} said" if m["inbound"] else f"To {m['role']}"),
                "text": m["text"],
                "at": m["at"].isoformat(),
            }  # fmt: skip
            for m in messages
        ]
        items = grader._items_from_transcript(
            transcript, source_prefix=f"case:{case_id}", story_name="", try_num=None,
            story_doc=None,
        )  # fmt: skip
        outbound = [m["id"] for m in messages if not m["inbound"]]
        for message_id, item in zip(outbound, items, strict=True):
            if message_id in wanted:
                found.append(item | {"id": message_id, "case_id": case_id})
    return found


async def grade_rated(service, wording_grader) -> dict:
    """Grade every rated real message the current rubric has not graded yet."""
    from wasel_runtime.evaluation.grader import RUBRIC_VERSION

    store = SQLiteRatings(service.database)
    rater = f"{GRADER}{RUBRIC_VERSION}"
    done = {r["subject"] for r in store.latest("message", source=LIVE) if r["rater"] == rater}
    wanted = sorted(store.rated_subjects("message") - done)
    wanted = [m for m in wanted if message_case(service, m)]
    graded, cost, errors = 0, 0.0, 0
    for item in items_for(service, wanted):
        result = await wording_grader.grade_one(item)
        cost += float(result["cost_usd"])
        if result["marks"] is None:
            errors += 1
            continue
        store.add(
            kind="message",
            subject=item["id"],
            source=LIVE,
            rater=rater,
            at=service.clock().isoformat(),
            payload={
                "case_id": item["case_id"],
                "marks": {m: result["marks"][m]["passed"] for m in MARKS},
                "faults": {
                    m: result["marks"][m]["fault"]
                    for m in MARKS
                    if not result["marks"][m]["passed"]
                },  # fmt: skip
                "reasons": {m: result["marks"][m]["reason"] for m in MARKS},
                "text": item["text"],
            },
        )
        graded += 1
    return {"graded": graded, "errors": errors, "usd": round(cost, 6), "asked": len(wanted)}


# Importing the calibration set (T5)


def import_calibration(database, ratings_csv: Path, grades_json: Path, *, at: str) -> dict:
    """The 30 calibration ratings and the grader's marks on the same messages, as source
    `calibration`. Importing twice adds nothing new to the counts (latest per rater counts)."""
    store = SQLiteRatings(database)
    grades = json.loads(Path(grades_json).read_text(encoding="utf-8"))
    texts = {g["id"]: g for g in grades["results"]}
    people = 0
    with open(ratings_csv, encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            marks = {m: row[m].strip().lower() == "p" for m in MARKS}
            graded = texts.get(row["id"], {})
            store.add(
                kind="message",
                subject=f"calibration:{row['id']}",
                source=CALIBRATION,
                rater="calibration set (owner, partly delegated)",
                at=at,
                payload={
                    "marks": marks,
                    "faults": {},
                    "note": row.get("note") or None,
                    "text": graded.get("text"),
                    "recipient": row["recipient"],
                    "story": row["story"],
                },  # fmt: skip
            )
            people += 1
    machine = 0
    for graded in grades["results"]:
        if not graded.get("marks"):
            continue
        store.add(
            kind="message",
            subject=f"calibration:{graded['id']}",
            source=CALIBRATION,
            rater=f"{GRADER}{grades['rubric_version']}",
            at=at,
            payload={
                "marks": {m: graded["marks"][m]["passed"] for m in MARKS},
                "faults": {
                    m: graded["marks"][m].get("fault")
                    for m in MARKS
                    if not graded["marks"][m]["passed"]
                },  # fmt: skip
                "text": graded.get("text"),
            },
        )
        machine += 1
    return {"people": people, "grader": machine}


def main(argv=None) -> int:
    from wasel_core.memory.database import SQLiteDatabase
    from wasel_runtime.settings import load_settings

    cli = argparse.ArgumentParser(prog="python -m wasel_runtime.ratings")
    commands = cli.add_subparsers(dest="command", required=True)
    grade = commands.add_parser("grade", help="grade rated real messages (PAID)")
    grade.add_argument("--live", action="store_true", help="required: makes paid calls")
    grade.add_argument("--grader-settings", type=Path,
                       default=Path("examples/scorecard-grader.toml"))  # fmt: skip
    grade.add_argument("--env-file", type=Path, default=Path(".env"))
    importing = commands.add_parser("import-calibration")
    importing.add_argument("--ratings", type=Path, required=True)
    importing.add_argument("--grades", type=Path, required=True)
    for command in (grade, importing):
        command.add_argument("--settings", type=Path, required=True)
    args = cli.parse_args(argv)
    settings = load_settings(args.settings)
    database = SQLiteDatabase(settings.application_database, dataset="synthetic")
    if args.command == "import-calibration":
        from datetime import UTC

        print(import_calibration(database, args.ratings, args.grades,
                                 at=datetime.now(UTC).isoformat()))  # fmt: skip
        return 0
    if not args.live:
        print("A grader run makes paid calls: add --live to confirm.", file=sys.stderr)
        return 2
    from types import SimpleNamespace

    from wasel_runtime.evaluation import runner
    from wasel_runtime.evaluation.__main__ import _credentials
    from wasel_runtime.evaluation.grader import WordingGrader
    from wasel_runtime.geography.settings import load_geo_settings

    _credentials(args.env_file)
    folder = Path("data/evaluation/ratings")
    grader_file = runner.settings_copy(args.grader_settings, folder, "grader.toml")
    from datetime import UTC

    service = SimpleNamespace(database=database, settings=settings, tracing=None,
                              clock=lambda: datetime.now(UTC))  # fmt: skip
    print(asyncio.run(grade_rated(service, WordingGrader(load_geo_settings(grader_file)))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
