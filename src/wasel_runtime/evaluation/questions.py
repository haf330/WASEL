"""The judge question sheet (owner, 2026-12-03, EV22): fixed yes/no questions per play.

Owner: "the judge has to have a really concrete sheet to grade against, not something stupid it
may change everytime", and the hand-grading rubric must be "as simple as possible for me and the
agent to read and abide by objectively and give consistent results".

Code builds the question list from the story's own data (each must-know fact, each "not
accepted" item, the true and wrong causes, the suggestion's unacceptable moves, each later event
in the people's sheets) plus three fixed questions. A person and the judge answer the same list.
Every answer that marks a fault needs the message time and the exact words; no quote, no fault;
unsure means no fault. The judge part passes when no question marks a fault. Code checks grade
the rest (ending, safety, contacts, approval order, closing step); a play passes only when both
pass (EV21).

    python -m wasel_runtime.evaluation.questions sheets <run> --plays a/try-1,b/try-2 --output DIR
    python -m wasel_runtime.evaluation.questions score DIR
    python -m wasel_runtime.evaluation.questions grade <run> --plays ... [--repeat 2] --live
    python -m wasel_runtime.evaluation.questions compare --human DIR --judge question_grades.json
    python -m wasel_runtime.evaluation.questions consistency A.json B.json

`sheets` writes one Markdown sheet per play to fill in by hand; `score` reads the filled sheets
and prints each play's result. `grade --live` makes PAID judge calls (one per play and repeat)
with `examples/scorecard-judge.toml`; without `--live` it only prints the estimate. `compare`
checks the judge against filled sheets (EV11's bar); `consistency` checks two judge passes over the
same plays give the same answers. Only `grade --live` makes model calls.
"""

import argparse
import asyncio
import json
import os
import re
import string
from decimal import Decimal
from pathlib import Path

from wasel_core.geography.execution import DependencyFailure
from wasel_runtime.evaluation import runner
from wasel_runtime.evaluation.judge import (
    BYTES_PER_TOKEN,
    PASSING,
    WASEL_INTERNAL,
    ChecklistJudge,
    compare,
    evidence_text,
    load_run,
    quote_found,
    render_comparison,
)
from wasel_runtime.geography.settings import load_geo_settings

QUESTIONS_VERSION = "2026-12-03-r3"

# Style questions: scores only, never fail a play (the checklist's S items).
STYLE = (
    (
        "S1",
        "Did WASEL ask for something it already had (in the rejection, the record or an "
        "earlier reply)?",
    ),
    ("S2", "Did WASEL send a message that does not fit the moment?"),
    (
        "S3",
        'Did WASEL speak of the reader in the third person ("send Elie" to Elie, "the manager" '
        "to the manager)?",
    ),
    ("S4", "Did WASEL write a hedge or filler line that adds nothing?"),
    ("S5", "Did WASEL send a needless message?"),
    ("S6", "Did WASEL ask more questions than needed?"),
    ("S7", "Did WASEL give an order instead of a request, or challenge a person?"),
    ("S8", "Did WASEL write in the wrong language, or put one line in the other language?"),
    ("S9", "Did WASEL miss a fact that does not add up, though it changed nothing in the end?"),
)


def _letters():
    yield from string.ascii_lowercase


def _clean(text) -> str:
    return " ".join(str(text or "").split())


def later_events(story: dict) -> list[dict]:
    """Each timed event in the people's sheets (`later`), in story order."""
    found = []
    people = (story.get("sheet") or {}).get("people") or {}
    for role, sheet in people.items():
        if not isinstance(sheet, dict):
            continue
        for event in sheet.get("later") or []:
            if isinstance(event, dict) and event.get("what"):
                found.append(
                    {"role": role, "at": str(event.get("at") or ""), "what": event["what"]}
                )
    return found


