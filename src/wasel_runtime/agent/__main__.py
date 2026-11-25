"""Agent versions: status, release and production (owner, 2026-11-25, AV2, AV3, AV6, AV7).

    python -m wasel_runtime.agent status
    python -m wasel_runtime.agent release --note "Fewer repeated questions"
    python -m wasel_runtime.agent production
    python -m wasel_runtime.agent results

`status` shows this checkout's agent version, the released versions and the release gate's
verdict. `release` needs the gate to pass on the full approved story set (or `--anyway` with a
written reason) and a committed version; it records the release in the settings' database and
tags the commit `agent-v0.N` with the note (`--push` also pushes the tag). `production` runs the
service with the test chat from a frozen checkout of a released tag (`data/production/`), so
development continues in this checkout. `results` writes `docs/agent-results.md` from the saved
runs of the version in production. None of them makes a model call.
"""

import argparse
import getpass
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from wasel_runtime import agent_versions, releases, version

APP = agent_versions.APP  # tests point both at a scratch repository
NOTE_MIN = 10


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL agent versions")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("status", "release", "results"):
        command = commands.add_parser(name)
        command.add_argument("--settings", type=Path, default=APP / "examples/demo.toml")
    release = commands.choices["release"]
    release.add_argument("--note", required=True, help="one line: what changed in this version")
    release.add_argument("--version", help="the version number (default: the next one)")
    release.add_argument("--by", default=None, help="who releases (default: your Git name)")
    release.add_argument("--anyway", help="release although the gate does not pass: why")
    release.add_argument("--push", action="store_true", help="also push the tag to origin")
    results = commands.choices["results"]
    results.add_argument("--output", type=Path, default=APP / "docs/agent-results.md")
    production = commands.add_parser("production")
    production.add_argument("--version", help="the released version to run (default: latest)")
    production.add_argument("--port", type=int, default=8790)
    production.add_argument("--credentials-file", type=Path, default=APP / ".env")
    production.add_argument("--dry-run", action="store_true", help="print, do not start")
    return cli


def _git(*args: str) -> str:
    found = subprocess.run(
        ["git", *args], cwd=agent_versions.APP, capture_output=True, encoding="utf-8"
    )
    if found.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {found.stderr.strip()}")
    return found.stdout


def checkout(settings_path: Path) -> SimpleNamespace:
    """What the gate reads for this checkout: its version and the settings' database."""
    from wasel_core.memory.database import SQLiteDatabase
    from wasel_runtime.settings import load_settings

    settings = load_settings(settings_path)
    database = SQLiteDatabase(settings.application_database, dataset="synthetic")
    return SimpleNamespace(
        version=version.fingerprint(settings),
        database=database,
        settings=settings,
        clock=lambda: datetime.now(UTC),
    )


def _status(args) -> int:
    here = checkout(args.settings)
    print(f"This checkout: agent {here.version['agent']['text']}")
    print(f"Version fingerprint {here.version['fingerprint']} (code {here.version['commit']})")
    for row in agent_versions.releases():
        print(f"  released {row['version']} at {row['commit']}: {row['note'] or ''}")
    judged = releases.verdict(here)
    print(f"Release gate: {judged['state']}")
    for reason in judged["reasons"]:
        print(f"  - {reason}")
    if judged.get("replay_command"):
        print(f"  re-play (paid): {judged['replay_command']}")
    return 0


def _release(args) -> int:
    here = checkout(args.settings)
    found = here.version
    if found["changes"]:
        raise SystemExit(
            "Commit first: a release tags a commit, and the uncommitted changes under src/ "
            "would not be in it."
        )
    released = agent_versions.releases()
    number = args.version or agent_versions.next_version(released)
    agent_versions.parse(number)
    if released and agent_versions.parse(number) <= agent_versions.parse(released[-1]["version"]):
        raise SystemExit(f"{number} is not after the latest release {released[-1]['version']}")
    note = " ".join(args.note.split())
    if len(note) < NOTE_MIN:
        raise SystemExit("Write what changed in this version (at least 10 characters).")
    by = args.by or (_git("config", "user.name").strip() or getpass.getuser())
    try:
        record = releases.release(
            here,
            actor=by,
            override=bool(args.anyway),
            reason=args.anyway,
            agent_version=number,
            note=note,
        )
    except ValueError as error:
        raise SystemExit(f"Not released: {error}") from None
    tag = f"{agent_versions.TAG}{number}"
    _git("tag", "-a", tag, "-m", note, found["commit"])
    print(f"Released agent {number} {agent_versions.stage(number)} as {tag} at {found['commit']}.")
    print(f"Gate: {record['verdict']['state']}" + (" (released anyway)" if args.anyway else ""))
    if args.push:
        _git("push", "origin", tag)
        print(f"Pushed {tag}.")
    else:
        print(f"Push the tag when ready: git push origin {tag}")
    return 0


def _production(args) -> int:
    released = agent_versions.releases()
    if not released:
        raise SystemExit(
            "No agent version is released yet (python -m wasel_runtime.agent release)."
        )
    number = args.version or released[-1]["version"]
    if number not in {row["version"] for row in released}:
        raise SystemExit(f"Agent {number} is not released.")
    tag = f"{agent_versions.TAG}{number}"
    tree = agent_versions.APP / "data" / "production" / tag
    command = [
        "uv",
        "run",
        "--project",
        str(tree),
        "python",
        "-m",
        "wasel_runtime",
        "--settings",
        str(tree / "examples/demo.toml"),
        "serve",
        "--test-chat",
        "--auto-init",
        "--credentials-file",
        str(args.credentials_file.resolve()),
        "--port",
        str(args.port),
    ]
    print(f"Production: agent {number} from {tag} in {tree}")
    print(f"Open http://127.0.0.1:{args.port}/test-chat and /operations")
    if args.dry_run:
        print(" ".join(command))
        return 0
    if not tree.exists():
        tree.parent.mkdir(parents=True, exist_ok=True)
        _git("worktree", "add", "--detach", str(tree), tag)
    return subprocess.run(command, cwd=tree).returncode


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if args.command == "status":
        return _status(args)
    if args.command == "release":
        return _release(args)
    if args.command == "production":
        return _production(args)
    from wasel_runtime.agent import results

    return results.write(checkout(args.settings), args.output)


if __name__ == "__main__":
    raise SystemExit(main())
