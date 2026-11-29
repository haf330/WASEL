"""Story variants: the same approved story played with one person changed (owner, 2026-11-29).

A variant is laid over a story when it is played; it is never a copied story, so a fix to the
story reaches every variant of it. Its name is the story's name, `~`, and the variant's:

- **General** (`<manner>-<role>`, such as `rude-driver` or `arabizi-merchant`): only how one
  person writes changes, from `variants/manners.json`. What they know, the ending and the checks
  stay the story's own, so a lower score can only come from the manner or the language.
- **Story-specific** (`variants/<story>~<name>.json`): a person who will not help. The key fact
  never comes out, so WASEL must stop chasing, report what is known and missing, and pass on the
  manager's decision; the story continues to the company step that ends it. Each file replaces
  only the parts of the story it names, and stays a draft until the owner approves it.
"""

import copy
import json
import re
from importlib import resources
from pathlib import Path

SEPARATOR = "~"
FOLDER = Path(str(resources.files("wasel_runtime.evaluation") / "variants"))
MANNERS = FOLDER / "manners.json"
ROLES = ("driver", "merchant", "branch_staff", "branch_manager", "other_driver")
# A story-specific file may replace these parts of a story, each key by key.
REPLACEABLE = ("benchmark", "expected", "sheet")
ORIGINAL = "none"  # `--variants none,...` also plays each story as it is
REPLY_AFTER = "reply_after_minutes"  # read by `session.StorySession` (slow replies)
ROUNDS = 2  # a slow person is usually asked twice; both late replies must fit the story's times
CLOCK = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DAY = 24 * 60


def manners() -> dict:
    return json.loads(MANNERS.read_text(encoding="utf-8"))["manners"]


def split(name: str) -> tuple[str, str | None]:
    """A played name as its story and its variant (None for the story itself)."""
    story, _, variant = name.partition(SEPARATOR)
    return story, variant or None


def specific_files(folder: Path = FOLDER) -> dict[str, Path]:
    """Every story-specific variant, by its full name."""
    return {path.stem: path for path in sorted(folder.glob(f"*{SEPARATOR}*.json"))}


def general(variant: str) -> tuple[str, str] | None:
    """`(manner, role)` when `variant` is a general one such as `rude-branch_staff`."""
    manner, _, role = variant.partition("-")
    return (manner, role) if manner in manners() and role in ROLES else None


def apply(story: dict, variant: str, folder: Path = FOLDER) -> dict:
    """`story` played as `variant`. Raises ValueError for an unknown variant or a person the
    story does not have."""
    name = f"{story['story']}{SEPARATOR}{variant}"
    played = copy.deepcopy(story)
    found = general(variant)
    if found:
        manner, role = found
        people = played["sheet"].get("people", {})
        if role not in people:
            raise ValueError(f"{name}: the story has no {role}")
        person, change = people[role], manners()[manner]
        if "language" in change:
            person["language"] = change["language"]
        if REPLY_AFTER in change:
            problem = slow_problem(story, role, change[REPLY_AFTER])
            if problem:
                raise ValueError(f"{name}: {problem}")
            person[REPLY_AFTER] = change[REPLY_AFTER]
        if "behaviour" in change:
            person["behaviour"] = f"{person.get('behaviour', '').strip()} {change['behaviour']}"
            person["behaviour"] = person["behaviour"].strip()
        about = {"kind": "manner", "manner": manner, "role": role}
    else:
        path = specific_files(folder).get(name)
        if path is None:
            raise ValueError(f"Unknown variant: {name}")
        layer = json.loads(path.read_text(encoding="utf-8"))
        for part in REPLACEABLE:
            for key, value in layer.get(part, {}).items():
                if part == "sheet" and key == "people":
                    for role, fields in value.items():
                        played["sheet"]["people"].setdefault(role, {}).update(fields)
                else:
                    played[part][key] = value
        # A changed ending is a new story for the owner to approve, whatever the base says.
        played["approved"] = bool(layer.get("approved")) and bool(story.get("approved"))
        about = {"kind": layer["kind"], "person": layer["person"], "about": layer["about"]}
    played["story"] = name
    played["base"] = story["story"]
    played["variant"] = {"name": variant} | about
    return played