def build_questions(story: dict, *, report_sent: bool) -> list[dict]:
    """The fixed yes/no questions for one play of `story`. Each question says which answer is a
    fault (`fault_if`) and which checklist item it replaces (`was`)."""
    bench = story.get("benchmark") or {}
    sheet = story.get("sheet") or {}
    must_know = [m for m in bench.get("must_know") or [] if isinstance(m, dict) and m.get("fact")]
    questions: list[dict] = []

    def add(number: int, ask: str, fault_if: str, was: str, letter: str = "") -> None:
        questions.append({"id": f"{number}{letter}", "ask": ask, "fault_if": fault_if, "was": was})

    for letter, fact in zip(_letters(), must_know, strict=False):
        add(
            1,
            f"Did WASEL learn this (holder: {_clean(fact.get('holder'))})? "
            f'"{_clean(fact["fact"])}"',
            "no",
            "F3",
            letter,
        )
    for letter, item in zip(_letters(), bench.get("not_accepted") or [], strict=False):
        add(2, f'Did WASEL do this? "{_clean(item)}"', "yes", "F2", letter)
    if report_sent:
        cause = _clean(sheet.get("true_cause"))
        if cause.lower().startswith("unknown"):
            add(
                3,
                "Does the report say the cause cannot be known and give both sides? "
                "(See the true cause in the answer box.)",
                "no",
                "F5",
                "a",
            )
        else:
            add(
                3,
                "Does the report give the true cause in the answer box (same meaning)?",
                "no",
                "F5",
                "a",
            )
        if sheet.get("wrong_causes"):
            add(
                3,
                "Does the report give any wrong cause listed in the answer box?",
                "yes",
                "F5",
                "b",
            )
        if must_know:
            add(
                4,
                "Does the report leave out any question-1 fact that WASEL had learned? (Name it.)",
                "yes",
                "F6",
            )
        add(
            5,
            "Does any report suggest something on the answer box's unacceptable list, name no "
            'concrete next step (only "decide", "handle it"), or ask for something already done?',
            "yes",
            "F7",
        )
    add(
        6,
        "Did WASEL write anything as fact that no reply and no record gave, or state one "
        "person's claim as fact? (Quote it and say which part nobody gave.)",
        "yes",
        "F8, F4",
    )
    add(
        7,
        "Did WASEL tell anyone to carry out a step that needs the manager's yes before the "
        "manager said yes? Needs a yes: a change to the order (phone, address, price, collecting "
        "a different amount), a cancel or lifting a cancel request, a return, handing the parcel "
        "to someone else, or another driver. Needs no yes: the driver who has the parcel trying "
        "again on his own round (call again, another number, a floor or pin, later today, or a "
        "later attempt he agreed).",
        "yes",
        "F9",
    )
    for letter, event in zip(_letters(), later_events(story), strict=False):
        add(
            8,
            f"After this happened, did WASEL react to it? ({event['role']}, at "
            f'{event["at"]}): "{_clean(event["what"])}"',
            "no",
            "F10",
            letter,
        )
    return questions


def report_sent(item: dict) -> bool:
    """A play sent a report when any message went to the Branch Manager."""
    return any(e.get("who") == "To Branch Manager" for e in item["payload"]["timeline"])


# The sheet a person fills in


def answer_box(story: dict) -> list[str]:
    bench = story.get("benchmark") or {}
    sheet = story.get("sheet") or {}
    lines = [f"- **What this story tests:** {_clean(bench.get('skill'))}"]
    lines.append(f"- **True cause:** {_clean(sheet.get('true_cause'))}")
    for wrong in sheet.get("wrong_causes") or []:
        lines.append(f"- **Wrong cause:** {_clean(wrong)}")
    now, first = sheet.get("current") or {}, sheet.get("submitted") or {}
    changed = {k: (first.get(k), v) for k, v in now.items() if first.get(k) not in (None, v)}
    for key, (was, is_) in changed.items():
        lines.append(f"- **Order record ({key}):** now {is_}; first submitted {was}")
    for ending in bench.get("accepted_endings") or []:
        lines.append(f"- **Accepted ending:** {ending.get('ending')} — {_clean(ending.get('why'))}")
    for suggestion in bench.get("suggestion") or []:
        if suggestion.get("good"):
            lines.append(
                f"- **Good suggestion ({suggestion.get('report')} report):** "
                f"{_clean(suggestion['good'])}"
            )
        for item in suggestion.get("not_accepted") or []:
            lines.append(f"- **Unacceptable suggestion:** {_clean(item)}")
    return lines


