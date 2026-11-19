"""Confirmed snapshots survive restart and never re-create claimed company orders."""

import asyncio
from unittest.mock import AsyncMock

from test_order_submission import orders, submitter
from test_order_submission import ready as submission_ready

from wasel_core.checking import OrderChecker
from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.records import utc_now
from wasel_runtime.confirmed_orders import ConfirmedOrders, exclusive

ready = submission_ready


def processor(tmp_path, ready, database, company):
    reviewer, review, checker = ready
    path = tmp_path / "jobs.sqlite3"
    ConfirmedOrders.initialize(path)
    return ConfirmedOrders(path, reviewer, checker, submitter(database, company)), review


def test_enqueue_returns_without_geography_and_restart_completes_once(
    tmp_path, ready, database, company
):
    jobs, review = processor(tmp_path, ready, database, company)
    jobs.checker.check_order = AsyncMock(wraps=jobs.checker.check_order)
    jobs.enqueue(review.key)
    jobs.enqueue(review.key)
    assert not orders(company) and jobs.checker.check_order.await_count == 0
    restarted = ConfirmedOrders(jobs.path, jobs.reviewer, jobs.checker, jobs.submitter)
    asyncio.run(restarted.run_pending())
    assert restarted.jobs()[0]["phase"] == "done"
    assert len(orders(company)) == 1
    asyncio.run(restarted.run_pending())
    assert len(orders(company)) == 1
    assert jobs.checker.check_order.await_count == 1
    assert jobs.reviewer.store.load(review.key).confirmation == review.confirmation


def test_locked_job_does_not_run_twice(tmp_path, ready, database, company):
    jobs, review = processor(tmp_path, ready, database, company)
    jobs.enqueue(review.key)
    with exclusive(str(jobs.path) + "." + str(review.key.draft_id) + ".lock") as owned:
        assert owned
        asyncio.run(jobs.run_pending())
        assert not orders(company)
    asyncio.run(jobs.run_pending())
    assert len(orders(company)) == 1


def test_resume_after_submission_does_not_resend_creation(tmp_path, ready, database, company):
    jobs, review = processor(tmp_path, ready, database, company)
    jobs.enqueue(review.key)
    jobs._phase(jobs.jobs()[0], "ready")
    asyncio.run(jobs.submitter.submit(review.key))
    assert len(orders(company)) == 1
    asyncio.run(jobs.run_pending())
    assert len(orders(company)) == 1 and jobs.jobs()[0]["phase"] == "done"


def test_technical_geography_sent_unresolved_with_partial_fields(
    tmp_path, ready, database, company
):
    jobs, review = processor(tmp_path, ready, database, company)

    class Failed:
        async def resolve_geography(self, request):
            return GeoResolution(
                draft_id=request.order.draft_id,
                input_fingerprint=GeoResolution.fingerprint_for(
                    request.order, country_code=request.country_context
                ),
                evaluated_at=utc_now(),
                status="failed",
                mapping_version=request.company_geography.mapping_version,
                locality="Known locality",
                reasons=("provider_unavailable",),
            )

    jobs.checker = OrderChecker(Failed(), company)
    jobs.enqueue(review.key)
    asyncio.run(jobs.run_pending())
    result = jobs.submitter.store.load(review.key).journal.request.geo_resolution
    assert result.status == "unresolved" and result.locality == "Known locality"
    assert result.route_id is None and "provider_unavailable" in result.reasons


def test_notification_failure_does_not_repeat_creation_or_send(tmp_path, ready, database, company):
    jobs, review = processor(tmp_path, ready, database, company)
    jobs.enqueue(review.key)
    jobs.reviewer.messaging.send_text = AsyncMock(side_effect=OSError("send interrupted"))
    asyncio.run(jobs.run_pending())
    assert jobs.jobs()[0]["phase"] == "blocked"
    asyncio.run(jobs.run_pending())
    assert len(orders(company)) == 1
    assert jobs.reviewer.messaging.send_text.await_count == 1


