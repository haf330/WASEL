"""One synthetic unknown-to-lookup operation; no creation retry or lookup replay."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer
from wasel_core.domain import GeoResolution, MessageRecipient, OrderCheckRequest
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.case_storage import OrderCaseKey
from wasel_core.memory.cases import SQLiteCaseStorage
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.reconciliation import OrderReconciler
from wasel_core.submission import OrderSubmitter
from wasel_runtime.order_checking import SuppliedSyntheticGeography
from wasel_runtime.order_review import synthetic_reply
from wasel_runtime.settings import RuntimeSettings, load_settings
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.http import make_server
from wasel_runtime.simulator.state import SimulatorState
from wasel_runtime.simulator.submission import PreparedSimulatorCreation


async def _demonstrate(request, report, database, url, settings, scenario):
    normal = SimulatorHTTPClient(url, read_retry_limit=0)
    reviewer = OrderReviewer(SQLiteOrderReviews(database), RecordingMessagingAdapter())
    review = reviewer.start(
        request,
        await OrderChecker(SuppliedSyntheticGeography(report), normal).check_order(request),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:merchant"),
        uuid4(),
    )
    if review.checks.blocks_submission:
        return {"simulated": True, "status": "blocked", "lookup_calls": 0}
    review = await reviewer.send_summary(review.key)
    review = reviewer.apply_reply(review.key, synthetic_reply(review))

    class LostNoncreationReply(PreparedSimulatorCreation):
        async def execute_prepared(self, journal):
            await super().execute_prepared(journal)
            # Explicit synthetic fault injection: hide a definitive HTTP reply.
            # Actual synthetic service retains its final noncreation evidence.
            return None

    creation_scenario = "delayed_visibility" if scenario == "inconclusive" else "lost_reply"
    adapter = PreparedSimulatorCreation(SimulatorHTTPClient(url, scenario=creation_scenario))
    if scenario == "not_created":
        adapter = LostNoncreationReply(SimulatorHTTPClient(url, scenario="definite_failure"))
    original = await OrderSubmitter(SQLiteSubmissions(database), adapter).submit(review.key)
    if scenario == "denied":
        SimulatedCompany(settings).accounts.set_permissions("fixture-merchant-actor", (), False)

    class CountedLookup(SimulatorHTTPClient):
        calls = 0

        async def lookup_order(self, request):
            self.calls += 1
            return await super().lookup_order(request)

    lookup = CountedLookup(
        url,
        scenario={"unavailable": "unavailable", "invalid_data": "invalid_data"}.get(scenario),
        read_retry_limit=0,
    )
    actor = AccountContextRequest(
        actor_reference="fixture-merchant-sender",
        source_channel="whatsapp",
        merchant_id=review.key.merchant_id,
    )
    result = await OrderReconciler(SQLiteReconciliations(database), normal, lookup).reconcile(
        review.key, actor
    )
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    again = await OrderReconciler(SQLiteReconciliations(reopened), normal, lookup).reconcile(
        review.key, actor
    )
    current = await SQLiteCaseStorage(reopened).load_case(OrderCaseKey(**review.key.model_dump()))
    return {
        "simulated": True,
        "evidence": "Replayed geography; synthetic approval; loopback company and SQLite",
        "creation_status": original.status,
        "status": result.status,
        "company_order_number": result.company_order_number,
        "persistence": result.persistence,
        "case_application": result.case_application,
        "case_status": current.stored.case.submission_status,
        "uncertainty_remaining": result.uncertainty_remaining,
        "lookup_calls": lookup.calls,
        "restart_status": again.status,
        "same_saved_reconciliation": again.execution == result.execution,
        "original_creation_unchanged": SQLiteSubmissions(reopened).load(review.key)
        == original.execution,
        "recovery": "Safe-recovery protocol deferred; blocked investigations are not replayed",
    }


def demonstrate(request, report, settings, *, scenario="found"):
    settings.require_simulator()
    with TemporaryDirectory(prefix="wasel-reconciliation-") as temporary:
        isolated = RuntimeSettings.model_validate(
            settings.model_dump()
            | {
                "application_database": Path(temporary) / "application.sqlite3",
                "simulator_database": Path(temporary) / "company.sqlite3",
                "port": 0,
            }
        )
        SQLiteDatabase.initialize(isolated.application_database, dataset="synthetic")
        SimulatorState.initialize(isolated.simulator_database)
        database = SQLiteDatabase(isolated.application_database, dataset="synthetic")
        server = make_server(isolated)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            host = f"[{isolated.host}]" if ":" in isolated.host else isolated.host
            return asyncio.run(
                _demonstrate(
                    request,
                    report,
                    database,
                    f"http://{host}:{server.server_port}",
                    isolated,
                    scenario,
                )
            )
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--geography-report", type=Path, required=True)
    parser.add_argument(
        "--scenario",
        default="found",
        choices=(
            "found",
            "not_created",
            "inconclusive",
            "denied",
            "unavailable",
            "invalid_data",
        ),
    )
    args = parser.parse_args(argv)
    try:
        output = demonstrate(
            OrderCheckRequest.model_validate_json(args.request.read_text(encoding="utf-8")),
            GeoResolution.model_validate_json(args.geography_report.read_text(encoding="utf-8")),
            load_settings(args.settings),
            scenario=args.scenario,
        )
    except (ValueError, OSError):
        print(json.dumps({"simulated": True, "error": "Invalid synthetic reconciliation input"}))
        return 2
    print(json.dumps(output, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
