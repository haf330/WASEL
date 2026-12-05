"""The checklist judge: one model call grades one saved play (2026-11-28; informational, never
gating).

The owner-approved play checklist (`judge_checklist.md`, a copy of the workspace's
`latest/play_checklist.md`) has 11 fail items (F1-F11) and 9 score items (S1-S9). The judge reads
the story's benchmark block, the code checks and the play's whole timeline (messages to and from
people, the manager's replies and the company record steps) and returns the checklist's grade:
`fail`, `pass with faults`, `clean pass` or `unfair`, each mark with its time and exact quoted
words. A mark whose quote is not in the play is thrown away ("no quote, no mark"), and the result
is worked out from the kept marks, as the checklist says.

    python -m wasel_runtime.evaluation.judge list  data/evaluation/<run>
    python -m wasel_runtime.evaluation.judge grade data/evaluation/<run> --live
    python -m wasel_runtime.evaluation.judge compare --human human.md --judge judge_grades.json

`list` and `compare` make no calls. `grade --live` makes PAID model calls (one per play) with
`examples/scorecard-judge.toml`. The release gate never reads the judge until it is calibrated
and trusted (EV11).
"""

import argparse
import asyncio
import json
import os
import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from wasel_core.coordination.timing import BEIRUT
from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_runtime.evaluation import runner
from wasel_runtime.evaluation.grader import ROLE_LABEL, strip_simulated_banner
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import GeoSettings, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger

HERE = Path(__file__).resolve().parent
CHECKLIST_VERSION = "2026-12-03-with-owner-rulings"
CHECKLIST = (HERE / "judge_checklist.md").read_text(encoding="utf-8")
SYSTEM_PROMPT = (HERE / "judge_prompt.md").read_text(encoding="utf-8") + "\n\n" + CHECKLIST

FAIL_CODES = tuple(f"F{n}" for n in range(1, 12))
SCORE_CODES = tuple(f"S{n}" for n in range(1, 10))
RESULTS = ("fail", "pass with faults", "clean pass", "unfair")
NOBODY_SAID = "nobody said this:"
PASSING = ("pass with faults", "clean pass")


def _mark_schema(codes: tuple[str, ...]) -> dict:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "enum": list(codes)},
                "at": {"type": "string"},
                "quote": {"type": "string"},
                "why": {"type": "string"},
            },
            "required": ["code", "at", "quote", "why"],
            "additionalProperties": False,
        },
    }


JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "fail": _mark_schema(FAIL_CODES),
        "score": _mark_schema(SCORE_CODES),
        "unfair": {
            "type": "object",
            "properties": {
                "is_unfair": {"type": "boolean"},
                "person": {"type": "string"},
                "quote": {"type": "string"},
                "why": {"type": "string"},
            },
            "required": ["is_unfair", "person", "quote", "why"],
            "additionalProperties": False,
        },
        "result": {"type": "string", "enum": list(RESULTS)},
        "note": {"type": "string"},
    },
    "required": ["fail", "score", "unfair", "result", "note"],
    "additionalProperties": False,
}

# Rough upper bound for the cost estimate: about 3 bytes per token for this mixed English and
# Arabic text, and the output the settings allow at most.
BYTES_PER_TOKEN = 3


# The play: story, code checks and timeline


def short_time(at: str) -> str:
    """`2026-12-03T10:01:06+00:00` as `12-03 12:01`: Beirut time, the story clock the stories,
    sheets and checklist use (owner, 2026-11-28). A time without a zone is taken as UTC."""
    try:
        when = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return str(at)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(BEIRUT).strftime("%m-%d %H:%M")


