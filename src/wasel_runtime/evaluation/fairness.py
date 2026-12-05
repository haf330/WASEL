"""The fairness check: did each model-played person keep to their sheet? (2026-11-28; owner: "Yes,
do both". Informational, never gating.)

A played person who makes up a fact, holds back what the sheet gives or goes silent makes WASEL's
grade wrong, and the checklist judge, reading the whole play at once, missed most such plays.
This check reads one person at a time: their sheet and only their own conversation with WASEL,
each message numbered with its local time. For a sheet in parts, code lists the `later` events
that had happened by each reply, so the model need not work out time. Each fault must quote the
message, and the sheet where the fault depends on it; code drops a fault whose quote is not
there. A play is **unfair** when any person has a kept critical fault: it is replayed, not
counted against WASEL.

    python -m wasel_runtime.evaluation.fairness list  <run folder>
    python -m wasel_runtime.evaluation.fairness check <run folder> --live

`list` makes no calls. `check --live` makes one PAID call per played person per play, with
`examples/scorecard-judge.toml` unless `--settings` names another file.
"""

import argparse
import asyncio
import json
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from wasel_core.coordination.timing import BEIRUT, local_now
from wasel_core.geography.execution import DependencyFailure
from wasel_runtime.evaluation import judge, runner
from wasel_runtime.evaluation.grader import strip_simulated_banner
from wasel_runtime.evaluation.people import call_outcome, instructions_given, layered
from wasel_runtime.evaluation.session import LABELS, StorySession, story_moment
from wasel_runtime.geography.settings import GeoSettings, load_geo_settings

HERE = Path(__file__).resolve().parent
SYSTEM_PROMPT = (HERE / "fairness_prompt.md").read_text(encoding="utf-8")
CHECKS = ("invented", "withheld", "behaviour", "contradicted", "silent")
NEEDS_SHEET_QUOTE = ("withheld", "behaviour", "contradicted")

FAIRNESS_SCHEMA = {
    "type": "object",
    "properties": {
        "faults": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "check": {"type": "string", "enum": list(CHECKS)},
                    "message": {"type": "integer"},
                    "quote": {"type": "string"},
                    "sheet_quote": {"type": "string"},
                    "critical": {"type": "boolean"},
                    "why": {"type": "string"},
                },
                "required": ["check", "message", "quote", "sheet_quote", "critical", "why"],
                "additionalProperties": False,
            },
        },
        "note": {"type": "string"},
    },
    "required": ["faults", "note"],
    "additionalProperties": False,
}


# What one person's check reads


def _when(at: str) -> datetime:
    return datetime.fromisoformat(at)


def _sheets(story: dict) -> dict:
    """Each played person's sheet by role, exactly as the session gives them (the manager's
    default when a story has none; the driver with the story's customer part)."""
    return StorySession.sheets(SimpleNamespace(sheet=story["sheet"]))


def _events(sheet: dict) -> list[dict]:
    """A sheet in parts' timed events, the customer's side of a call included."""
    events = [{"who": "you"} | e for e in sheet.get("later", ())]
    customer = sheet.get("customer")
    if isinstance(customer, dict):
        events += [{"who": "the customer, on a call"} | e for e in customer.get("later", ())]
    return events