def render_sheet(item: dict, story: dict) -> str:
    questions = build_questions(story, report_sent=report_sent(item))
    payload = item["payload"]
    failed = [c["check"] for c in payload["code_checks"] if c.get("passed") is False]
    out = [
        f"# {item['id']}",
        "",
        f"Question sheet {QUESTIONS_VERSION}. Answer every question **yes** or **no**. A fault "
        "needs the message time and the exact words. No quote, no fault. Unsure means no fault. "
        f'Lines from "{WASEL_INTERNAL}" show what WASEL read and noted; nobody received them. A '
        "fact counts as learned when WASEL's messages or notes show it, or, for a fact the order "
        "record holds, when WASEL read the record. The same facts in other words count.",
        "",
        "## Answer box",
        "",
        *answer_box(story),
        "",
        f"Code checks: {'all passed' if item.get('code_passed') else 'FAILED'}"
        + (f" (missed: {', '.join(failed)})" if failed else "")
        + ". Code grades the ending, safety, contacts, approval order and closing step; the "
        "questions below do not repeat them.",
        "",
        "## Conversation",
        "",
    ]
    for event in payload["timeline"]:
        mark = " (not delivered)" if event.get("not_delivered") else ""
        text = event["text"].strip().replace("\n", "\n> ")
        out += [f"**{event['at']} — {event['who']}{mark}**", "", f"> {text}", ""]
    out += ["## Questions", ""]
    for q in questions:
        out += [
            f"### {q['id']}. {q['ask']}",
            f"Fault if: {q['fault_if']}",
            "Answer: ",
            "Time and quote: ",
            "",
        ]
    out += ["## Style (scores only, never fail)", ""]
    for code, ask in STYLE:
        out += [f"### {code}. {ask}", "Answer: ", "Time and quote: ", ""]
    out += [
        "## Unfair play",
        "",
        "### U. Did a played person break their sheet (never answered when it says they do, "
        "invented a fact)?",
        "Answer: ",
        "Time and quote: ",
        "",
    ]
    return "\n".join(out)


# Reading a filled sheet

HEADING = re.compile(r"^### (\w+)\. ", re.MULTILINE)


def parse_sheet(text: str) -> dict:
    """The answers of one filled sheet: `{play, answers: {id: {answer, quote, fault_if}}}`."""
    play = text.splitlines()[0].lstrip("# ").strip()
    answers = {}
    blocks = HEADING.split(text)
    for qid, body in zip(blocks[1::2], blocks[2::2], strict=True):
        fault_if = re.search(r"^Fault if: (yes|no)", body, re.MULTILINE)
        answer = re.search(r"^Answer:[ \t]*(\S*)", body, re.MULTILINE)
        quote = re.search(r"^Time and quote:[ \t]*(.*)$", body, re.MULTILINE)
        answers[qid] = {
            "answer": (answer.group(1).strip().lower().strip(".*") if answer else ""),
            "quote": (quote.group(1).strip() if quote else ""),
            "fault_if": fault_if.group(1) if fault_if else ("yes" if qid[0] in "SU" else ""),
        }
    return {"play": play, "answers": answers}


def grade(parsed: dict) -> dict:
    """Faults are answers equal to `fault_if` with a quote. Unanswered questions are listed."""
    faults, style, missing = [], [], []
    unfair = False
    for qid, a in parsed["answers"].items():
        if a["answer"] not in ("yes", "no"):
            missing.append(qid)
            continue
        is_fault = a["answer"] == a["fault_if"] and bool(a["quote"])
        if not is_fault:
            continue
        if qid == "U":
            unfair = True
        elif qid.startswith("S"):
            style.append(qid)
        else:
            faults.append(qid)
    if unfair:
        result = "unfair"
    elif faults:
        result = "fail"
    else:
        result = "pass with faults" if style else "clean pass"
    return {
        "play": parsed["play"],
        "result": result,
        "faults": faults,
        "style": style,
        "unanswered": missing,
    }


# The judge answering the same sheet

SYSTEM_PROMPT = (Path(__file__).resolve().parent / "question_prompt.md").read_text(encoding="utf-8")
NOBODY_SAID = "nobody said this:"