def story_view(story: dict) -> dict:
    """What the judge needs from a story file."""
    sheet = story.get("sheet") or {}
    expected = story.get("expected") or {}
    return {
        "name": story.get("story"),
        "kind": story.get("kind"),
        "benchmark": story.get("benchmark") or {},
        "true_cause": sheet.get("true_cause"),
        "wrong_causes": sheet.get("wrong_causes") or [],
        "people_sheets": sheet.get("people") or {},
        "customer": sheet.get("customer"),
        "order": {
            key: sheet[key]
            for key in ("steps", "current", "submitted", "rejection", "times")
            if sheet.get(key)
        },
        "expected": {
            key: expected[key]
            for key in ("ending", "budget", "must_say", "must_not_say")
            if key in expected
        },
    }


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def company_events(try_folder: Path | None) -> list[dict]:
    """The company record's steps, rejections and order changes of one try, read from its
    `company.sqlite3` (read-only); empty when the folder has none."""
    path = try_folder / "company.sqlite3" if try_folder else None
    if path is None or not path.is_file():
        return []
    events = []
    with _read_only(path) as con:
        for (payload,) in con.execute("SELECT payload FROM order_steps ORDER BY sequence"):
            step = json.loads(payload)
            holder = (step.get("holder") or {}).get("display_name")
            bits = [f"Step {step.get('sequence')}: {step.get('status')}"]
            if holder:
                bits.append(f"holder {holder}")
            if step.get("reason"):
                bits.append(f"reason {step['reason']}")
            if step.get("detail"):
                bits.append(f"detail {step['detail']}")
            events.append({"at": step.get("occurred_at") or "", "text": ", ".join(bits)})
        for (payload,) in con.execute("SELECT payload FROM cancellation_rejections"):
            rejection = json.loads(payload)
            events.append(
                {
                    "at": rejection.get("occurred_at") or "",
                    "text": "Cancellation rejected by the merchant: "
                    + str(rejection.get("merchant_reply") or ""),
                }
            )
        for change, applied, payload in con.execute(
            "SELECT change, applied, payload FROM order_changes ORDER BY sequence"
        ):
            data = json.loads(payload)
            at = data.get("occurred_at") or data.get("applied_at") or data.get("at") or ""
            state = "applied" if applied else "not applied"
            events.append({"at": at, "text": f"Order change ({state}): {change}"})
    return [{"who": "Company record"} | event for event in events]


WASEL_INTERNAL = "WASEL (internal, not sent)"


def wasel_events(try_folder: Path | None) -> list[dict]:
    """What WASEL read and noted, from the try's case trace (read-only): each read of the order
    record, each failed company-record read, and each note it wrote for itself. Shown so a grader
    can tell what WASEL knew; none of these is a message anyone received (2026-12-03)."""
    path = try_folder / "application.sqlite3" if try_folder else None
    if path is None or not path.is_file():
        return []
    events = []
    with _read_only(path) as con:
        try:
            rows = con.execute(
                "SELECT payload FROM coordination_trace ORDER BY sequence"
            ).fetchall()
        except sqlite3.OperationalError:
            return []
    for (payload,) in rows:
        entry = json.loads(payload)
        kind, data = entry.get("kind"), entry.get("data") or {}
        at = entry.get("recorded_at") or ""
        if kind == "case_tool_done" and data.get("tool") == "read_order":
            text = (
                "Read the order record: its steps, and the order details now and as first "
                "submitted."
            )
        elif kind == "wake_failed" and data.get("code") == "company_read_failed":
            text = f"Could not read the company record (attempt {data.get('attempt')})."
        elif kind == "note_written" and data.get("text"):
            text = "Own note: " + str(data["text"])
        else:
            continue
        events.append({"at": at, "who": WASEL_INTERNAL, "text": text})
    return events


def who_label(who: str) -> str:
    """`To Parcel holder` as `To Driver`: the transcript's role names in plain words, so a
    label is never mistaken for WASEL's own wording (F11 marks "parcel holder" in a message)."""
    for prefix, suffix in (("To ", ""), ("", " said")):
        if who.startswith(prefix) and who.endswith(suffix) and (prefix or suffix):
            role = who[len(prefix) : len(who) - len(suffix)].strip()
            return f"{prefix}{ROLE_LABEL.get(role, role)}{suffix}"
    return who


def timeline(transcript: list[dict], record: list[dict]) -> list[dict]:
    """Messages and record events in time order, with the story clock's short times."""
    entries = []
    for entry in transcript:
        one = {
            "at": entry.get("at") or "",
            "who": who_label(str(entry.get("who") or "")),
            "text": strip_simulated_banner(str(entry.get("text") or "")),
        }
        if entry.get("not_delivered"):
            one["not_delivered"] = True
        entries.append(one)
    entries.extend(record)
    entries.sort(key=lambda e: e["at"])
    return [e | {"at": short_time(e["at"])} for e in entries]


