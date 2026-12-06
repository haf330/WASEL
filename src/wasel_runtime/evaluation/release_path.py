"""Which release path a candidate needs (owner, 2026-12-03): the cheapest one that still tests
everything the change can affect.

Compares the candidate commit with `production` (what the hosted app runs) and sorts every
changed file into one of four paths, then takes the most complete one any file needs:

- `offline`: only areas that cannot change how the case agent behaves or is graded (product docs,
  tests, web pages, order chat and intake, geography, deploy files). Offline tests, browser and
  load tests, deploy; no model calls. The last release's scores carry forward.
- `rescore`: the code checks changed. The last release's saved plays are scored again (free).
- `regrade`: the judge's sheet, prompt or model changed. The saved plays are scored again and
  re-graded 3 times by the judge (about USD 2), and its correction is re-measured on the
  hand-graded plays (about USD 1; EV24, EV25).
- `full`: anything else (agent instructions, the second reader, coordination code, models,
  settings, dependencies, the stories or the way they are played, or any file not listed here):
  the sealed stories are played again (about USD 3).

The same lists decide which earlier plays are of the same agent and may be pooled (EV26,
`release_pool`): only offline, rescore and regrade files may differ.

A file must match an allowlist below to avoid the full gate, so a new file in an unknown place
is played in full. The sealed stories (`evaluation/sealed_stories/`) are not on any list, so a
change to them plays in full; their fingerprint is also compared with the last release's.
"""

import fnmatch
import hashlib
import json
import os
import subprocess
from pathlib import Path

ORDER = ("offline", "rescore", "regrade", "full")

# Changes here never touch how the case agent behaves or how a play is graded.
OFFLINE = (
    # Product docs and tests.
    "README.md",
    "docs/*",
    "tests/*",
    # Web pages, their styles and static files (they show results, they do not make them).
    "src/wasel_runtime/static/*",
    "src/wasel_runtime/*_page.py",
    "src/wasel_runtime/page_style.py",
    "src/wasel_runtime/icons.py",
    "src/wasel_runtime/charts.py",
    "src/wasel_runtime/tiles.py",
    # Order chat and intake.
    "src/wasel_core/intake/*",
    "src/wasel_runtime/intake_turn.py",
    "src/wasel_runtime/intake_geography.py",
    "examples/routing-intake.toml",
    # Geography.
    "src/wasel_core/geography/*",
    "src/wasel_runtime/geography/*",
    "examples/geography*",
    "deploy/geography-luna.toml",
    "deploy/playground-geography.json",
    # Practice stories: tuning runs only, never part of the release gate.
    "src/wasel_runtime/evaluation/stories/*",
    # Saved evaluation results and trace exports for reviewers: evidence no code reads.
    "evaluation/replay/*",
    "evaluation/traces/*",
    # Deploy and repository files.
    "Dockerfile",
    ".dockerignore",
    "docker-compose.yml",
    ".gitignore",
    ".gitleaks.toml",
    "deploy/azure/*",
    "deploy/grafana/*",
    "deploy/Caddyfile.example",
    "scripts/deploy-azure.sh",
    "scripts/check_readme_examples.py",
    "scripts/release-*.sh",
    ".github/*",
    # The release tooling's own browser and load tests.
    "release/*",
)

# The code checks that grade a play, and the release gate's own scoring.
RESCORE = (
    "src/wasel_core/evaluation/checks.py",
    "src/wasel_core/evaluation/scoring.py",
    "src/wasel_runtime/evaluation/rescore.py",
    "src/wasel_runtime/evaluation/release.py",
    "src/wasel_runtime/evaluation/release_path.py",
    "src/wasel_runtime/evaluation/release_pool.py",
    "src/wasel_runtime/evaluation/judge_correction.json",
)

# The question-sheet judge: its sheet, prompt, checklist and model.
REGRADE = (
    "src/wasel_runtime/evaluation/questions.py",
    "src/wasel_runtime/evaluation/question_prompt.md",
    "src/wasel_runtime/evaluation/judge.py",
    "src/wasel_runtime/evaluation/judge_checklist.md",
    "examples/scorecard-judge.toml",
    # The judge panel and its models (EV25).
    "examples/judge-*.toml",
    # The hand-graded plays the judge's correction is measured on (EV24).
    "evaluation/hand_grades/*",
)


