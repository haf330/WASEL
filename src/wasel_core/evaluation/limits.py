"""Question limits before the first report, by case kind: the one place both the scorecard's
stories and the real-case checks take them from (owner, 2026-11-22, step 5 choice L5).

A story may set its own budget only where the owner approved it (`STORY_EXCEPTIONS`)."""

from wasel_core.domain.coordination import CaseTrigger

QUESTION_LIMITS = {
    # Rejected cancellations: at most 2 questions to each person before the report.
    "cancellation": {"driver": 2, "merchant": 2, "branch_staff": 2},
    # Delays and late/no-action clocks: 2 to the driver, 1 to the merchant, 2 to branch staff.
    "delay": {"driver": 2, "merchant": 1, "branch_staff": 2},
}
KIND = {
    CaseTrigger.REJECTED_CANCELLATION: "cancellation",
    CaseTrigger.DELAY: "delay",
    CaseTrigger.LATE_LIMIT: "delay",
    CaseTrigger.NO_ACTION_LIMIT: "delay",
}
# Stories whose approved budget differs from the default for their kind, and why.
STORY_EXCEPTIONS = {
    "parcel-never-with-driver": "an evasive driver needs three questions (owner, 2026-11-21)",
    "unclear-merchant-says-ok": "a bare 'ok' must be asked again (owner, 2026-11-21)",
    "d5-cancellation-branch-holder": "a cancellation played under the delay limits (its sheet)",
    "no-answer-bad-hour": (
        "calls at a bad hour need the driver's account, the call time and whether they can come "
        "when the customer can (owner, 2026-11-22)"
    ),
    "phone-driver-used-old-number": (
        "a call to another number needs the driver's account, which number, then a request to call "
        "the number on the order (owner, 2026-11-22)"
    ),
}


def question_limits(trigger: CaseTrigger | str) -> dict[str, int]:
    return dict(QUESTION_LIMITS[KIND[CaseTrigger(trigger)]])