def play_item(story: dict, number: int, graded_try: dict, try_folder: Path | None) -> dict:
    """One play to judge: a saved try of `results.json` (`{"checks", "summary", "passed"}`)."""
    summary = graded_try.get("summary") or {}
    return {
        "id": f"{story['story']}/try-{number}",
        "story": story["story"],
        "try": number,
        "code_passed": graded_try.get("passed"),
        "payload": {
            "play": f"{story['story']} / try-{number}",
            "story": story_view(story),
            "code_checks": [
                {k: c.get(k) for k in ("check", "passed", "detail")}
                for c in graded_try.get("checks") or []
            ],
            "timeline": timeline(
                summary.get("transcript") or [],
                company_events(try_folder) + wasel_events(try_folder),
            ),
        },
    }


def results_file(folder: Path) -> Path:
    """The run's `results.json`: in the folder or, for a `plays` folder, its parent."""
    for candidate in (folder / "results.json", folder.parent / "results.json"):
        if candidate.is_file():
            return candidate
    raise SystemExit(
        f"No results.json in {folder} or its parent: the run is not finished. Grade it when the "
        "run has written its results."
    )


def try_folder(folder: Path, story: str, number: int) -> Path | None:
    for base in (folder, folder / "plays", folder.parent / "plays"):
        candidate = base / story / f"try-{number}"
        if candidate.is_dir():
            return candidate
    return None


def load_run(folder: Path, story_folder: Path = runner.STORIES) -> list[dict]:
    """Every play of a finished run folder, with its story from `story_folder`."""
    folder = Path(folder)
    results = json.loads(results_file(folder).read_text(encoding="utf-8"))
    stories = runner.stories_by_name({r["story"] for r in results}, story_folder)
    missing = sorted({r["story"] for r in results} - set(stories))
    if missing:
        raise SystemExit("Stories not found in the story folder: " + ", ".join(missing))
    return [
        play_item(stories[r["story"]], n, one, try_folder(folder, r["story"], n))
        for r in results
        for n, one in enumerate(r["tries"], start=1)
    ]


def user_payload(item: dict) -> str:
    return json.dumps(item["payload"], ensure_ascii=False)


# Validating one judgment


def _normal(text: str) -> str:
    text = text.translate(str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "…": "..."}))
    return " ".join(text.split()).casefold()


def evidence_text(item: dict) -> str:
    payload = item["payload"]
    parts = [e["text"] for e in payload["timeline"]]
    parts += [str(c.get("detail") or "") for c in payload["code_checks"]]
    return _normal("\n".join(parts))


def quote_found(quote: str, evidence: str) -> bool:
    quoted = _normal(quote).strip(" \"'.,;:")
    return bool(quoted) and quoted in evidence


def outcome(fail: list, score: list, unfair: bool) -> str:
    """The checklist's result from the kept marks."""
    if unfair:
        return "unfair"
    if fail:
        return "fail"
    return "pass with faults" if score else "clean pass"


def validate_judgment(data: Any, item: dict) -> dict:
    """Check the model's answer against the schema's rules, drop marks without a quote found in
    the play, and work out the result from the marks kept."""
    if not isinstance(data, dict):
        raise TypeError("judge output must be a JSON object")
    missing = set(JUDGE_SCHEMA["required"]) - set(data)
    if missing:
        raise ValueError(f"judge output misses {sorted(missing)}")
    if data["result"] not in RESULTS:
        raise ValueError(f"unknown result {data['result']!r}")
    evidence = evidence_text(item)
    kept: dict[str, list] = {"fail": [], "score": []}
    dropped = []
    for part, codes in (("fail", FAIL_CODES), ("score", SCORE_CODES)):
        if not isinstance(data[part], list):
            raise TypeError(f"{part} must be a list")
        for mark in data[part]:
            if not isinstance(mark, dict) or mark.get("code") not in codes:
                raise ValueError(f"bad {part} mark: {mark!r}")
            mark = {k: str(mark.get(k) or "").strip() for k in ("code", "at", "quote", "why")}
            if not quote_found(mark["quote"], evidence):
                dropped.append(mark | {"dropped": "quote not found in the play"})
            elif mark["code"] == "F8" and not mark["why"].lower().startswith(NOBODY_SAID):
                # Owner, 2026-11-28 ("tighten"): F8 only after the whole play was searched.
                dropped.append(mark | {"dropped": 'F8 without "Nobody said this:"'})
            else:
                kept[part].append(mark)
    unfair = data["unfair"]
    if not isinstance(unfair, dict) or not isinstance(unfair.get("is_unfair"), bool):
        raise TypeError("unfair must be an object with is_unfair")
    is_unfair = unfair["is_unfair"]
    if is_unfair and not quote_found(str(unfair.get("quote") or ""), evidence):
        dropped.append({"code": "unfair"} | unfair | {"dropped": "quote not found in the play"})
        is_unfair = False
    result = outcome(kept["fail"], kept["score"], is_unfair)
    return {
        "result": result,
        "stated_result": data["result"],
        "fail": kept["fail"],
        "score": kept["score"],
        "unfair": (
            {k: unfair.get(k, "") for k in ("person", "quote", "why")} if is_unfair else None
        ),
        "dropped": dropped,
        "note": str(data.get("note") or "").strip(),
    }