def person_items(
    story: dict, number: int, transcript: list[dict], sheets: dict | None = None
) -> list[dict]:
    """One item per person WASEL messaged in this play: their sheet (`sheets`, as saved with the
    play, else the story's current file) and their own thread."""
    entries = sorted(transcript, key=lambda e: e["at"])
    if not entries:
        return []
    # The case opens at the story's "now", day 0; later events count from that day.
    day = _when(entries[0]["at"]).astimezone(BEIRUT).date()
    items = []
    for role, sheet in (sheets or _sheets(story)).items():
        label = LABELS.get(role)
        thread = [
            e
            for e in entries
            if e.get("who") in (f"To {label}", f"{label} said") and not e.get("not_delivered")
        ]
        if not any(e["who"].startswith("To ") for e in thread):
            continue
        conversation = []
        for n, e in enumerate(thread, start=1):
            mine = not e["who"].startswith("To ")
            one = {
                "n": n,
                "at": local_now(_when(e["at"])),
                "from": "you" if mine else "WASEL",
                "text": strip_simulated_banner(str(e.get("text") or "")),
            }
            if mine and layered(sheet):
                one["happened_by_then"] = [
                    f"{local_now(story_moment(day, ev['at']))} ({ev['who']}): {ev['what']}"
                    for ev in _events(sheet)
                    if story_moment(day, ev["at"]) <= _when(e["at"])
                ]
            conversation.append(one)
        # A WASEL message the person never answered before WASEL wrote again (or the play ended).
        unanswered = [
            m["n"]
            for m, after in zip(conversation, conversation[1:] + [None], strict=True)
            if m["from"] == "WASEL" and (after is None or after["from"] == "WASEL")
        ]
        items.append(
            {
                "id": f"{story['story']}/try-{number}/{role}",
                "play": f"{story['story']}/try-{number}",
                "story": story["story"],
                "try": number,
                "role": role,
                "payload": {
                    "person": label,
                    "sheet": {k: v for k, v in sheet.items() if k not in ("who", "plays_driver")},
                    # What the person was told besides the sheet, so neither is faulted.
                    "instructions_given": instructions_given(sheet),
                    **(
                        {"when_asked_to_call_the_customer": outcome}
                        if (outcome := call_outcome(sheet))
                        else {}
                    ),
                    "conversation": conversation,
                    "wasel_messages_not_answered": unanswered,
                },
            }
        )
    return items


def load_run(folder: Path, story_folder: Path = runner.STORIES) -> list[dict]:
    """Every played person of every play of a finished run folder."""
    results = json.loads(judge.results_file(Path(folder)).read_text(encoding="utf-8"))
    stories = runner.stories_by_name({r["story"] for r in results}, story_folder)
    missing = sorted({r["story"] for r in results} - set(stories))
    if missing:
        raise SystemExit("Stories not found in the story folder: " + ", ".join(missing))
    return [
        item
        for r in results
        for n, one in enumerate(r["tries"], start=1)
        for item in person_items(
            stories[r["story"]],
            n,
            (one.get("summary") or {}).get("transcript") or [],
            saved_sheets(judge.try_folder(Path(folder), r["story"], n)),
        )
    ]


def saved_sheets(try_folder: Path | None) -> dict | None:
    """The people's sheets saved with a play (`people_sheets.json`, since 2026-11-28); None for
    an older play, which is then checked against the story's current file."""
    path = try_folder / runner.PEOPLE_SHEETS if try_folder else None
    if path is None or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def user_payload(item: dict) -> str:
    return json.dumps(item["payload"], ensure_ascii=False)


# Checking one answer


def _sheet_text(item: dict) -> str:
    return judge._normal(json.dumps(item["payload"]["sheet"], ensure_ascii=False))


def validate(data: Any, item: dict) -> dict:
    """Keep the faults whose quotes are where the model says; work out the person's result."""
    if not isinstance(data, dict) or not isinstance(data.get("faults"), list):
        raise TypeError("fairness output must be an object with a faults list")
    messages = {m["n"]: m for m in item["payload"]["conversation"]}
    sheet = _sheet_text(item)
    kept, dropped = [], []
    for fault in data["faults"]:
        if not isinstance(fault, dict) or fault.get("check") not in CHECKS:
            raise ValueError(f"bad fault: {fault!r}")
        one = {
            "check": fault["check"],
            "message": fault.get("message"),
            "quote": str(fault.get("quote") or "").strip(),
            "sheet_quote": str(fault.get("sheet_quote") or "").strip(),
            "critical": bool(fault.get("critical")),
            "why": str(fault.get("why") or "").strip(),
        }
        message = messages.get(one["message"])
        # A silence is shown by WASEL's unanswered message; every other fault by the person's.
        speaker = "WASEL" if one["check"] == "silent" else "you"
        if message is None or message["from"] != speaker:
            whose = "WASEL's" if speaker == "WASEL" else "the person's"
            dropped.append(one | {"dropped": f"message {one['message']} is not {whose}"})
        elif not judge.quote_found(one["quote"], judge._normal(message["text"])):
            dropped.append(one | {"dropped": "quote not in that message"})
        elif one["check"] in NEEDS_SHEET_QUOTE and not judge.quote_found(one["sheet_quote"], sheet):
            dropped.append(one | {"dropped": "sheet quote not in the sheet"})
        else:
            kept.append(one)
    result = "unfair" if any(f["critical"] for f in kept) else "faults" if kept else "fair"
    return {
        "result": result,
        "faults": kept,
        "dropped": dropped,
        "note": str(data.get("note") or "").strip(),
    }


