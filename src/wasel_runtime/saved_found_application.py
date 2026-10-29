"""Offline synthetic saved-found/conflict application and explicit restart demonstration."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer
from wasel_core.domain import GeoResolution, MessageRecipient, OrderCheckRequest
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.case_storage import OrderCaseKey, OrderCaseReplacement
from wasel_core.domain.cases import OrderCaseFile
from wasel_core.domain.records import utc_now
from wasel_core.memory.cases import SQLiteCaseStorage
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.reconciliation import OrderReconciler, apply_saved_found
from wasel_core.submission import OrderSubmitter
from wasel_runtime.order_checking import SuppliedSyntheticGeography
from wasel_runtime.order_review import synthetic_reply
from wasel_runtime.settings import RuntimeSettings, load_settings
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.state import SimulatorState
from wasel_runtime.simulator.submission import PreparedSimulatorCreation


async def _demonstrate(request, report, settings):
    database = SQLiteDatabase(settings.application_database, dataset="synthetic")
    counts = {"creation_calls": 0, "lookup_calls": 0, "account_calls": 0}

    class CountedCompany(SimulatedCompany):
        async def create_order(self, request):
            counts["creation_calls"] += 1
            return await super().create_order(request)

        async def lookup_order(self, request):
            counts["lookup_calls"] += 1
            return await super().lookup_order(request)

        async def resolve_account_context(self, request):
            counts["account_calls"] += 1
            return await super().resolve_account_context(request)

    company = CountedCompany(settings)
    reviewer = OrderReviewer(SQLiteOrderReviews(database), RecordingMessagingAdapter())
    review = reviewer.start(
        request,
        await OrderChecker(SuppliedSyntheticGeography(report), company).check_order(request),
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:merchant"),
        uuid4(),
    )
    if review.checks.blocks_submission:
        return {"simulated": True, "status": "blocked", "creation_calls": 0, "lookup_calls": 0}
    review = await reviewer.send_summary(review.key)
    review = reviewer.apply_reply(review.key, synthetic_reply(review))
    original = await OrderSubmitter(
        SQLiteSubmissions(database),
        PreparedSimulatorCreation(CountedCompany(settings, scenario="lost_reply")),
    ).submit(review.key)
    storage = SQLiteCaseStorage(database)
    key = OrderCaseKey(**review.key.model_dump())

    class ConflictLookup:
        async def lookup_order(self, request):
            current = (await storage.load_case(key)).stored
            replacement = OrderCaseFile.model_validate(
                current.case.model_dump() | {"updated_at": utc_now()}
            )
            report = await storage.replace_case(
                OrderCaseReplacement(case=replacement, expected_revision=current.revision)
            )
            assert report.status == "saved"
            return await company.lookup_order(request)

    actor = AccountContextRequest(
        actor_reference="fixture-merchant-sender",
        source_channel="whatsapp",
        merchant_id=review.key.merchant_id,
    )
    conflict = await OrderReconciler(
        SQLiteReconciliations(database), company, ConflictLookup()
    ).reconcile(review.key, actor)
    assert conflict.case_application == "revision_conflict" and conflict.status == "found"
    authority = (await company.resolve_account_context(actor)).context
    setup_counts = counts.copy()

    # Fail immediately if the local phase ever reaches a company capability.
    def guard(kind):
        async def forbidden(*args, **kwargs):
            counts[kind] += 1
            raise AssertionError("Local saved-found application cannot call company dependencies")

        return forbidden

    company.create_order = guard("creation_calls")
    company.lookup_order = guard("lookup_calls")
    company.resolve_account_context = guard("account_calls")
    applied = await apply_saved_found(SQLiteReconciliations(database), review.key, authority)
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    stored_before_repeat = SQLiteReconciliations(reopened).load_case(review.key)
    repeated = await apply_saved_found(SQLiteReconciliations(reopened), review.key, authority)
    current = SQLiteReconciliations(reopened).load_case(review.key)
    assert applied.status == "applied" and repeated.status == "already_applied"
    assert stored_before_repeat == current
    assert SQLiteSubmissions(reopened).load(review.key) == original.execution
    assert repeated.execution.case_application == "revision_conflict"
    application_counts = {kind: counts[kind] - setup_counts[kind] for kind in counts}
    assert not any(application_counts.values())
    return {
        "simulated": True,
        "evidence": "Actual in-process synthetic services and SQLite; supplied geography/approval",
        "setup": {
            **setup_counts,
            "creation_status": original.status,
            "original_case_application": conflict.case_application,
        },
        "application": {
            **application_counts,
            "status": applied.status,
            "persistence": applied.persistence,
            "company_order_number": applied.company_order_number,
            "applied_revision": applied.case_revision,
        },
        "explicit_after_restart": repeated.status,
        "case_status": current.case.submission_status,
        "original_creation_unchanged": True,
        "original_conflict_preserved": True,
        "lookup_result_fingerprint": repeated.execution.saved_found_application.result_fingerprint,
        "boundary": "No automatic restart work, new company calls or creation authority; "
        "broader recovery and real company guarantees remain incomplete",
    }


def demonstrate(request, report, settings):
    settings.require_simulator()
    with TemporaryDirectory(prefix="wasel-saved-found-") as temporary:
        isolated = RuntimeSettings.model_validate(
            settings.model_dump()
            | {
                "application_database": Path(temporary) / "application.sqlite3",
                "simulator_database": Path(temporary) / "company.sqlite3",
            }
        )
        SQLiteDatabase.initialize(isolated.application_database, dataset="synthetic")
        SimulatorState.initialize(isolated.simulator_database)
        return asyncio.run(_demonstrate(request, report, isolated))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--geography-report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = demonstrate(
            OrderCheckRequest.model_validate_json(args.request.read_text(encoding="utf-8")),
            GeoResolution.model_validate_json(args.geography_report.read_text(encoding="utf-8")),
            load_settings(args.settings),
        )
    except (ValueError, OSError):
        print(json.dumps({"simulated": True, "error": "Invalid synthetic application input"}))
        return 2
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
