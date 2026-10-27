"""Synthetic checked-order review, correlated approval and restart-safe invalidation."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer, ReviewRefused
from wasel_core.domain import GeoResolution, MessageRecipient, OrderCheckRequest, SummaryReply
from wasel_core.domain.records import utc_now
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_runtime.order_checking import SuppliedSyntheticGeography
from wasel_runtime.settings import RuntimeSettings, load_settings
from wasel_runtime.simulator.client import SimulatorHTTPClient
from wasel_runtime.simulator.http import make_server
from wasel_runtime.simulator.state import SimulatorState


def synthetic_reply(review):
    """Invent an explicit event; no language interpretation or delivery evidence."""
    return SummaryReply(
        message_reference=review.summary.message_reference,
        message_fingerprint=review.summary.fingerprint(),
        recipient=review.recipient,
        conversation_id=review.conversation_id,
        actor_id=review.request.account_context.actor_id,
        occurred_at=utc_now(),
        evidence_reference=f"synthetic:approval:{uuid4()}",
        decision="confirm",
    )


async def _review(request, checker, database, *, correct_price=None):
    messaging = RecordingMessagingAdapter()
    reviewer = OrderReviewer(SQLiteOrderReviews(database), messaging)
    checks = await checker.check_order(request)
    state = reviewer.start(
        request,
        checks,
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:recipient"),
        uuid4(),
    )
    output = {
        "simulated": True,
        "evidence": "Structured synthetic events; no parsing, message delivery or human-view proof",
        "needs_operations_review": checks.needs_operations_review,
        "blocks_confirmation": checks.blocks_submission,
    }
    if checks.blocks_submission:
        return output | {"messages": [], "confirmation": None}
    state = await reviewer.send_summary(state.key)
    state = reviewer.apply_reply(state.key, synthetic_reply(state))
    original_confirmation = reviewer.confirmation_evidence(state.key)
    reviewer.invalidate_checks(state.key, "Synthetic external-rule change")
    # New objects reopen the actual persisted state; no in-memory validity flag is reused.
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    reviewer = OrderReviewer(SQLiteOrderReviews(reopened), messaging)
    try:
        reviewer.confirmation_evidence(state.key)
    except ReviewRefused as error:
        output["restart_gate"] = error.code
    state = await reviewer.recheck(state.key, checker)
    output["unchanged_approval_preserved"] = (
        reviewer.confirmation_evidence(state.key) == original_confirmation
    )
    if correct_price is not None:
        corrected = OrderCheckRequest.model_validate(
            request.model_dump()
            | {"order": request.order.model_dump() | {"order_price": correct_price}}
        )
        state = await reviewer.recheck(state.key, checker, request=corrected)
        if not state.checks.blocks_submission:
            state = await reviewer.send_summary(state.key)
            state = reviewer.apply_reply(state.key, synthetic_reply(state))
    return output | {
        "messages": [message.text for message in messaging.messages],
        "confirmation": (
            reviewer.confirmation_evidence(state.key).model_dump(mode="json")
            if state.confirmation_usable
            else None
        ),
        "confirmation_usable": state.confirmation_usable,
        "company_creation_attempted": False,
    }


def demonstrate(request, report, settings, *, scenario=None, correct_price=None):
    settings.require_simulator()
    with TemporaryDirectory(prefix="wasel-order-review-") as temporary:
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
            checker = OrderChecker(
                SuppliedSyntheticGeography(report),
                SimulatorHTTPClient(f"http://{host}:{server.server_port}", scenario=scenario),
            )
            return asyncio.run(_review(request, checker, database, correct_price=correct_price))
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--geography-report", type=Path, required=True)
    parser.add_argument("--scenario")
    parser.add_argument("--correct-price", help="Optional complete-order business correction")
    args = parser.parse_args(argv)
    try:
        output = demonstrate(
            OrderCheckRequest.model_validate_json(args.request.read_text(encoding="utf-8")),
            GeoResolution.model_validate_json(args.geography_report.read_text(encoding="utf-8")),
            load_settings(args.settings),
            scenario=args.scenario,
            correct_price=args.correct_price,
        )
    except (ValueError, OSError):
        print(json.dumps({"simulated": True, "error": "Invalid synthetic review input"}))
        return 2
    print(json.dumps(output, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
