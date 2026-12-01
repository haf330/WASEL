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
# The 14 stories moved into the app on 2026-11-28 keep the budget written with each; budgets are
# counted and shown but no longer fail a play (owner, 2026-11-28, "Yes, fix 1 to 3"; EV6).
OWN_BUDGET = "its own budget, owner-approved with the story (2026-11-28)"
# Stories whose approved budget differs from the default for their kind, and why.
STORY_EXCEPTIONS = {
    "parcel-never-with-driver": "an evasive driver needs three questions (owner, 2026-11-21)",
    "unclear-merchant-says-ok": "a bare 'ok' must be asked again (owner, 2026-11-21)",
    "clock-waiting-scheduled-transfer": OWN_BUDGET,
    "edge-misdialled-number-delay": OWN_BUDGET,
    "plan-changes-driver-reassigned": OWN_BUDGET,
    "rejected-cancel-complete-reason-fast-report": OWN_BUDGET,
    "rejected-cancel-decided-attempt-fails": OWN_BUDGET,
    "rejected-cancel-held-at-customer-request": OWN_BUDGET,
    "rejected-cancel-manager-changes-time": OWN_BUDGET,
    "rejected-cancel-manager-picks-saturday": OWN_BUDGET,
    "rejected-cancel-merchant-no-time": OWN_BUDGET,
    "rejected-cancel-reason-is-shop-guess": OWN_BUDGET,
    "rejected-cancel-torn-carton": OWN_BUDGET,
    "rejected-cancel-wrong-hour": OWN_BUDGET,
    "system-driver-messages-fail": OWN_BUDGET,
    "unclear-driver-says-done": OWN_BUDGET,
    "unclear-pickup-himself": OWN_BUDGET,
    "refused-really-postponed": (
        "the driver gives the customer's words only when asked for them, so the table's path "
        "needs a third question (2026-12-01 story review; owner: apply what you see fit)"
    ),
    "rejected-cancel-shop-guess-condition": (
        "asking the driver whether he can take tomorrow's attempt (row 5) is a third question "
        "(2026-12-01 story review; owner: apply what you see fit)"
    ),
    "system-down-when-watch-due": (
        "one question to the driver; any question while the record is down shows as a note "
        "(2026-12-01 story review; owner: apply what you see fit)"
    ),
    "delay-transfer-wrong-branch-round": (
        "a low-risk first delay is only watched, so nobody is asked (owner, 2026-11-29)"
    ),
}


def question_limits(trigger: CaseTrigger | str) -> dict[str, int]:
    return dict(QUESTION_LIMITS[KIND[CaseTrigger(trigger)]])
