"""Local setup checks and the usage ledger. No network calls."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from pydantic import ValidationError

from wasel_runtime.geography.settings import load_credentials_file, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger


def parser():
    cli = argparse.ArgumentParser(description="WASEL geography setup tools")
    cli.add_argument("--settings", type=Path, required=True)
    cli.add_argument("--credentials-file", type=Path)
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("config-check", "doctor", "budget-init", "budget-status", "budget-set-limit"):
        commands.add_parser(name)
    return cli


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.credentials_file:
            load_credentials_file(args.credentials_file)
        settings = load_geo_settings(args.settings)
        if args.command == "config-check":
            output = {"valid": True, "dataset": settings.dataset, "network_calls": 0}
        elif args.command == "doctor":
            output = {
                "credentials_present": {
                    name: bool(os.environ.get(name))
                    for name in ("OPENROUTER_API_KEY", "GOOGLE_MAPS_API_KEY")
                },
                "pricing_checked": settings.pricing_checked_at is not None,
                "provider_terms_checked": settings.provider_terms_checked,
                "usage_ledger_exists": settings.usage_ledger.is_file(),
                "network_calls": 0,
            }
        elif args.command == "budget-init":
            UsageLedger.initialize(settings.usage_ledger, settings.total_usage_usd)
            output = {"initialized": True, "limit_usd": str(settings.total_usage_usd or "none")}
        elif args.command == "budget-set-limit":
            UsageLedger.set_limit(settings.usage_ledger, settings.total_usage_usd)
            output = {"limit_usd": str(settings.total_usage_usd or "none")}
        else:
            ledger = UsageLedger(settings.usage_ledger, settings.total_usage_usd)
            output = {
                "reserved_upper_usd": str(ledger.reserved_usd),
                "limit_usd": str(ledger.limit_usd or "none"),
            }
        # ASCII escapes preserve JSON values even on a legacy-encoded stdout.
        print(json.dumps(output, ensure_ascii=True))
        return 0
    except ValidationError as error:
        # Pydantic's normal error text may contain input values; never print it.
        fields = [".".join(map(str, e["loc"])) for e in error.errors()]
        print(json.dumps({"error": "invalid_input", "fields": fields}), file=sys.stderr)
    except (ValueError, OSError, sqlite3.Error):
        print(
            json.dumps({"error": "setup_failure", "hint": "run doctor; check configuration"}),
            file=sys.stderr,
        )
    return 1
