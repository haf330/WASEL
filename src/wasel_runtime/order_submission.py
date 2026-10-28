"""Synthetic automatic confirmation-to-creation flow; one attempt, no lookup/resend."""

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
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.operations import SQLiteOperationMemory
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.submission import OrderSubmitter
from wasel_runtime.order_checking import SuppliedSyntheticGeography
from wasel_runtime.order_review import synthetic_reply
from wasel_runtime.settings import RuntimeSettings, load_settings
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.http import make_server
from wasel_runtime.simulator.state import SimulatorState
from wasel_runtime.simulator.submission import PreparedSimulatorCreation


async def _submit(request, report, database, url, scenario):
    checker = OrderChecker(SuppliedSyntheticGeography(report), SimulatorHTTPClient(url))
    reviewer = OrderReviewer(SQLiteOrderReviews(database), RecordingMessagingAdapter())
    review = reviewer.start(
        request,
        await checker.check_order(request),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:merchant"),
        uuid4(),
    )
    if review.checks.blocks_submission:
        return {"simulated": True, "status": "blocked", "company_creation_attempted": False}
    review = await reviewer.send_summary(review.key)
    review = reviewer.apply_reply(review.key, synthetic_reply(review))
    creation = PreparedSimulatorCreation(SimulatorHTTPClient(url, scenario=scenario))
    # Structured approval immediately advances to submission; no new merchant event.
    outcome = await OrderSubmitter(SQLiteSubmissions(database), creation).submit(review.key)
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    repeated = await OrderSubmitter(SQLiteSubmissions(reopened), creation).submit(review.key)
    events = SQLiteOperationMemory(reopened).attempts(
        review.key.merchant_id, outcome.execution.journal.request.submission_reference
    )
    return {
        "simulated": True,
        "evidence": "Replayed geography; structured synthetic approval; no language/delivery proof",
        "status": outcome.status,
        "company_order_number": outcome.result.company_order_number if outcome.result else None,
        "persistence": outcome.persistence,
        "reconciliation_required": outcome.reconciliation_required,
        "lookup_executed": False,
        "needs_operations_review": review.checks.needs_operations_review,
        "submission_reference": str(outcome.execution.journal.request.submission_reference),
        "attempt_events": [event.kind for event in events],
        "restart_status": repeated.status,
        "same_saved_execution": repeated.execution == outcome.execution,
    }


def demonstrate(request, report, settings, *, scenario=None):
    settings.require_simulator()
    with TemporaryDirectory(prefix="wasel-order-submission-") as temporary:
        isolated = RuntimeSettings.model_validate(
            settings.model_dump()
            | {
                "simulator_database": Path(temporary) / "company.sqlite3",
                "application_database": Path(temporary) / "application.sqlite3",
                "port": 0,
            }
        )
        SimulatorState.initialize(isolated.simulator_database)
        SQLiteDatabase.initialize(isolated.application_database, dataset="synthetic")
        database = SQLiteDatabase(isolated.application_database, dataset="synthetic")
        server = make_server(isolated)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            host = f"[{isolated.host}]" if ":" in isolated.host else isolated.host
            return asyncio.run(
                _submit(request, report, database, f"http://{host}:{server.server_port}", scenario)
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
        "--scenario", help="Creation scenario only; checks use normal synthetic rules"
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
        print(json.dumps({"simulated": True, "error": "Invalid synthetic submission input"}))
        return 2
    print(json.dumps(output, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
