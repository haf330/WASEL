"""Loop rework step 4 (owner, 2026-11-28): the charter and the guides code picks.

Structure only: which guide a case gets, and that the texts keep the owner's rules (no
September numbers, no shouting, no assumed gender, a short charter). Wording quality is the
owner's reading and, later, real plays.
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from wasel_core.coordination.case_agent import instructions as ins
from wasel_core.coordination.case_agent.act import SKILLS
from wasel_core.coordination.case_agent.tools import EXTRA_SKILLS, TOOLS
from wasel_core.coordination.case_file import Plan, Step
from wasel_core.coordination.investigation.triage import OLD_LABELS

ALL = sorted(ins.HERE.rglob("*.md")) + sorted(SKILLS.glob("*.md"))
INVESTIGATION = Path(ins.__file__).parents[1] / "investigation"


class Case:
    def __init__(self, trigger):
        self.trigger = trigger


class File:
    def __init__(self, reasons=(), plans=()):
        self.steps = tuple(
            Step(number=n, status="Delayed", reason=r, holder="d", at="x", ago="y")
            for n, r in enumerate(reasons, start=1)
        )
        self.plans = tuple(
            Plan(number=n, state=s, text="p", made="x") for n, s in enumerate(plans, start=1)
        )


def test_every_reason_the_playbooks_and_stories_know_has_its_own_guide():
    playbook = json.loads((INVESTIGATION / "playbook.json").read_text(encoding="utf-8"))
    delay = json.loads((INVESTIGATION / "delay_playbook.json").read_text(encoding="utf-8"))
    known = set(playbook["reasons"]) | set(delay["matching_cancellation_reasons"])
    for cause in delay["additional_causes"]:
        known |= set(cause["matches"])
    known |= set(OLD_LABELS.values())
    for reason in known:
        assert reason in ins.REASONS, reason
    for guide in set(ins.REASONS.values()) | {"other"}:
        assert (ins.HERE / f"{ins._reason_part(guide)}.md").exists(), guide


def test_the_export_labels_without_their_own_guide_get_the_closest_one():
    # Owner, 2026-12-02: these went to the general guide before.
    assert ins.reason_of(File(["Specific Time طلب توصيل بوقت محدد"])) == "postponed"
    assert ins.reason_of(File(["Wrong Item الطرد خطأ"])) == "refused"
    file = File(["Change Address تغيير عنوان"])
    assert ins.reason_of(file) == "address_and_pin"
    assert "# Guide: address details and map pins" in ins.instructions_for(
        SimpleNamespace(trigger="delay"), SimpleNamespace(steps=file.steps, plans=[])
    )


def test_old_story_labels_read_as_the_company_label():
    assert ins.reason_of(File(["Customer refused"])) == "refused"
    assert ins.reason_of(File(["A label nobody wrote a guide for"])) == "other"
    assert ins.reason_of(File()) == "long_wait"
    assert ins.reason_of(File(["Request Postpone طلب تأجيل", "No Answer لم يرد"])) == "no_answer"


@pytest.mark.parametrize(
    ("plans", "stage"),
    [
        ((), "finding_the_cause"),
        (("proposed",), "waiting_for_the_manager"),
        (("approved", "out_of_date"), "waiting_for_the_manager"),
        (("approved",), "after_the_decision"),
        (("changed",), "after_the_decision"),
        (("declined",), "finding_the_cause"),
    ],
)
def test_the_stage_follows_the_latest_plan(plans, stage):
    assert ins.stage_of(File(plans=plans)) == stage


def test_a_case_gets_the_charter_then_its_kind_reason_and_stage():
    text = ins.instructions_for(Case("rejected_cancellation"), File(["No Answer لم يرد"]))
    order = [
        text.index("# WASEL case agent"),
        text.index("# This case: a rejected cancellation"),
        text.index("# Why it failed: nobody answered"),
        text.index("# Stage: finding the cause"),
    ]
    assert order == sorted(order)
    delay = ins.instructions_for(Case("delay"), File(["Transfer تحويل لمنطقة اخرى"], ["proposed"]))
    assert "# This case: a delay" in delay and "# Stage: waiting for the manager" in delay


def test_the_extra_guides_the_agent_can_open_exist():
    for name in EXTRA_SKILLS:
        assert (SKILLS / f"{name}.md").exists(), name


def test_the_charter_names_only_real_tools_and_stays_short():
    charter = (ins.HERE / "charter.md").read_text(encoding="utf-8")
    for named in re.findall(r"`([a-z_]+)`", charter):
        assert named in TOOLS, named
    # Owner, 2026-12-01: one decision section in the charter replaced rules spread over the
    # guides, so the charter grew and the guides shrank; the longest wake stays about the same.
    # Owner, 2026-12-02: "do not mess things up because of the limits"; raised so reasoning
    # fixes from the message hunt need not cut useful guidance. Raised again for the role review,
    # and for the owner's promise-timing line (2026-12-04), and for the line that an attempt by
    # someone other than the parcel's holder is the branch's (owner, 2026-12-04).
    assert len(charter.split()) < 2875
    longest = max(
        len(ins.instructions_for(type("Case", (), {"trigger": trigger})(), file).split())
        for trigger in ("rejected_cancellation", "late_limit")
        for file in _files_for_every_reason_and_stage()
    )
    assert longest < 4075  # the promise-timing line and the branch-arranged attempt (2026-12-04)
    goals = re.findall(r"^\d+\. \*\*", charter, flags=re.M)
    assert len(goals) == 11


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_the_texts_keep_the_owners_rules(path):
    text = path.read_text(encoding="utf-8")
    assert "%" not in text, "September numbers stay in code"
    assert not re.search(r"\b\d+\s*(?:hours?|days?|h)\b", text), "no typical durations"
    assert not re.search(r"\b(MUST|NEVER|ALWAYS|CRITICAL|IMPORTANT)\b", text)
    assert not re.search(r"\b(he|she|him|her|his|hers|himself|herself)\b", text, re.I)


def test_the_instructions_have_a_version():
    assert ins.instructions_version().startswith("case-instructions:")


def _files_for_every_reason_and_stage():
    from types import SimpleNamespace

    steps = [SimpleNamespace(reason=label) for label in [*ins.REASONS, None]]
    plans = [[], [SimpleNamespace(state="proposed")], [SimpleNamespace(state="approved")]]
    return [
        SimpleNamespace(steps=[step] if step.reason else [], plans=plan)
        for step in steps
        for plan in plans
    ]