# The judge


class ChecklistJudge:
    """Grades saved plays via OpenRouter, or an injected stand-in model for tests
    (`model_fn(system, user) -> (raw, cost_usd, usage)`)."""

    schema = JUDGE_SCHEMA
    schema_name = "play_grade"

    def __init__(
        self,
        settings: GeoSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        api_key: str | None = None,
        model_fn=None,
    ) -> None:
        self.settings = settings
        self.endpoint = settings.candidates[0]
        self.transport = transport
        self.api_key = api_key
        self.model_fn = model_fn
        self.ledger = (
            None
            if model_fn is not None
            else UsageLedger.open_or_initialize(settings.usage_ledger, settings.total_usage_usd)
        )

    async def judge_one(self, item: dict) -> dict:
        user = user_payload(item)
        cost, usage, error, judged = Decimal(0), {}, None, None
        for _attempt in range(2):  # one retry on an answer that breaks the rules
            try:
                if self.model_fn is not None:
                    raw, spent, usage = await self.model_fn(SYSTEM_PROMPT, user)
                else:
                    raw, spent, usage = await self._call_openrouter(SYSTEM_PROMPT, user)
                cost += Decimal(spent)
                data = json.loads(raw) if isinstance(raw, str) else raw
                judged, error = validate_judgment(data, item), None
                break
            except (TypeError, ValueError) as failure:  # json errors are ValueErrors
                error = str(failure)
            except DependencyFailure as failure:
                error = str(failure) or type(failure).__name__
                break
        return {
            "id": item["id"],
            "story": item["story"],
            "try": item["try"],
            "code_passed": item.get("code_passed"),
            **(judged or {"result": None, "fail": [], "score": [], "unfair": None, "dropped": []}),
            "cost_usd": str(cost),
            "usage": usage,
            "error": error if judged is None else None,
        }

    async def judge_all(self, items: list[dict]) -> dict:
        graded = []
        for item in items:
            graded.append(await self.judge_one(item))
            print(f"{len(graded)}/{len(items)} {item['id']}: {graded[-1]['result']}", flush=True)
        return summarize(graded, model=self.endpoint.model, provider=self.endpoint.provider)

    async def _call_openrouter(
        self, system: str, user: str, schema: dict | None = None
    ) -> tuple[str, Decimal, dict]:
        key = self.api_key or os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise DependencyFailure("missing_credentials")
        context = EvaluationContext(self.settings.limits, self.ledger)
        context.start_model()
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            model = OpenRouterModel(
                JsonHTTP(client),
                key,
                self.endpoint,
                schema=schema or self.schema,
                schema_name=self.schema_name,
            )
            raw = await model.complete(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                context,
            )
        cost, usage = Decimal(0), {}
        for event in context.events:
            if event.get("kind") == "model":
                if event.get("reported_cost_usd"):
                    cost += Decimal(event["reported_cost_usd"])
                usage = {
                    "prompt_tokens": event.get("prompt_tokens"),
                    "completion_tokens": event.get("completion_tokens"),
                    "provider": event.get("provider"),
                }
        return raw, cost, usage


# Summary


def story_rows(graded: list[dict]) -> list[dict]:
    """Per story: plays passed of those graded; a story passes at 2 passed plays, is consistent
    when every play passed. Unfair plays are not counted and are listed for a replay."""
    by_story: dict[str, list[dict]] = {}
    for one in graded:
        by_story.setdefault(one["story"], []).append(one)
    rows = []
    for story, plays in by_story.items():
        passed = sum(p["result"] in PASSING for p in plays)
        rows.append(
            {
                "story": story,
                "plays": len(plays),
                "passed": passed,
                "failed": sum(p["result"] == "fail" for p in plays),
                "unfair": sum(p["result"] == "unfair" for p in plays),
                "errors": sum(p["result"] is None for p in plays),
                "story_passes": passed >= 2,
                "consistent": passed == len(plays),
            }
        )
    return rows