def _match(path: str, patterns: tuple[str, ...]) -> bool:
    """`dir/*` covers everything under `dir`; any other pattern stays within one folder, so
    `src/wasel_runtime/*_page.py` never matches a file deeper down."""
    for pattern in patterns:
        if pattern.endswith("/*"):
            if path.startswith(pattern[:-1]):
                return True
        elif path.count("/") == pattern.count("/") and fnmatch.fnmatchcase(path, pattern):
            return True
    return False


def path_of(file: str) -> str:
    """The path one changed file needs."""
    if _match(file, REGRADE):
        return "regrade"
    if _match(file, RESCORE):
        return "rescore"
    if _match(file, OFFLINE):
        return "offline"
    return "full"


# Files the owner declared, for one release, as not changing how the agent plays although no
# allowlist covers them (the Release workflow's "Not agent changes" input; owner, 2026-12-04).
# They need no more than the offline path and do not stop earlier plays from pooling.
NOT_AGENT = "WASEL_RELEASE_NOT_AGENT"


def owner_not_agent() -> set[str]:
    return {path.strip() for path in os.environ.get(NOT_AGENT, "").split(",") if path.strip()}


def choose(files: list[str], *, stories_changed: bool = False, force_full: bool = False) -> dict:
    """The most complete path any changed file needs, with the reasons per path."""
    needs: dict[str, list[str]] = {}
    declared = owner_not_agent()
    for file in files:
        path = path_of(file)
        # Owner, 2026-12-06: a declared file may also be a judge or check file whose change
        # cannot alter a grade (a start-up check, say), so any paid or rescore path is skipped.
        if path != "offline" and file in declared:
            path, file = "offline", f"{file} (owner: not an agent or grading change)"
        needs.setdefault(path, []).append(file)
    if stories_changed:
        needs.setdefault("full", []).insert(0, "the sealed stories changed")
    if force_full:
        needs.setdefault("full", []).insert(0, "the full gate was asked for")
    chosen = max(needs, key=ORDER.index) if needs else "none"
    return {"path": chosen, "files": len(files), "needs": needs}


def explain(found: dict) -> str:
    if found["path"] == "none":
        return "Nothing changed since production: there is nothing to release."
    names = {
        "offline": "offline checks only, no model calls",
        "rescore": "re-score the last release's saved plays (free)",
        "regrade": "re-score and re-grade the saved plays 3 times with the judge (about USD 2) "
        "and re-measure its correction (about USD 1)",
        "full": "play the sealed stories again (about USD 3)",
    }
    lines = [f"Release path: {found['path']} — {names[found['path']]}."]
    for path in reversed(ORDER):
        files = found["needs"].get(path)
        if files:
            shown = ", ".join(files[:8]) + (f" and {len(files) - 8} more" if len(files) > 8 else "")
            lines.append(f"  {path}: {shown}")
    return "\n".join(lines)


def changed_files(base: str, head: str, cwd: Path | None = None) -> list[str]:
    """Files that differ between `base` and `head` (both commits; renames count both names)."""
    out = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", f"{base}...{head}"],
        capture_output=True,
        text=True,
        check=True,
        cwd=cwd,
    ).stdout
    return [line for line in out.splitlines() if line]


def stories_fingerprint(folder: Path) -> str:
    """One hash over the sealed stories and their ability mapping (names and bytes)."""
    digest = hashlib.sha256()
    for path in sorted(Path(folder).glob("*.json")):
        content = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(path.name.encode() + b"\0" + content + b"\0")
    return digest.hexdigest()[:16]


def main(args) -> int:
    stories_changed = False
    story_folder = getattr(args, "story_folder", None)
    previous = getattr(args, "previous", None)
    if story_folder and previous and Path(previous).is_file():
        last = json.loads(Path(previous).read_text(encoding="utf-8")).get("stories_fingerprint")
        stories_changed = last is not None and last != stories_fingerprint(story_folder)
    found = choose(
        changed_files(args.base, args.head), stories_changed=stories_changed, force_full=args.full
    )
    print(explain(found))
    if args.github_output:
        with Path(args.github_output).open("a", encoding="utf-8") as handle:
            handle.write(f"path={found['path']}\n")
    return 0