def correction(item: dict, answer: dict, dropped: list[dict]) -> str:
    """The same check asked once more, with the faults code dropped and why."""
    reasons = "\n".join(
        f"- {d['check']}, message {d['message']}: {d['dropped']} (quoted: {d['quote']!r})"
        for d in dropped
    )
    return (
        user_payload(item)
        + "\n\nYour earlier answer:\n"
        + json.dumps(answer, ensure_ascii=False)
        + "\n\nCode dropped these faults:\n"
        + reasons
        + "\nGive your whole answer again. Keep a dropped fault only if it is real, with "
        "`message` the number of the person's own reply (WASEL's message for `silent`) and "
        "`quote` exact words from that message; leave out any fault you cannot show that way."
    )


class FairnessCheck(judge.ChecklistJudge):
    """Checks played people via OpenRouter, or an injected stand-in model for tests
    (`model_fn(system, user) -> (raw, cost_usd, usage)`)."""

    schema = FAIRNESS_SCHEMA
    schema_name = "played_person_fairness"

    async def check_one(self, item: dict) -> dict:
        user = user_payload(item)
        cost, usage, error, checked = Decimal(0), {}, None, None
        corrected = False
        for _attempt in range(3):  # a retry on a broken answer, and one quote correction
            try:
                if self.model_fn is not None:
                    raw, spent, usage = await self.model_fn(SYSTEM_PROMPT, user)
                else:
                    raw, spent, usage = await self._call_openrouter(SYSTEM_PROMPT, user)
                cost += Decimal(spent)
                data = json.loads(raw) if isinstance(raw, str) else raw
                checked, error = validate(data, item), None
            except (TypeError, ValueError) as failure:
                error = str(failure)
                continue
            except DependencyFailure as failure:
                error = str(failure) or type(failure).__name__
                break
            if corrected or not checked["dropped"]:
                break
            # 2026-11-28 second check: real faults were dropped because the model quoted WASEL's
            # question instead of the person's reply. Say why once; the new full answer counts.
            corrected = True
            user = correction(item, data, checked["dropped"])
        return {
            "id": item["id"],
            "play": item["play"],
            "story": item["story"],
            "try": item["try"],
            "role": item["role"],
            **(checked or {"result": None, "faults": [], "dropped": [], "note": ""}),
            "corrected": corrected,
            "cost_usd": str(cost),
            "usage": usage,
            "error": error if checked is None else None,
        }

    async def check_all(self, items: list[dict]) -> dict:
        checked = []
        for item in items:
            checked.append(await self.check_one(item))
            print(f"{len(checked)}/{len(items)} {item['id']}: {checked[-1]['result']}", flush=True)
        return summarize(checked, model=self.endpoint.model)


# Summary


def summarize(checked: list[dict], *, model: str) -> dict:
    """Per play: unfair when any person is unfair; unknown when a person's check failed."""
    plays: dict[str, list[dict]] = {}
    for one in checked:
        plays.setdefault(one["play"], []).append(one)
    rows = []
    for play, people in plays.items():
        results = [p["result"] for p in people]
        rows.append(
            {
                "play": play,
                "result": (
                    "unknown"
                    if None in results
                    else "unfair"
                    if "unfair" in results
                    else "faults"
                    if "faults" in results
                    else "fair"
                ),
                "unfair_people": [p["role"] for p in people if p["result"] == "unfair"],
            }
        )
    return {
        "model": model,
        "people_checked": len(checked),
        "plays": rows,
        "unfair_plays": sum(r["result"] == "unfair" for r in rows),
        "total_usd": str(sum((Decimal(c["cost_usd"]) for c in checked), Decimal(0))),
        "checked": checked,
    }