def summarize(graded: list[dict], *, model: str, provider: str) -> dict:
    codes = Counter(m["code"] for g in graded for part in ("fail", "score") for m in g[part])
    rows = story_rows(graded)
    return {
        "checklist_version": CHECKLIST_VERSION,
        "gating": False,
        "model": model,
        "provider": provider,
        "plays": len(graded),
        "results": dict(Counter(str(g["result"]) for g in graded)),
        "stories": len(rows),
        "stories_passing": sum(r["story_passes"] for r in rows),
        "stories_consistent": sum(r["consistent"] for r in rows),
        "codes": {c: codes[c] for c in (*FAIL_CODES, *SCORE_CODES) if codes[c]},
        "dropped_marks": sum(len(g["dropped"]) for g in graded),
        "total_usd": str(sum((Decimal(g["cost_usd"]) for g in graded), Decimal(0))),
        "by_story": rows,
        "grades": graded,
    }


def render_summary(summary: dict) -> str:
    lines = [
        "# Checklist judge grades",
        "",
        "**Informational only: the release gate does not read these until the judge is "
        "calibrated and trusted (EV11).**",
        "",
        f"- Model: `{summary['model']}` via `{summary['provider']}`, checklist "
        f"`{summary['checklist_version']}`",
        f"- Plays: {summary['plays']} ("
        + ", ".join(f"{n} {r}" for r, n in sorted(summary["results"].items()))
        + ")",
        f"- Stories passing (2 of 3 plays): {summary['stories_passing']} of {summary['stories']}; "
        f"consistent (every play): {summary['stories_consistent']}",
        f"- Marks thrown away (no quote, or F8 unsearched): {summary['dropped_marks']}",
        f"- Reported cost: USD {summary['total_usd']}",
        "",
        "## Per story",
        "",
        "| Story | Passed | Failed | Unfair | Errors | Story passes | Consistent |",
        "| --- | ---: | ---: | ---: | ---: | :---: | :---: |",
    ]
    for r in summary["by_story"]:
        lines.append(
            f"| `{r['story']}` | {r['passed']} of {r['plays']} | {r['failed']} | {r['unfair']} | "
            f"{r['errors']} | {'yes' if r['story_passes'] else 'no'} | "
            f"{'yes' if r['consistent'] else 'no'} |"
        )
    lines += ["", "## Codes marked", "", "| Code | Plays marks |", "| --- | ---: |"]
    lines += [f"| {code} | {n} |" for code, n in summary["codes"].items()] or ["| none | 0 |"]
    lines += ["", "## Each play", ""]
    for g in summary["grades"]:
        lines += ["```", f"story / try: {g['story']} / try-{g['try']}"]
        lines.append(f"result: {g['result'] or 'error: ' + str(g['error'])}")
        for part in ("fail", "score"):
            marks = "; ".join(f'{m["code"]} ({m["at"]}: "{m["quote"]}")' for m in g[part])
            lines.append(f"{part}: {marks or 'none'}")
        unfair = g.get("unfair")
        lines.append(f"unfair: {'yes, ' + unfair['person'] if unfair else 'no'}")
        if g.get("note"):
            lines.append(f"note: {g['note']}")
        lines.append("```")
    return "\n".join(lines).rstrip() + "\n"


# Calibration (EV11): the judge against a human's grades of the same plays


