"""Numbered agent versions (owner, 2026-11-25, AV2 and AV3).

A release tags the exact commit `agent-v0.N` (an annotated Git tag whose message is the one-line
note of what changed). Production is a checkout of the latest tag; development is the normal
checkout. Versions are 0.1, 0.2, … and beta until the owner says the agent is ready; 1.0 only then.

The label is worked out from Git, so a production checkout and a development checkout say what
they are without any shared record:

- a checkout whose commit carries an `agent-v*` tag and has no uncommitted changes under `src/`
  is that version, in production;
- anything else is the next version, in development, from the latest release.

A host without Git (a container image) sets `WASEL_AGENT_VERSION` to the version it was built
from. The label is shown and stamped; it is not part of the version fingerprint, which already
changes with every commit.
"""

import os
import re
import subprocess
from pathlib import Path

TAG = "agent-v"
BETA_BELOW = (1, 0)  # AV3: every version before 1.0 is beta
NUMBER = re.compile(r"^(\d+)\.(\d+)$")
APP = Path(__file__).resolve().parents[2]


def _git(*args: str, cwd: Path | None = None) -> str | None:
    try:
        found = subprocess.run(
            ["git", *args], capture_output=True, encoding="utf-8", timeout=10, cwd=cwd or APP
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout if found.returncode == 0 else None


def parse(version: str) -> tuple[int, int]:
    """`"0.3"` → `(0, 3)`; anything else is refused."""
    found = NUMBER.match(version.strip())
    if found is None:
        raise ValueError(f"an agent version looks like 0.3, not {version!r}")
    return int(found[1]), int(found[2])


def stage(version: str) -> str:
    return "beta" if parse(version) < BETA_BELOW else ""


def releases(cwd: Path | None = None) -> list[dict]:
    """Every released version, oldest first: version, commit, date and note."""
    found = _git(
        "for-each-ref",
        f"refs/tags/{TAG}*",
        "--format=%(refname:short)%09%(*objectname:short)%09%(objectname:short)"
        "%09%(creatordate:iso-strict)%09%(contents:subject)",
        cwd=cwd,
    )
    rows = []
    for line in (found or "").splitlines():
        name, peeled, own, date, note = (line.split("\t") + [""] * 5)[:5]
        number = name.removeprefix(TAG)
        try:
            key = parse(number)
        except ValueError:
            continue  # a tag that only looks like ours
        rows.append(
            {
                "version": number,
                "commit": peeled or own,  # an annotated tag points at its commit through itself
                "date": date or None,
                "note": note or None,
                "key": key,
            }
        )
    rows.sort(key=lambda row: row["key"])
    for row in rows:
        del row["key"]
    return rows


def next_version(released: list[dict]) -> str:
    """The version after the latest release; 0.1 when nothing is released."""
    if not released:
        return "0.1"
    major, minor = parse(released[-1]["version"])
    return f"{major}.{minor + 1}"


def _text(version: str, state: str, based_on: str | None) -> str:
    label = version + (f" {stage(version)}" if stage(version) else "")
    if state == "production":
        return f"{label} (production)"
    return f"{label} in development" + (f" (from {based_on})" if based_on else "")


def label(*, changes: str | None = None, cwd: Path | None = None) -> dict:
    """This checkout's agent version: `{"version", "stage", "state", "based_on", "text"}`.
    `changes` is the hash of uncommitted changes under `src/` (`version.code()`), if any."""
    if os.environ.get("WASEL_AGENT_VERSION"):
        version = os.environ["WASEL_AGENT_VERSION"]
        parse(version)
        return {
            "version": version,
            "stage": stage(version),
            "state": "production",
            "based_on": None,
            "text": _text(version, "production", None),
        }
    released = releases(cwd)
    here = {
        name.removeprefix(TAG)
        for name in (_git("tag", "--points-at", "HEAD", "--list", f"{TAG}*", cwd=cwd) or "").split()
    }
    tagged = [row["version"] for row in released if row["version"] in here]
    if tagged and not changes:
        version, state, based_on = tagged[-1], "production", None
    else:
        version = next_version(released)
        state, based_on = "development", released[-1]["version"] if released else None
    return {
        "version": version,
        "stage": stage(version),
        "state": state,
        "based_on": based_on,
        "text": _text(version, state, based_on),
    }