def test_deferred_checker_never_invokes_geography(ready):
    _, review, checker = ready
    checker.geography.resolve_geography = AsyncMock(side_effect=AssertionError("must not resolve"))
    checker.defer_geography = True
    checks = asyncio.run(checker.check_order(review.request))
    assert checks.geo_resolution.status == "unresolved"
    assert not checks.blocks_submission
    checker.geography.resolve_geography.assert_not_awaited()


def test_stale_confirmation_and_revision_cannot_attach_background_results(ready):
    import pytest

    from wasel_core.checking import ReviewRefused

    reviewer, review, checker = ready
    checks = asyncio.run(checker.check_order(review.request))
    with pytest.raises(ReviewRefused, match="review_changed"):
        reviewer.attach_background_checks(review.key, checks, expected_revision=review.revision - 1)
    changed = checks.request.model_copy(update={"country_context": "US"})
    # Input binding is validated before any replacement can be saved.
    with pytest.raises(ValueError):
        reviewer.attach_background_checks(
            review.key,
            checks.model_copy(update={"request": changed}),
            expected_revision=review.revision,
        )
    assert reviewer.store.load(review.key) == review


def test_notification_claim_survives_restart_without_resend(tmp_path, ready, database, company):
    jobs, review = processor(tmp_path, ready, database, company)
    jobs.enqueue(review.key)
    jobs._phase(jobs.jobs()[0], "notification_claimed")
    asyncio.run(jobs.run_pending())
    assert not orders(company)
    assert jobs.jobs()[0]["phase"] == "notification_claimed"


def test_background_checks_use_and_save_the_expanded_company_snapshot(
    tmp_path, ready, database, company
):
    from wasel_core.domain.geographic_resolution import CompanyGeoArea, CompanyGeoAssignment

    jobs, review = processor(tmp_path, ready, database, company)

    class Expanded:
        async def resolve_with_context(self, request):
            area = CompanyGeoArea(
                reference="fixture:new-area",
                name="Specific place",
                assignments=(CompanyGeoAssignment(branch_id="B2", route_id="R2"),),
            )
            snapshot = request.company_geography.model_copy(
                update={"areas": (*request.company_geography.areas, area)}
            )
            result = GeoResolution(
                draft_id=request.order.draft_id,
                input_fingerprint=GeoResolution.fingerprint_for(
                    request.order, country_code=request.country_context
                ),
                evaluated_at=utc_now(),
                status="resolved",
                locality="Specific place",
                branch_id="B2",
                route_id="R2",
                mapping_version=snapshot.mapping_version,
                evidence_references=("fixture:new-area", "fixture:google"),
            )
            assert not request.accepts_result(result)
            return result, snapshot

    jobs.checker = OrderChecker(Expanded(), company)
    jobs.enqueue(review.key)
    asyncio.run(jobs.run_pending())
    assert jobs.jobs()[0]["phase"] == "done"
    saved = jobs.reviewer.store.load(review.key)
    assert saved.checks.geo_resolution.route_id == "R2"
    assert saved.request.geographic_request().accepts_result(saved.checks.geo_resolution)
    assert jobs.submitter.store.load(review.key).journal.request.geo_resolution.route_id == "R2"


def test_job_lock_files_clean_up_on_release_and_completion_while_active_locks_block(
    tmp_path, ready, database, company
):
    jobs, review = processor(tmp_path, ready, database, company)
    lock_path = tmp_path / "direct.lock"
    with exclusive(lock_path) as owned:
        assert owned
        assert lock_path.exists()
        with exclusive(lock_path) as second:
            assert not second
        assert lock_path.exists()
    assert not lock_path.exists()

    jobs.enqueue(review.key)
    asyncio.run(jobs.run_pending())
    assert jobs.jobs()[0]["phase"] == "done"
    assert list(tmp_path.glob("*.lock")) == []