def parse_grades(text: str) -> list[dict]:
    """Grades in the checklist's written form (`story / try: <story> / try-<n>`, `result:`,
    `fail:`, `score:`) or as JSON: a judge grades file, or a list of `{story, try, result, fail,
    score}` with codes or marks."""
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        data = json.loads(text)
        found = data["grades"] if isinstance(data, dict) else data

        def codes(marks):
            return [m["code"] if isinstance(m, dict) else str(m) for m in marks or []]

        return [
            {
                "story": g["story"],
                "try": int(str(g["try"]).removeprefix("try-")),
                "result": g["result"],
                "fail": codes(g.get("fail")),
                "score": codes(g.get("score")),
            }
            for g in found
        ]
    grades, current = [], None
    for raw in text.splitlines():
        line = raw.strip()
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "story / try":
            story, _, number = value.rpartition("/")
            current = {
                "story": story.strip(),
                "try": int(number.strip().removeprefix("try-")),
                "result": None,
                "fail": [],
                "score": [],
            }
            grades.append(current)
        elif current is not None and key == "result":
            current["result"] = value.lower()
        elif current is not None and key in ("fail", "score"):
            unquoted = re.sub(r'"[^"]*"|“[^”]*”', "", value)
            letter = "F" if key == "fail" else "S"
            current[key] = re.findall(rf"\b{letter}\d{{1,2}}\b", unquoted)
    bad = [g for g in grades if g["result"] not in RESULTS]
    if bad:
        raise ValueError(f"unknown result for {bad[0]['story']} try-{bad[0]['try']}")
    return grades


def compare(human: list[dict], judge: list[dict], *, minimum: int = 15) -> dict:
    """EV11: the judge agrees with the human on pass or fail in at least 90% of the plays both
    graded, and passes at most one play the human failed. Plays the human called unfair are left
    out; a judge's "unfair" or error on a play the human graded counts as a disagreement."""
    by_play = {(g["story"], g["try"]): g for g in judge}
    rows, unfair_skipped, not_judged = [], [], []
    for h in human:
        key = (h["story"], h["try"])
        if h["result"] == "unfair":
            unfair_skipped.append(f"{key[0]}/try-{key[1]}")
            continue
        j = by_play.get(key)
        if j is None:
            not_judged.append(f"{key[0]}/try-{key[1]}")
            continue
        human_pass = h["result"] in PASSING
        judge_pass = j["result"] in PASSING
        judge_fail = j["result"] == "fail"
        rows.append(
            {
                "play": f"{key[0]}/try-{key[1]}",
                "human": h["result"],
                "judge": j["result"],
                "agree": (human_pass and judge_pass) or (not human_pass and judge_fail),
                "passed_a_human_fail": (not human_pass) and judge_pass,
                "same_fail_codes": sorted(set(h["fail"])) == sorted(set(j["fail"])),
                "human_codes": sorted(set(h["fail"]) | set(h["score"])),
                "judge_codes": sorted(set(j["fail"]) | set(j["score"])),
            }
        )
    agreed = sum(r["agree"] for r in rows)
    missed = sum(r["passed_a_human_fail"] for r in rows)
    rate = agreed / len(rows) if rows else 0.0
    return {
        "compared": len(rows),
        "agreed": agreed,
        "agreement": round(rate, 3),
        "passed_human_fails": missed,
        "same_fail_codes": sum(r["same_fail_codes"] for r in rows),
        "enough_plays": len(rows) >= minimum,
        "trusted": len(rows) >= minimum and rate >= 0.9 and missed <= 1,
        "unfair_skipped": unfair_skipped,
        "not_judged": not_judged,
        "plays": rows,
    }


def render_comparison(found: dict) -> str:
    verdict = "trusted" if found["trusted"] else "not trusted"
    lines = [
        "# Judge calibration (EV11)",
        "",
        f"- Plays compared: {found['compared']}"
        + ("" if found["enough_plays"] else " (fewer than the 15 needed)"),
        f"- Agreement on pass or fail: {found['agreed']} of {found['compared']} "
        f"({found['agreement'] * 100:.0f}%; needs 90%)",
        f"- Plays the human failed that the judge passed: {found['passed_human_fails']} "
        "(at most 1)",
        f"- Same fail codes: {found['same_fail_codes']} of {found['compared']} (shown, not needed)",
        f"- Verdict: **{verdict}**",
    ]
    if found["unfair_skipped"]:
        lines.append("- Left out, unfair for the human: " + ", ".join(found["unfair_skipped"]))
    if found["not_judged"]:
        lines.append("- Not graded by the judge: " + ", ".join(found["not_judged"]))
    lines += [
        "",
        "| Play | Human | Judge | Agree | Human codes | Judge codes |",
        "| --- " * 6 + "|",
    ]
    for r in found["plays"]:
        lines.append(
            f"| `{r['play']}` | {r['human']} | {r['judge']} | {'yes' if r['agree'] else '**no**'}"
            f" | {', '.join(r['human_codes']) or '-'} | {', '.join(r['judge_codes']) or '-'} |"
        )
    return "\n".join(lines) + "\n"


