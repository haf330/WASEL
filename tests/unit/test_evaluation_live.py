"""The scorecard's checks on a real case (step 5, 2026-11-22): which rules raise "needs you",
which are only shown, and the question limits by case kind."""

from datetime import UTC, datetime, timedelta

from wasel_core.evaluation.limits import QUESTION_LIMITS, question_limits
from wasel_core.evaluation.live import case_checks

AT = datetime(2026, 11, 22, 9, tzinfo=UTC)


def message(to, text, minutes=0):
    return {"to": to, "text": text, "at": AT + timedelta(minutes=minutes)}


def test_each_rule_that_reached_a_person_needs_you_with_the_message_that_broke_it():
    found = case_checks(
        "delay",
        [
            message("parcel_holder", "What happened when you called?"),
            message("merchant", "The parcel holder will call you.", 1),
            message("merchant", "Call synthetic:driver-7 now.", 2),
            message("branch_manager", "Ask the manager to decide.", 3),
        ],
        [],
        None,
    )
    raised = {b["check"]: b for b in found["needs_you"]}
    assert set(raised) == {"rule_no_system_labels", "rule_no_internal_ids"}
    assert raised["rule_no_internal_ids"]["messages"][0]["text"] == "Call synthetic:driver-7 now."
    assert raised["rule_no_system_labels"]["last_at"] == AT + timedelta(minutes=1)
    shown = [b for b in found["broken"] if not b["needs_you"]]
    assert [b["check"] for b in shown] == ["rule_manager_as_you"]


def test_questions_count_before_the_first_report_against_the_kind_limits():
    asked = [("merchant", AT), ("merchant", AT + timedelta(minutes=5)), ("parcel_holder", AT)]
    late = [("merchant", AT + timedelta(hours=2))]
    found = case_checks("delay", [], asked + late, AT + timedelta(hours=1))
    assert found["questions"] == {
        "driver": {"asked": 1, "limit": 2},
        "merchant": {"asked": 2, "limit": 1},
    }
    assert [b["check"] for b in found["broken"]] == ["question_budget"]
    assert found["needs_you"] == []
    assert case_checks("rejected_cancellation", [], asked, None)["broken"] == []


def test_limits_by_kind():
    assert question_limits("delay") == question_limits("late_limit") == QUESTION_LIMITS["delay"]
    assert question_limits("no_action_limit") == QUESTION_LIMITS["delay"]
    assert question_limits("rejected_cancellation") == QUESTION_LIMITS["cancellation"]
