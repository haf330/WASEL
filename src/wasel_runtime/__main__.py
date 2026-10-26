"""Explicit local administration; all runnable Stage 0 modes require synthetic data."""

import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from wasel_core.memory.database import MemoryFailure, SQLiteDatabase
from wasel_core.memory.operations import SQLiteOperationMemory
from wasel_runtime.settings import load_settings


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL synthetic Stage 0 tools")
    cli.add_argument("--settings", type=Path, required=True)
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("config-check", "db-init", "db-upgrade"):
        commands.add_parser(name)
    history = commands.add_parser("history-delete")
    history.add_argument("--merchant", required=True)
    history.add_argument("--conversation", type=UUID, required=True)
    history.add_argument("--actor", required=True)
    journal = commands.add_parser("journal-inspect")
    journal.add_argument("--merchant", required=True)
    journal.add_argument("--reference", type=UUID, required=True)
    return cli


def run(args) -> dict:
    settings = load_settings(args.settings)
    settings.require_simulator()
    if args.command == "config-check":
        return {"mode": "simulator", "valid": True, "real_data_enabled": False}
    if args.command == "db-init":
        SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
        return {"initialized": True, "dataset": "synthetic"}
    if args.command == "db-upgrade":
        SQLiteDatabase.upgrade(settings.application_database, dataset="synthetic")
        return {"upgraded": True, "dataset": "synthetic"}
    memory = SQLiteOperationMemory(
        SQLiteDatabase(settings.application_database, dataset="synthetic")
    )
    if args.command == "history-delete":
        return {
            "deleted_messages": memory.delete_messages(args.merchant, args.conversation, args.actor)
        }
    journal = memory.journal(args.merchant, args.reference)
    return {
        "journal": journal.model_dump(mode="json") if journal else None,
        "attempts": [
            r.model_dump(mode="json") for r in memory.attempts(args.merchant, args.reference)
        ],
    }


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        print(json.dumps(run(args), ensure_ascii=False))
        return 0
    except ValidationError as error:
        print(
            json.dumps(
                {
                    "error": {
                        "code": "invalid_input",
                        "fields": [
                            ".".join(str(part) for part in issue["loc"]) for issue in error.errors()
                        ],
                    }
                }
            ),
            file=sys.stderr,
        )
    except (MemoryFailure, OSError, ValueError) as error:
        print(
            json.dumps(
                {"error": {"code": getattr(error, "code", "invalid_input"), "message": str(error)}}
            ),
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
