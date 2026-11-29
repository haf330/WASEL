"""M159 (owner, 2026-11-22): the investigator's playbooks and role limits, checked offline.

Every test has an id, a question and a real role (or a check tool); an id means one question;
no test uses a core point's id; every cause says what follows once it is established; the delay
view has the same parts as the cancellation view; the wording is neutral; and every recorded
reason the test stories play is covered or listed as general-only (T009).
"""

import json
import re
from pathlib import Path

import pytest

from wasel_core.coordination.investigation import agent as inv
from wasel_core.coordination.investigation import base
from wasel_core.coordination.investigation import points as case_points

HERE = Path(inv.__file__).parent
ROOT = Path(__file__).resolve().parents[2]
ROLES = {"parcel_holder", "merchant", "branch_staff"}
CORE_IDS = {pid for kind in case_points.CORE.values() for pid, _, _ in kind} | {
    pid for kind in case_points.OPTIONAL.values() for pid, _, _ in kind
}
# Reasons the stories play that only the general causes cover, until the company says what its
# reasons mean (T009; P9: no new reasons now).
GENERAL_ONLY = {
    "No Reason لا يوجد سبب",
    "Numerous Postpone تأجيل أكثر من مرة",
    # The six real-reason stories (owner, 2026-11-29); the case agent has its own reason guides.
    "Request Postpone طلب تأجيل",
    "Not Ordered مش طالب",
    "Wrong Item الطرد خطأ",
    "يريد فتح الطرد",
    "No Whatsapp - لا يوجد واتس اب",
    "Transfer تحويل لمنطقة اخرى",
}
REASONS = [None, *inv.PLAYBOOK["reasons"]]


def views():
    for reason in REASONS:
        yield "cancellation", reason, inv.playbook_for(reason)
        yield "delay", reason, inv.delay_playbook_for(reason)
    for cause in inv.DELAY_PLAYBOOK["additional_causes"]:
        for reason in cause["matches"]:
            yield "delay", reason, inv.delay_playbook_for(reason)


def questions_in(book):
    found = list(book["first"]) + list(book["customer_side"])
    for cause in book["possible_causes"]:
        found += cause["tests"]
    return found


def test_every_test_has_an_id_a_question_and_a_real_role():
    for kind, reason, book in views():
        for test in questions_in(book):
            assert {"id", "question", "who"} <= test.keys(), (kind, reason, test)
            who = test["who"] if isinstance(test["who"], list) else [test["who"]]
            assert set(who) <= ROLES, (kind, reason, test)
        for check in book["checks"]:
            assert check["tool"] in base.CHECK_TOOLS and check["id"], check


def test_an_id_means_one_question_and_no_test_uses_a_core_point_id():
    questions = {}
    for kind, reason, book in views():
        for test in questions_in(book):
            assert test["id"] not in CORE_IDS, (kind, reason, test["id"])
            if kind == "cancellation":
                questions.setdefault(test["id"], set()).add(test["question"])
    assert all(len(found) == 1 for found in questions.values()), {
        k: v for k, v in questions.items() if len(v) > 1
    }


def test_every_playbook_test_becomes_its_own_point():
    for kind, reason, book in views():
        points = case_points.catalogue(kind, book)
        for test in questions_in(book):
            point = points[test["id"]]
            assert point.core or point.label == test["question"], (kind, reason, test["id"])


def test_every_cause_says_what_follows_once_established():
    raw = list(inv.PLAYBOOK["general"]["causes"]) + list(inv.DELAY_PLAYBOOK["additional_causes"])
    for reason in inv.PLAYBOOK["reasons"].values():
        raw += reason["causes"]
    assert all("when_established" in cause for cause in raw)
    for kind, _, book in views():
        then = inv.PLAYBOOK["then"] if kind == "cancellation" else inv.DELAY_PLAYBOOK["then"]
        for cause in book["possible_causes"]:
            assert cause["when_established"].endswith(then), cause["id"]


def test_the_delay_view_has_the_same_parts_and_no_rewritten_text():
    for reason in REASONS:
        delay, cancellation = inv.delay_playbook_for(reason), inv.playbook_for(reason)
        for part in ("checks", "customer_side", "after_the_cause"):
            assert delay[part] == cancellation[part]
        text = json.dumps(delay)
        assert "then report" not in text.lower().replace("then report it", "")
    postponed = inv.delay_playbook_for("Numerous Postpone تأجيل أكثر من مرة")
    assert "D_POSTPONED" in [cause["id"] for cause in postponed["possible_causes"]]
    clock = inv.delay_playbook_for(None)
    assert "D2" in case_points.catalogue("delay", clock)


@pytest.mark.parametrize("name", ["playbook.json", "delay_playbook.json", "roles.json"])
def test_the_wording_is_neutral_and_the_status_is_current(name):
    text = (HERE / name).read_text(encoding="utf-8")
    assert not re.findall(r"\b(he|his|him|himself|she|her|hers|herself)\b", text, re.IGNORECASE)
    status = json.loads(text)["status"]
    assert "T009" in status and "experiment" not in status.lower()
    assert "requires owner approval" not in status


def test_every_reason_the_stories_play_is_covered_or_listed():
    files = list((ROOT / "src/wasel_runtime/evaluation/stories").glob("*.json"))
    files.append(ROOT / "tests/fixtures/coordination_scenarios.json")
    played = set()
    for file in files:
        played |= set(re.findall(r'"reason": "([^"]+)"', file.read_text(encoding="utf-8")))
    delay_matches = {
        match.casefold()
        for cause in inv.DELAY_PLAYBOOK["additional_causes"]
        for match in cause["matches"]
    }
    for played_label in played:
        reason = inv.OLD_LABELS.get(played_label, played_label)
        assert (
            reason in inv.PLAYBOOK["reasons"]
            or reason.casefold() in delay_matches
            or reason in GENERAL_ONLY
        ), reason


def test_an_old_story_label_gets_the_company_label_playbook():
    """2026-11-28: stories not yet converted keep the playbook of the company's own label."""
    for old, label in inv.OLD_LABELS.items():
        for view in (inv.playbook_for, inv.delay_playbook_for):
            assert view(old)["possible_causes"] == view(label)["possible_causes"], old