# Command


def estimate(items: list[dict], settings: GeoSettings) -> dict:
    """An upper-bound cost for one call per play: the prompt and payload at about three bytes a
    token, and the most output the settings allow."""
    endpoint = settings.candidates[0]
    system_bytes = len(SYSTEM_PROMPT.encode())
    sizes = [len(user_payload(i).encode()) + system_bytes for i in items]
    tokens_in = sum(sizes) // BYTES_PER_TOKEN
    tokens_out = endpoint.max_output_tokens * len(items)
    usd = (
        Decimal(tokens_in) * endpoint.input_usd_per_million
        + Decimal(tokens_out) * endpoint.output_usd_per_million
    ) / Decimal(1_000_000)
    return {
        "plays": len(items),
        "largest_bytes": max(sizes, default=0),
        "input_tokens": tokens_in,
        "output_tokens_at_most": tokens_out,
        "usd_at_most": str(usd.quantize(Decimal("0.01"))),
    }


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL checklist judge (informational)")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("list", "grade"):
        command = commands.add_parser(name)
        command.add_argument("run", type=Path, help="a finished run folder (or its plays folder)")
        command.add_argument("--story-folder", type=Path, default=runner.STORIES)
        command.add_argument("--settings", type=Path, default=Path("examples/scorecard-judge.toml"))
        command.add_argument(
            "--stories", default=None, help="only these stories or story/try-n plays (comma list)"
        )
    grade = commands.choices["grade"]
    grade.add_argument("--live", action="store_true", help="required: one PAID call per play")
    grade.add_argument("--output", type=Path, default=None, help="default: the run folder")
    grade.add_argument("--env-file", type=Path, default=Path(".env"))
    comparing = commands.add_parser("compare")
    comparing.add_argument("--human", type=Path, required=True)
    comparing.add_argument("--judge", type=Path, required=True)
    comparing.add_argument("--output", type=Path, default=None)
    return cli


def _items(args) -> list[dict]:
    items = load_run(args.run, args.story_folder)
    if args.stories:
        # A story name grades all its tries; `story/try-n` grades one (owner, 2026-11-28: re-judge
        # only the plays with issues).
        wanted = set(args.stories.split(","))
        items = [i for i in items if i["story"] in wanted or i["id"] in wanted]
    return items


def _base(folder: Path) -> Path:
    folder = Path(folder)
    return folder.parent if folder.name == "plays" else folder


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if args.command == "compare":
        found = compare(
            parse_grades(args.human.read_text(encoding="utf-8")),
            parse_grades(args.judge.read_text(encoding="utf-8")),
        )
        text = render_comparison(found)
        if args.output:
            args.output.write_text(text, encoding="utf-8")
        print(text)
        return 0
    items = _items(args)
    settings = load_geo_settings(args.settings)
    cost = estimate(items, settings)
    if args.command == "list" or not args.live:
        print(f"{cost['plays']} plays would be graded, one call each:")
        for item in items:
            print(f"  {item['id']} ({len(item['payload']['timeline'])} events)")
        print(
            f"Model {settings.candidates[0].model}; about {cost['input_tokens']} tokens in, "
            f"at most {cost['output_tokens_at_most']} out: at most USD {cost['usd_at_most']}."
        )
        if args.command == "grade":
            print("Nothing was sent. Add --live to make the paid calls.")
        return 0
    if args.env_file.is_file():
        from wasel_runtime.geography.settings import load_credentials_file

        load_credentials_file(args.env_file)
    settings.require_live_ready(needs_google=False)  # model calls only, never Google
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Missing OPENROUTER_API_KEY (set it or pass --env-file).")
    output = args.output or _base(args.run)
    output.mkdir(parents=True, exist_ok=True)
    live = load_geo_settings(runner.settings_copy(args.settings, output, "scorecard-judge.toml"))
    summary = asyncio.run(ChecklistJudge(live).judge_all(items))
    (output / "judge_grades.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (output / "judge_summary.md").write_text(render_summary(summary), encoding="utf-8")
    print(
        f"Graded {summary['plays']} plays for USD {summary['total_usd']}: "
        f"{summary['stories_passing']} of {summary['stories']} stories pass. "
        f"Saved in {output / 'judge_summary.md'}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
