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
from importlib import resources
from pathlib import Path

SEPARATOR = "~"
FOLDER = Path(str(resources.files("wasel_runtime.evaluation") / "variants"))
MANNERS = FOLDER / "manners.json"
ROLES = ("driver", "merchant", "branch_staff", "branch_manager", "other_driver")
# A story-specific file may replace these parts of a story, each key by key.
REPLACEABLE = ("benchmark", "expected", "sheet")
ORIGINAL = "none"  # `--variants none,...` also plays each story as it is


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
