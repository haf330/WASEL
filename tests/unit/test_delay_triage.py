"""Delay triage risk rule (owner, 2026-11-28, option A). Deterministic; no model."""

import json

import pytest

from wasel_core.coordination.investigation import triage

LOW = ["Request Postpone طلب تأجيل", "سيتم توصيله في المرة الثانية", "Transfer تحويل لمنطقة اخرى"]


@pytest.mark.parametrize("reason", LOW)
def test_a_low_risk_label_on_a_first_delay_is_low(reason):
    assert triage.delay_risk([reason]) == "low"
    assert triage.delay_risk([f"  {reason} "]) == "low"


@pytest.mark.parametrize("reason", triage.RISK["high_risk_examples"])
def test_every_other_real_label_is_high(reason):
    assert triage.delay_risk([reason]) == "high"


def test_both_forms_of_the_wants_to_open_label_are_listed_high():
    listed = triage.RISK["high_risk_examples"]
    assert "يريد فتح الطرد" in listed and "طلب فتح الطرد" in listed


@pytest.mark.parametrize(
    "reason", [None, "", "Other", "postponed", "Request Postpone", "طلب تأجيل"]
)
def test_unknown_or_missing_labels_are_high(reason):
    assert triage.delay_risk([reason]) == "high"


def test_old_english_labels_map_through_old_labels():
    assert triage.delay_risk(["will be delivered next time"]) == "low"
    for old in set(triage.OLD_LABELS) - {"will be delivered next time"}:
        assert triage.delay_risk([old]) == "high"


@pytest.mark.parametrize("reasons", [[LOW[0], LOW[0]], [LOW[1], "No Answer لم يرد"], LOW, []])
def test_a_second_or_later_delay_or_no_delay_is_high(reasons):
    assert triage.delay_risk(reasons) == "high"


def test_the_table_is_data_and_lists_do_not_overlap():
    path = triage.Path(triage.__file__).parent / "delay_risk.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data["low_risk_first_delay"]).isdisjoint(data["high_risk_examples"])
    assert data["quiet_watch_hours"] == 48


# Written for the quiet watch itself (owner, 2026-11-28, option A; approved 2026-11-29).
QUIET_WATCH_STORIES = {"delay-transfer-wrong-branch-round"}


def test_every_approved_delay_story_still_opens_with_an_investigation():
    """No approved story starts on a low-risk first delay, so each plays as before the rule."""
    folder = triage.Path(triage.__file__).parents[3] / "wasel_runtime" / "evaluation" / "stories"
    checked = 0
    for path in sorted(folder.glob("*.json")):
        story = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(story, dict) or not story.get("approved"):
            continue
        sheet = story.get("sheet") or {}
        if sheet.get("entry") != "delay":
            continue
        reasons = [s.get("reason") for s in sheet["steps"] if s.get("status") == "Delayed"]
        expected = "low" if story["story"] in QUIET_WATCH_STORIES else "high"
        assert triage.delay_risk(reasons) == expected, path.name
        checked += 1
    assert checked >= 25