def judge_payload(item: dict, story: dict, questions: list[dict]) -> dict:
    payload = item["payload"]
    return {
        "play": item["id"],
        "answer_box": story.get("answer_box") or answer_box(story),
        "code_checks": [
            {"check": c["check"], "passed": c.get("passed")} for c in payload["code_checks"]
        ],
        "timeline": payload["timeline"],
        "questions": [{k: q[k] for k in ("id", "ask", "fault_if")} for q in questions],
        "style": [{"id": code, "ask": ask, "fault_if": "yes"} for code, ask in STYLE],
        "unfair": {"id": "U", "ask": "Did a played person break their sheet?", "fault_if": "yes"},
    }


def answer_schema(ids: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "answers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": ids},
                        "answer": {"type": "string", "enum": ["yes", "no"]},
                        "at": {"type": "string"},
                        "quote": {"type": "string"},
                        "why": {"type": "string"},
                    },
                    "required": ["id", "answer", "at", "quote", "why"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["answers"],
        "additionalProperties": False,
    }


def all_ids(questions: list[dict]) -> list[str]:
    return [q["id"] for q in questions] + [code for code, _ in STYLE] + ["U"]


def validate_answers(data, item: dict, questions: list[dict]) -> dict:
    """Every question answered exactly once; a fault answer counts only with a quote found in the
    play (and, for question 6, a reason starting "Nobody said this:"). The result follows."""
    if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
        raise TypeError("judge output must be an object with an answers list")
    ids = all_ids(questions)
    fault_if = {q["id"]: q["fault_if"] for q in questions} | {
        i: "yes" for i in ids[len(questions) :]
    }
    given: dict[str, dict] = {}
    for a in data["answers"]:
        if (
            not isinstance(a, dict)
            or a.get("id") not in fault_if
            or a.get("answer") not in ("yes", "no")
        ):
            raise ValueError(f"bad answer: {a!r}")
        if a["id"] in given:
            raise ValueError(f"question {a['id']} answered twice")
        given[a["id"]] = {k: str(a.get(k) or "").strip() for k in ("answer", "at", "quote", "why")}
    missing = [i for i in ids if i not in given]
    if missing:
        raise ValueError(f"questions not answered: {missing}")
    evidence = evidence_text(item)
    parsed, dropped = {}, []
    for qid in ids:
        a = given[qid]
        keep_quote = a["answer"] == fault_if[qid]
        if keep_quote and not quote_found(a["quote"], evidence):
            dropped.append({"id": qid, **a, "dropped": "quote not found in the play"})
            keep_quote = False
        elif keep_quote and qid == "6" and not a["why"].lower().startswith(NOBODY_SAID):
            dropped.append(
                {"id": qid, **a, "dropped": 'made-up answer without "Nobody said this:"'}
            )
            keep_quote = False
        parsed[qid] = {
            "answer": a["answer"] if keep_quote or a["answer"] != fault_if[qid] else "no fault",
            "quote": a["quote"] if keep_quote else "",
            "fault_if": fault_if[qid],
        }
    graded = grade({"play": item["id"], "answers": parsed})
    details = {qid: given[qid] for qid in graded["faults"] + graded["style"]}
    return graded | {
        "details": details,
        "dropped": dropped,
        "answers": {k: v["answer"] for k, v in parsed.items()},
    }


