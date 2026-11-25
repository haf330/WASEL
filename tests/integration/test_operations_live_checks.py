"""Step 5 (owner, 2026-11-22): the scorecard's checks on real cases, from saved records.

A broken message rule puts the case in "needs you" until staff mark it reviewed; wording and
question counts are shown and counted only; the quality numbers count open cases and cases
closed in the last 7 days; test runs never appear."""

from datetime import timedelta
from uuid import uuid4

from test_operations_case_views import NOW, saved  # noqa: F401  (fixture)
from test_service import world  # noqa: F401  (fixture)

from wasel_runtime.case_views import case_views
from wasel_runtime.operations import Operations


def sent(saved, text, at=NOW, thread=None):  # noqa: F811
    message, _ = saved.store.claim_outbound(
        thread or saved.thread, (saved.key,), text, dedupe_key=str(uuid4()), at=at
    )
    saved.store.mark_outbound_sent(message.message_id, actor="staff", at=at)
    return message


def row(saved):  # noqa: F811
    return next(r for r in case_views(saved.service) if r["order"] == "ORDER-1")


def schedule_check(saved):  # noqa: F811
    """A next check, so "No next check" does not decide "needs you" in these tests."""
    from wasel_core.domain.coordination import CaseDeadline

    saved.store.schedule_deadline(
        "shop",
        CaseDeadline(
            case_id=saved.case.case_id,
            kind="reminder",
            thread_id=saved.thread,
            due_at=NOW + timedelta(hours=3),
            created_at=NOW,
        ),
    )


def test_a_clean_message_raises_nothing(saved):  # noqa: F811
    schedule_check(saved)
    sent(saved, "ORDER-1: What has the customer told you about the delivery?")
    found = row(saved)
    assert not found["needs_you"] and found["checks"]["broken"] == []
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert "No message rule broken" in page


def test_a_broken_rule_needs_you_until_reviewed_and_again_after_a_new_break(saved, world):  # noqa: F811
    world.now = NOW + timedelta(hours=1)  # the service clock runs after the saved case
    schedule_check(saved)
    sent(saved, "ORDER-1: The parcel holder will call you back.")
    found = row(saved)
    assert found["needs_you"] and found["flags"] == ["Message broke a rule: a system label"]
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert "Checks" in page and "A system label" in page and "parcel holder will call" in page

    operations = Operations(saved.service)
    quality = operations.view()["live_quality"]
    assert quality["rule_broken"] == 1 and quality["waiting"][0]["order"] == "ORDER-1"
    production = saved.client.get("/operations/production").text
    assert "Broken message rules" in production and "Mark as reviewed" in production
    assert 'name="back" value="/operations/production"' in production

    done = operations.act(
        action_id="r-1",
        actor="Fixture Staff",
        action="mark_reviewed",
        target=str(saved.case.case_id),
    )
    assert done["result"] == "done"
    assert not row(saved)["needs_you"]
    assert operations.view()["live_quality"]["waiting"] == []
    assert operations.view()["live_quality"]["rule_broken"] == 1  # still counted
    assert "reviewed" in saved.client.get(f"/operations/cases/{saved.case.case_id}").text

    later = saved.service.clock() + timedelta(hours=1)
    sent(saved, "ORDER-1: Ok. synthetic:driver-7 will come.", at=later)
    assert row(saved)["flags"] == ["Message broke a rule: an internal id"]


def test_wording_and_question_counts_are_shown_not_raised(saved):  # noqa: F811
    schedule_check(saved)
    for n in range(3):
        saved.store.trace(
            saved.case,
            "open_asked",
            NOW + timedelta(minutes=n),
            thread_id=str(saved.thread),
            to="merchant",
        )
    found = row(saved)
    checked = found["checks"]
    assert checked["questions"] == {"merchant": {"asked": 3, "limit": 1}}  # a delay: 1 allowed
    assert [b["check"] for b in checked["broken"]] == ["question_budget"]
    assert not found["needs_you"]
    assert Operations(saved.service).view()["live_quality"]["over_limit"] == 1
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert "Over the question limit" in page and "merchant 3 of 1" in page


def test_review_is_refused_for_unknown_or_closed_cases(saved):  # noqa: F811
    operations = Operations(saved.service)

    def review(target, action_id):
        return operations.act(
            action_id=action_id, actor="Fixture Staff", action="mark_reviewed", target=target
        )["result"]

    assert review("not-a-case", "x-1") == "refused: that is not a case"
    assert review(str(uuid4()), "x-2") == "refused: no such case"
    saved.store.close_case("shop", saved.case.case_id, closed_by="staff", reason="done", at=NOW)
    assert review(str(saved.case.case_id), "x-3") == "refused: the case is closed"


def test_closed_cases_count_for_seven_days_then_drop_out(saved, world):  # noqa: F811
    sent(saved, "ORDER-1: The parcel holder will call you back.")
    world.now = NOW + timedelta(days=10)
    saved.store.close_case(
        "shop", saved.case.case_id, closed_by="staff", reason="done", at=world.now
    )
    quality = Operations(saved.service).view()["live_quality"]
    assert quality["cases"] == 1 and quality["rule_broken"] == 1 and quality["waiting"] == []
    old = saved.opened("ORDER-OLD")
    saved.store.close_case(
        "shop", old.case_id, closed_by="staff", reason="done", at=NOW + timedelta(days=1)
    )
    assert Operations(saved.service).view()["live_quality"]["cases"] == 1  # 9 days ago: out


def test_only_messages_that_may_have_reached_someone_are_checked(saved):  # noqa: F811
    """Review 2026-11-22, finding 8: a message claimed but not yet sent reached no one."""
    from wasel_core.domain.coordination import OutboundState

    schedule_check(saved)
    saved.store.claim_outbound(
        saved.thread, (saved.key,), "ORDER-1: The parcel holder will call you back.",
        dedupe_key=str(uuid4()), at=NOW,
    )  # fmt: skip
    found = row(saved)
    assert found["checks"]["needs_you"] == [] and found["flags"] == ["Unsent message"]

    unknown, _ = saved.store.claim_outbound(
        saved.thread, (saved.key,), "ORDER-1: Ok. synthetic:driver-7 will come.",
        dedupe_key=str(uuid4()), at=NOW,
    )  # fmt: skip
    saved.store.record_send_outcome(unknown.model_copy(update={"state": OutboundState.UNKNOWN,
                                                               "detail": "timeout"}))  # fmt: skip
    assert [b["check"] for b in row(saved)["checks"]["needs_you"]] == ["rule_no_internal_ids"]