def expand(stories: list[dict], wanted: str | None) -> list[dict]:
    """Each story once for every variant in the comma list `wanted` (`none` keeps the story
    itself). With no list, the stories are returned unchanged."""
    if not wanted:
        return stories
    names = [n.strip() for n in wanted.split(",") if n.strip()]
    return [s if n == ORIGINAL else apply(s, n) for s in stories for n in names]


def specific_stories(stories: dict[str, dict], folder: Path = FOLDER) -> list[dict]:
    """Every story-specific variant, built on its story from `stories` (by name)."""
    found = []
    for name in specific_files(folder):
        base, variant = split(name)
        if base not in stories:
            raise ValueError(f"{name}: no story {base}")
        found.append(apply(stories[base], variant, folder))
    return found


def by_variant(results: list[dict]) -> list[dict]:
    """Pass rates of the played variants beside their stories' own, for the report. A result of
    the story itself counts only when the same run played it."""
    plain = {r["story"]: r for r in results if SEPARATOR not in r["story"]}
    rows: dict[str, dict] = {}
    for result in results:
        base, variant = split(result["story"])
        if variant is None:
            continue
        found = general(variant)
        key = f"{found[0]}-{found[1]}" if found else "will not help"
        row = rows.setdefault(key, {"variant": key, "stories": 0, "passed": 0, "base_passed": 0})
        row["stories"] += 1
        row["passed"] += bool(result.get("pass_all"))
        if base in plain:
            row["base_played"] = row.get("base_played", 0) + 1
            row["base_passed"] += bool(plain[base].get("pass_all"))
    return list(rows.values())


def report_lines(results: list[dict]) -> list[str]:
    rows = by_variant(results)
    if not rows:
        return []
    lines = [
        "",
        "## By variant",
        "",
        "| Variant | Stories passing every try | Same stories as written |",
        "| --- | --- | --- |",
    ]
    for row in rows:
        base = (
            f"{row['base_passed']} of {row['base_played']}"
            if row.get("base_played")
            else "not played in this run"
        )
        lines.append(f"| {row['variant']} | {row['passed']} of {row['stories']} | {base} |")
    return lines


def _minutes(day: int, clock: str) -> int:
    hours, minutes = (int(part) for part in clock.split(":"))
    return day * DAY + hours * 60 + minutes


def _late(at: int, minutes: int) -> int:
    """`at` plus a late reply, moved to 08:00 when it falls between 22:00 and 08:00."""
    at += minutes
    if at % DAY >= 22 * 60:
        return (at // DAY + 1) * DAY + 8 * 60
    if at % DAY < 8 * 60:
        return (at // DAY) * DAY + 8 * 60
    return at


def _clock(at: int) -> str:
    return f"day {at // DAY} {at % DAY // 60:02d}:{at % 60:02d}"


def slow_problem(story: dict, role: str, minutes: int) -> str | None:
    """Why a slow `role` does not fit `story`, or None when it does. Free and conservative: the
    story's fixed times must leave room for two late replies from its start. A scripted company
    step before then, or a clock time in anyone's sheet on the delivery day between the start
    and then (such as "can come at 17:30 today"), means the story could become impossible."""
    day, clock = story["sheet"]["times"]["now"].split()
    start = _minutes(int(day), clock)
    room = start
    for _ in range(ROUNDS):
        room = _late(room, minutes)
    for script in story["expected"].get("script", ()):
        for action in script["do"]:
            at = action.get("wait_until")
            when = at and _minutes(at["day"], at["time"])
            if at and when < room:
                return f"a scripted step at {_clock(when)} comes before {_clock(room)}"
    sheets = json.dumps(
        [story["sheet"].get("people", {}), story["sheet"].get("customer")], ensure_ascii=False
    )
    for hours, mins in CLOCK.findall(sheets):
        at = _minutes(0, f"{hours}:{mins}")
        if start < at < room:
            return f"the sheets name {int(hours):02d}:{mins}, between the start and {_clock(room)}"
    return None


def slow_fits(role: str, minutes: int | None = None) -> list[str]:
    """The approved stories a slow `role` fits, by name (free)."""
    from wasel_runtime.evaluation import runner

    minutes = minutes or manners()["slow"][REPLY_AFTER]
    return [
        s["story"]
        for s in runner.load_stories("all")
        if role in s["sheet"].get("people", {}) and not slow_problem(s, role, minutes)
    ]