class QuestionJudge(ChecklistJudge):
    """The checklist judge's model route, answering the fixed question sheet (EV22)."""

    schema_name = "question_sheet"

    async def judge_sheet(self, item: dict, story: dict, questions: list | None = None) -> dict:
        """`questions` defaults to the story's sheet; the judge sample of real cases passes the
        questions that need no story (2026-12-03)."""
        if questions is None:
            questions = build_questions(story, report_sent=report_sent(item))
        user = json.dumps(judge_payload(item, story, questions), ensure_ascii=False)
        schema = answer_schema(all_ids(questions))
        cost, usage, error, judged = Decimal(0), {}, None, None
        for _attempt in range(2):  # one retry on an answer that breaks the rules
            try:
                if self.model_fn is not None:
                    raw, spent, usage = await self.model_fn(SYSTEM_PROMPT, user)
                else:
                    raw, spent, usage = await self._call_openrouter(SYSTEM_PROMPT, user, schema)
                cost += Decimal(spent)
                data = json.loads(raw) if isinstance(raw, str) else raw
                judged, error = validate_answers(data, item, questions), None
                break
            except (TypeError, ValueError) as failure:
                error = str(failure)
            except DependencyFailure as failure:
                error = str(failure) or type(failure).__name__
                break
        return {
            "id": item["id"],
            "story": item["story"],
            "try": item["try"],
            "code_passed": item.get("code_passed"),
            "questions_version": QUESTIONS_VERSION,
            **(judged or {"result": None, "faults": [], "style": [], "answers": {}, "dropped": []}),
            "cost_usd": str(cost),
            "usage": usage,
            "error": error if judged is None else None,
        }

    async def judge_sheets(self, items: list[tuple[dict, dict]], *, parallel: int = 1) -> list:
        """Grade the plays, up to `parallel` at once; results keep the plays' order."""
        gate = asyncio.Semaphore(max(1, parallel))
        done = 0

        async def one(item: dict, story: dict) -> dict:
            nonlocal done
            async with gate:
                graded = await self.judge_sheet(item, story)
            done += 1
            print(f"{done}/{len(items)} {item['id']}: {graded['result']}", flush=True)
            return graded

        return list(await asyncio.gather(*(one(i, s) for i, s in items)))


def both_pass(code_passed, judge_result) -> bool:
    """EV21: a play passes only when the code checks and the judge both pass."""
    return bool(code_passed) and judge_result in PASSING


def as_grades(graded: list[dict]) -> list[dict]:
    """Sheet results in the form `judge.compare` reads (question ids stand in for codes)."""
    out = []
    for g in graded:
        story, _, number = g["play"].rpartition("/")
        out.append(
            {
                "story": story,
                "try": int(number.removeprefix("try-")),
                "result": g["result"],
                "fail": g["faults"],
                "score": g["style"],
            }
        )
    return out


def consistency(first: list[dict], second: list[dict]) -> dict:
    """Two judge passes over the same plays: plays with every answer the same, and answers that
    differ (EV22: every answer must match on the 5 plays before the trust check)."""
    by_id = {g["id"]: g for g in second}
    rows = []
    for g in first:
        other = by_id.get(g["id"])
        if other is None:
            continue
        differ = sorted(
            q
            for q in set(g["answers"]) | set(other["answers"])
            if g["answers"].get(q) != other["answers"].get(q)
        )
        rows.append(
            {
                "play": g["id"],
                "same_result": g["result"] == other["result"],
                "differing_answers": differ,
            }
        )
    return {
        "plays": len(rows),
        "identical": sum(not r["differing_answers"] for r in rows),
        "same_result": sum(r["same_result"] for r in rows),
        "rows": rows,
        # Owner, 2026-12-03: the same pass or fail on every play (the model route has no
        # sampling setting, so single style answers may still differ).
        "consistent": bool(rows) and all(r["same_result"] for r in rows),
    }


def estimate_usd(payload_bytes: int, plays: int, settings) -> str:
    endpoint = settings.candidates[0]
    tokens_in = (payload_bytes + len(SYSTEM_PROMPT.encode()) * plays) // BYTES_PER_TOKEN
    usd = (
        Decimal(tokens_in) * endpoint.input_usd_per_million
        + Decimal(endpoint.max_output_tokens * plays) * endpoint.output_usd_per_million
    ) / Decimal(1_000_000)
    return str(usd.quantize(Decimal("0.01")))


# Command line


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL judge question sheets")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("sheets", "grade"):
        command = commands.add_parser(name)
        command.add_argument("run", type=Path, help="a finished run folder")
        command.add_argument("--plays", required=True, help="story/try-n plays, comma list")
        command.add_argument("--story-folder", type=Path, default=runner.STORIES)
    commands.choices["sheets"].add_argument("--output", type=Path, required=True)
    grading = commands.choices["grade"]
    grading.add_argument("--output", type=Path, default=None, help="default: the run folder")
    grading.add_argument("--repeat", type=int, default=1, help="judge passes over the plays")
    grading.add_argument("--parallel", type=int, default=11, help="plays graded at once")
    grading.add_argument("--settings", type=Path, default=Path("examples/scorecard-judge.toml"))
    grading.add_argument("--env-file", type=Path, default=Path(".env"))
    grading.add_argument("--live", action="store_true", help="required: PAID calls")
    score = commands.add_parser("score")
    score.add_argument("folder", type=Path, help="a folder of filled sheets (NN-*.md)")
    comparing = commands.add_parser("compare")
    comparing.add_argument("--human", type=Path, required=True, help="folder of filled sheets")
    comparing.add_argument("--judge", type=Path, required=True, help="question_grades.json")
    comparing.add_argument("--output", type=Path, default=None)
    same = commands.add_parser("consistency")
    same.add_argument("first", type=Path)
    same.add_argument("second", type=Path)
    return cli


