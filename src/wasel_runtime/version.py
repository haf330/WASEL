"""One version identity (owner, 2026-11-22, release plan R1).

The service, its traces, scorecard runs and releases carry the same fingerprint, worked out from
what decides how the agent behaves:

- the code: the commit (`WASEL_COMMIT` when the host sets it, else the checkout's), plus a hash of
  uncommitted changes under `src/` so an edited prompt is a new version before it is committed;
- every prompt's version, and the coordination agent's tool list (M157);
- each model settings file, without its file paths (a test run writes its usage elsewhere);
- the behaviour settings: coordination limits and timings, and the service's order-chat timings,
  retries, review and model choices.

Everything else is where and how the service runs (paths, addresses, people, tracing,
monitoring, switches) and is left out, so it can differ between a laptop and the hosted service
without making a new version. A change to anything listed above is a new version and goes through
the release gate.
"""

import hashlib
import json
import os
import subprocess
import tomllib
from functools import cache
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
PATH_KEYS = ("usage_ledger", "diagnostics_file")
TOP_BEHAVIOUR = ("coordination_limits", "coordination_timings", "coordination_memory")
SERVICE_BEHAVIOUR = (
    "coordination_design",
    "semantic_review",
    "lookup_wait_seconds",
    "order_model_last_resort",
    "bursts",
    "takeover",
    "retries",
)


def _git(*args: str) -> str | None:
    try:
        found = subprocess.run(
            ["git", *args], capture_output=True, encoding="utf-8", timeout=10, cwd=SRC
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout if found.returncode == 0 else None


@cache
def code() -> dict:
    """The commit and, in a checkout with uncommitted changes under `src/`, their hash."""
    if os.environ.get("WASEL_COMMIT"):
        return {"commit": os.environ["WASEL_COMMIT"], "changes": None}
    commit = (_git("rev-parse", "--short", "HEAD") or "").strip() or None
    # `-z`: paths unquoted and NUL-separated. Without it Git quotes a path with a space or a
    # non-ASCII letter, and such a new file was never found to hash.
    status = _git("status", "--porcelain", "-z", "--", ".") or ""
    if not status.strip():
        return {"commit": commit, "changes": None}
    digest = hashlib.sha256((_git("diff", "HEAD", "--", ".") or "").encode())
    for relative in sorted(_untracked(status)):  # new files are part of the change too
        path = (SRC / ".." / relative).resolve()
        for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
            if file.is_file():
                digest.update(str(file.name).encode() + file.read_bytes())
    return {"commit": commit, "changes": digest.hexdigest()[:12]}


def _untracked(status: str) -> list[str]:
    """The untracked paths in `git status --porcelain -z` output."""
    found, entries = [], iter(status.split("\0"))
    for entry in entries:
        code, path = entry[:2], entry[3:]
        if "R" in code or "C" in code:
            next(entries, None)  # a rename or copy is followed by its original path
        elif code == "??" and path:
            found.append(path)
    return found


def prompts() -> dict:
    from wasel_core.coordination import routing
    from wasel_core.coordination.investigation import agent as investigation
    from wasel_core.geography import address_assessor, tool_loop
    from wasel_core.pickup import conversation as pickup

    return {
        "coordination_routing": routing.PROMPT_VERSION,
        "coordination_investigation": investigation.PROMPT_VERSION,
        # M157 (T7): the agent's tool list, so a tool change shows on its own.
        "coordination_tools": investigation.actions.TOOLS_VERSION,
        "pickup": pickup.PROMPT_VERSION,
        "geography": tool_loop.PROMPT_VERSION,
        "address_assessment": address_assessor.ASSESSMENT_PROMPT_VERSION,
    }


def model_file(path: Path) -> dict:
    with open(path, "rb") as handle:
        found = tomllib.load(handle)
    return {key: value for key, value in found.items() if key not in PATH_KEYS}


def parts(settings, *, coordination_file: Path | None = None) -> dict:
    files = dict(settings.model_settings_files())
    if coordination_file is not None:
        files["coordination"] = coordination_file
    service = settings.service.model_dump(mode="json")
    top = settings.model_dump(mode="json")
    return {
        "code": code(),
        "prompts": prompts(),
        "models": {role: model_file(path) for role, path in sorted(files.items())},
        "settings": {key: top[key] for key in TOP_BEHAVIOUR}
        | {f"service.{key}": service[key] for key in SERVICE_BEHAVIOUR},
    }


def fingerprint(settings, *, coordination_file: Path | None = None) -> dict:
    """`{"fingerprint", "commit", "changes", "agent"}` for a settings file's service.
    `coordination_file` replaces the coordination model file (the scorecard plays with its own
    copy)."""
    from wasel_runtime import agent_versions

    found = parts(settings, coordination_file=coordination_file)
    text = json.dumps(found, sort_keys=True, default=str)
    return {
        "fingerprint": hashlib.sha256(text.encode()).hexdigest()[:12],
        "commit": found["code"]["commit"],
        "changes": found["code"]["changes"],
        # AV3: the numbered agent version, shown beside the fingerprint, not part of it.
        "agent": agent_versions.label(changes=found["code"]["changes"]),
    }