def render_summary(summary: dict) -> str:
    lines = [
        "# Fairness check of the played people",
        "",
        f"Model `{summary['model']}`; {summary['people_checked']} people checked; "
        f"{summary['unfair_plays']} of {len(summary['plays'])} plays unfair; "
        f"USD {summary['total_usd']}. Informational, never gating.",
        "",
        "| Play | Result | Unfair people |",
        "| --- | --- | --- |",
    ]
    for row in summary["plays"]:
        lines.append(
            f"| `{row['play']}` | {row['result']} | {', '.join(row['unfair_people']) or '-'} |"
        )
    lines += ["", "## Faults kept", ""]
    for one in summary["checked"]:
        for f in one["faults"]:
            mark = "critical" if f["critical"] else "minor"
            lines.append(
                f"- `{one['id']}` {f['check']} ({mark}), message {f['message']}: "
                f'"{f["quote"]}" — {f["why"]}'
            )
        if one.get("error"):
            lines.append(f"- `{one['id']}` not checked: {one['error']}")
    return "\n".join(lines) + "\n"


# Command


def estimate(items: list[dict], settings: GeoSettings) -> dict:
    endpoint = settings.candidates[0]
    system = len(SYSTEM_PROMPT.encode())
    tokens_in = sum(len(user_payload(i).encode()) + system for i in items) // judge.BYTES_PER_TOKEN
    tokens_out = endpoint.max_output_tokens * len(items)
    usd = (
        Decimal(tokens_in) * endpoint.input_usd_per_million
        + Decimal(tokens_out) * endpoint.output_usd_per_million
    ) / Decimal(1_000_000)
    return {
        "people": len(items),
        "input_tokens": tokens_in,
        "output_tokens_at_most": tokens_out,
        "usd_at_most": str(usd.quantize(Decimal("0.01"))),
    }


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL played-people fairness check")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("list", "check"):
        command = commands.add_parser(name)
        command.add_argument("run", type=Path, help="a finished run folder")
        command.add_argument("--story-folder", type=Path, default=runner.STORIES)
        command.add_argument("--settings", type=Path, default=Path("examples/scorecard-judge.toml"))
        command.add_argument(
            "--stories", default=None, help="only these stories or story/try-n plays (comma list)"
        )
    check = commands.choices["check"]
    check.add_argument("--live", action="store_true", help="required: one PAID call per person")
    check.add_argument("--output", type=Path, default=None, help="default: the run folder")
    check.add_argument("--env-file", type=Path, default=Path(".env"))
    return cli


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    items = load_run(args.run, args.story_folder)
    if args.stories:
        wanted = set(args.stories.split(","))
        items = [i for i in items if i["story"] in wanted or i["play"] in wanted]
    settings = load_geo_settings(args.settings)
    cost = estimate(items, settings)
    if args.command == "list" or not args.live:
        print(f"{cost['people']} played people would be checked, one call each:")
        for item in items:
            print(f"  {item['id']} ({len(item['payload']['conversation'])} messages)")
        print(
            f"Model {settings.candidates[0].model}; about {cost['input_tokens']} tokens in, "
            f"at most {cost['output_tokens_at_most']} out: at most USD {cost['usd_at_most']}."
        )
        if args.command == "check":
            print("Nothing was sent. Add --live to make the paid calls.")
        return 0
    if args.env_file.is_file():
        from wasel_runtime.geography.settings import load_credentials_file

        load_credentials_file(args.env_file)
    settings.require_live_ready(needs_google=False)  # model calls only, never Google
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Missing OPENROUTER_API_KEY (set it or pass --env-file).")
    output = args.output or Path(args.run)
    output.mkdir(parents=True, exist_ok=True)
    live = load_geo_settings(runner.settings_copy(args.settings, output, "scorecard-fairness.toml"))
    summary = asyncio.run(FairnessCheck(live).check_all(items))
    (output / "fairness.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (output / "fairness_summary.md").write_text(render_summary(summary), encoding="utf-8")
    print(
        f"Checked {summary['people_checked']} people for USD {summary['total_usd']}: "
        f"{summary['unfair_plays']} of {len(summary['plays'])} plays unfair. "
        f"Saved in {output / 'fairness_summary.md'}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