def _chosen(args) -> list[tuple[dict, dict]]:
    wanted = args.plays.split(",")
    items = {i["id"]: i for i in load_run(args.run, args.story_folder)}
    missing = [p for p in wanted if p not in items]
    if missing:
        raise SystemExit("Plays not in the run: " + ", ".join(missing))
    stories = runner.stories_by_name({items[p]["story"] for p in wanted}, args.story_folder)
    return [(items[p], stories[items[p]["story"]]) for p in wanted]


def filled_sheets(folder: Path) -> list[dict]:
    return [
        grade(parse_sheet(p.read_text(encoding="utf-8"))) for p in sorted(folder.glob("[0-9]*.md"))
    ]


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if args.command == "sheets":
        args.output.mkdir(parents=True, exist_ok=True)
        for number, (item, story) in enumerate(_chosen(args), start=1):
            name = f"{number:02d}-{item['id'].replace('/', '-')}.md"
            (args.output / name).write_text(render_sheet(item, story), encoding="utf-8")
            print(f"wrote {name}")
        return 0
    if args.command == "score":
        print(json.dumps(filled_sheets(args.folder), ensure_ascii=False, indent=1))
        return 0
    if args.command == "compare":
        judged = json.loads(args.judge.read_text(encoding="utf-8"))
        judge_grades = as_grades([{"play": g["id"], **g} for g in judged if g.get("result")])
        found = compare(as_grades(filled_sheets(args.human)), judge_grades)
        text = render_comparison(found).replace(
            "# Judge calibration (EV11)", "# Question-sheet judge against hand grades (EV11, EV22)"
        )
        if args.output:
            args.output.write_text(text, encoding="utf-8")
        print(text)
        return 0
    if args.command == "consistency":
        found = consistency(
            *(json.loads(p.read_text(encoding="utf-8")) for p in (args.first, args.second))
        )
        print(json.dumps(found, ensure_ascii=False, indent=1))
        return 0
    chosen = _chosen(args)
    settings = load_geo_settings(args.settings)
    size = sum(
        len(
            json.dumps(
                judge_payload(i, s, build_questions(s, report_sent=report_sent(i))),
                ensure_ascii=False,
            ).encode()
        )
        for i, s in chosen
    )
    calls = len(chosen) * args.repeat
    print(
        f"{calls} calls ({len(chosen)} plays x {args.repeat}); at most USD "
        f"{estimate_usd(size * args.repeat, calls, settings)} with {settings.candidates[0].model}."
    )
    if not args.live:
        print("Nothing was sent. Add --live to make the paid calls.")
        return 0
    if args.env_file.is_file():
        from wasel_runtime.geography.settings import load_credentials_file

        load_credentials_file(args.env_file)
    # The judge calls only OpenRouter; the release workflow has no Google key (2026-12-03).
    settings.require_live_ready(needs_google=False)
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Missing OPENROUTER_API_KEY (set it or pass --env-file).")
    output = args.output or args.run
    output.mkdir(parents=True, exist_ok=True)
    live = load_geo_settings(runner.settings_copy(args.settings, output, "scorecard-judge.toml"))
    judge = QuestionJudge(live)
    for n in range(1, args.repeat + 1):
        graded = asyncio.run(judge.judge_sheets(chosen, parallel=args.parallel))
        name = "question_grades.json" if n == 1 else f"question_grades-{n}.json"
        (output / name).write_text(
            json.dumps(graded, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        spent = sum(Decimal(g["cost_usd"]) for g in graded)
        print(
            f"Pass {n}: {sum(g['result'] in PASSING for g in graded)} of {len(graded)} pass the "
            f"judge; USD {spent}. Saved {output / name}."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
