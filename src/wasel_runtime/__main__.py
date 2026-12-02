"""Explicit local administration; all runnable Stage 0 modes require synthetic data."""

import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from wasel_core.domain.logistics import ParcelHolder
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import MemoryFailure
from wasel_core.memory.operations import SQLiteOperationMemory
from wasel_runtime.settings import load_settings


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL synthetic Stage 0 tools")
    cli.add_argument("--settings", type=Path, required=True)
    commands = cli.add_subparsers(dest="command", required=True)
    for name in (
        "config-check",
        "db-init",
        "db-upgrade",
        "sim-init",
        "sim-reset",
        "sim-scenarios",
        "sim-serve",
    ):
        commands.add_parser(name)
    backup = commands.add_parser("db-backup", help="Online SQLite backup of configured databases")
    backup.add_argument(
        "--output-dir",
        type=Path,
        help="Destination directory (default: <data>/backups/<UTC timestamp>)",
    )
    verify = commands.add_parser(
        "db-backup-verify", help="Verify a backup directory offline against its manifest"
    )
    verify.add_argument("--backup-dir", type=Path, required=True, help="Backup directory to check")
    restore = commands.add_parser(
        "db-restore", help="Verify and restore a backup set with all writers stopped"
    )
    restore.add_argument(
        "--backup-dir", type=Path, required=True, help="Verified backup directory to restore"
    )
    restore.add_argument(
        "--confirm-stopped",
        action="store_true",
        help="Confirm all WASEL writers/services have been stopped",
    )
    restore.add_argument(
        "--allow-older-schema",
        action="store_true",
        help="Allow restoring an older application schema before running db-upgrade",
    )
    restore.add_argument(
        "--recovery-dir",
        type=Path,
        help="Recovery directory for replaced files (default: <data>/recovery/<UTC timestamp>)",
    )
    weekly = commands.add_parser(
        "insights-weekly", help="Make and keep a week's weakness report (no model calls)"
    )
    weekly.add_argument(
        "--week",
        help="Monday (Beirut) starting the week, YYYY-MM-DD (default: last full week)",
    )
    service = commands.add_parser("serve", help="Start the single service (simulator only)")
    service.add_argument("--console", action="store_true", help="Talk to it from this terminal")
    service.add_argument("--sender", default="fixture-merchant-sender")
    service.add_argument(
        "--host",
        choices=("127.0.0.1", "::1", "0.0.0.0"),
        help="Override service HTTP bind host (default from service.host)",
    )
    service.add_argument("--port", type=int, help="Override service HTTP port (0-65535)")
    service.add_argument(
        "--coordination-design",
        choices=("case-agent", "investigator"),
        help="Override the coordination design for this service run",
    )
    service.add_argument(
        "--auto-init",
        action="store_true",
        help="Initialize missing application and simulator databases before serving",
    )
    service.add_argument(
        "--log-level",
        choices=("critical", "error", "warning", "info", "debug"),
        help="Override service log level (default from service.log_level)",
    )
    service.add_argument(
        "--test-chat",
        action="store_true",
        help="Also serve the simulator test chat at /test-chat (this machine only)",
    )
    service.add_argument(
        "--whatsapp",
        action="store_true",
        help="Also run the WhatsApp test bridge (simulator only; webhook /whatsapp/webhook)",
    )
    service.add_argument("--credentials-file", type=Path)
    clock = commands.add_parser("sim-advance")
    clock.add_argument("--seconds", type=int, required=True)
    permission = commands.add_parser("sim-permissions")
    permission.add_argument("--actor", required=True)
    permission.add_argument("--merchants", nargs="*", required=True)
    permission.add_argument("--enabled", action=argparse.BooleanOptionalAction, default=True)
    portal = commands.add_parser("sim-portal-order")
    portal.add_argument("--merchant", required=True)
    pickup = commands.add_parser("sim-pickup-status")
    pickup.add_argument("--number", required=True)
    pickup.add_argument("--status", choices=("awaiting_pickup", "collected"), required=True)
    step = commands.add_parser("sim-order-step")
    step.add_argument("--number", required=True)
    step.add_argument("--status", required=True)
    step.add_argument(
        "--holder-kind", choices=("person", "branch", "virtual", "unknown"), default="unknown"
    )
    step.add_argument("--holder-reference")
    step.add_argument("--holder-name")
    step.add_argument("--detail")
    step.add_argument("--assigner")
    step.add_argument("--reason")
    step.add_argument("--branch")
    delivery = commands.add_parser("sim-delivery-branch")
    delivery.add_argument("--number", required=True)
    delivery.add_argument("--branch", required=True)
    details = commands.add_parser("sim-order-details")
    details.add_argument("--number", required=True)
    details.add_argument("--name", required=True)
    details.add_argument("--phone", required=True)
    details.add_argument("--address", required=True)
    details.add_argument("--submitted-phone")
    rejection = commands.add_parser("sim-cancel-reject")
    rejection.add_argument("--number", required=True)
    rejection.add_argument("--reply", required=True)
    rejection.add_argument("--contact", required=True)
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
    if args.command == "insights-weekly":
        from datetime import UTC, date, datetime, timedelta

        from wasel_core.memory.insights import SQLiteWeeklyReports
        from wasel_runtime import insights

        now = datetime.now(UTC)
        monday = (
            date.fromisoformat(args.week)
            if args.week
            else insights.week_start(now) - timedelta(days=7)
        )
        if monday.weekday() != 0:
            raise ValueError("--week must be a Monday")
        database = SQLiteDatabase(settings.application_database, dataset="synthetic")
        reports = SQLiteWeeklyReports(database)
        kept = reports.week(monday.isoformat())
        if kept is not None:
            return {"week": kept["week"], "made": False, "weak_spots": len(kept["weak_spots"])}
        report = insights.weekly_report(settings.span_store, database, monday, made_at=now)
        reports.save(report)
        return {"week": report["week"], "made": True, "weak_spots": len(report["weak_spots"])}
    if args.command == "db-backup":
        from wasel_runtime.backup import backup_service_databases

        return backup_service_databases(settings, output_dir=args.output_dir)
    if args.command == "db-backup-verify":
        from wasel_runtime.backup import verify_backup_directory

        return verify_backup_directory(args.backup_dir)
    if args.command == "db-restore":
        from wasel_runtime.backup import restore_service_databases

        return restore_service_databases(
            settings,
            backup_dir=args.backup_dir,
            confirm_stopped=args.confirm_stopped,
            allow_older_schema=args.allow_older_schema,
            recovery_dir=args.recovery_dir,
        )
    if args.command.startswith("sim-"):
        from wasel_runtime.simulator.company import SimulatedCompany
        from wasel_runtime.simulator.fixtures import load_catalogs
        from wasel_runtime.simulator.state import SimulatorState

        if args.command == "sim-init":
            SimulatorState.initialize(settings.simulator_database)
            return {"initialized": True, "mode": "simulator"}
        if args.command == "sim-scenarios":
            return {
                "scenarios": [
                    s.model_dump(mode="json") for s in load_catalogs(settings)[1].scenarios
                ]
            }
        company = SimulatedCompany(settings)
        if args.command == "sim-reset":
            company.state.reset()
            return {"reset": True, "mode": "simulator"}
        if args.command == "sim-advance":
            return {"simulated_time": company.state.advance(args.seconds).isoformat()}
        if args.command == "sim-permissions":
            company.accounts.set_permissions(args.actor, args.merchants, args.enabled)
            return {"permissions_updated": True}
        if args.command == "sim-portal-order":
            if args.merchant not in {m.merchant_id for m in company.catalogs[0].merchants}:
                raise ValueError("unknown synthetic merchant")
            return {"company_order_number": company.state.add_portal_order(args.merchant)}
        if args.command == "sim-pickup-status":
            company.state.set_pickup_status(args.number, args.status)
            return {"pickup_status_updated": True}
        if args.command == "sim-order-step":
            recorded = company.coordination.add_step(
                args.number,
                args.status,
                holder=ParcelHolder(
                    kind=args.holder_kind,
                    reference=args.holder_reference,
                    display_name=args.holder_name,
                ),
                detail=args.detail,
                assigner=args.assigner,
                reason=args.reason,
                branch_id=args.branch,
            )
            return {"step": recorded.model_dump(mode="json")}
        if args.command == "sim-delivery-branch":
            company.coordination.set_delivery_branch(args.number, args.branch)
            return {"delivery_branch_updated": True}
        if args.command == "sim-order-details":
            current = {
                "customer_name": args.name,
                "customer_phone": args.phone,
                "address": args.address,
            }
            submitted = current | {"customer_phone": args.submitted_phone or args.phone}
            company.coordination.set_order_details(args.number, current, submitted)
            return {"order_details_updated": True}
        if args.command == "sim-cancel-reject":
            event = company.coordination.reject_cancellation(args.number, args.reply, args.contact)
            return {"rejection": event.model_dump(mode="json")}
        from wasel_runtime.simulator.http import make_server

        with make_server(settings) as server:
            print(
                json.dumps({"mode": "simulator", "listening": server.server_address[:2]}),
                flush=True,
            )
            try:
                server.serve_forever(poll_interval=0.1)
            except KeyboardInterrupt:
                pass
        return {"stopped": True}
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
        if args.command == "serve":
            from wasel_runtime.serve import serve

            settings = load_settings(args.settings)
            if args.coordination_design is not None:
                service = settings.service.model_copy(
                    update={"coordination_design": args.coordination_design}
                )
                settings = settings.model_copy(update={"service": service})
            return serve(settings, args)
        # Keep JSON printable on legacy terminals without changing decoded values.
        print(json.dumps(run(args), ensure_ascii=True))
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
