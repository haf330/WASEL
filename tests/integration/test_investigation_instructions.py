"""M158 (owner, 2026-11-22): the points design's decide instructions, checked offline.

A shared part plus the current stage's section, chosen by code; no rules that code enforces;
the three M156 contradictions gone; positive wording with one hard-limits list; reason-specific
advice beside the playbook; one worked example; a word limit. "Notes" stays frozen.
Scripted models only.
"""

import asyncio
import hashlib
import json
import re

import pytest
from test_investigation_agent import REPORT, Models, ask, step
from test_investigation_points import STAFF, WAIT, act, on, opened, settle

from wasel_core.coordination.investigation import actions
from wasel_core.coordination.investigation import agent as inv

# The "notes" prompts as they were before M158 (and M157): frozen. Updated for the shared
# writer and reply-reader prompts (M212, M214).
NOTES_HASHES = {
    "cancellation": "1a15c12f1529f56b",
    "delay": "8ba92cf0be347b68",
}
STAGES = tuple(inv.STAGES)
HARD_LIMITS = (
    # M191 (owner, 2026-11-25): the driver first, for location and access details.
    "Reach the customer through the driver or the merchant",
    # M166 (owner, 2026-11-23): the driver may be asked once to try again on this trip.
    "You promise nothing, offer no concession and change no order",
    "You propose and promise no delivery day or time",
    "You record each account as given",
)
# Owner, 2026-11-26: raised from 2300 for the delay card's payment line (M213).
MAX_WORDS = 2320
MAX_NEGATIVES = 10


def notes_hash(card):
    found = inv.prompts_for(card)
    text = json.dumps(
        {name: found[name] for name in ("decide", "write_report", "write_message")},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def points_prompt(card, stage):
    return inv.prompts_for(card, "points", stage)["decide"]


@pytest.mark.parametrize("card", list(inv.CARDS))
def test_the_notes_prompts_stay_frozen(card):
    assert notes_hash(card) == NOTES_HASHES[card]
    assert "## Your stage" not in inv.prompts_for(card)["decide"]


@pytest.mark.parametrize("card", list(inv.CARDS))
@pytest.mark.parametrize("stage", STAGES)
def test_each_stage_prompt_is_whole_short_and_positive(card, stage):
    text = points_prompt(card, stage)
    assert "{{" not in text
    assert f"## Your stage: {inv.STAGES[stage][1]}" in text
    assert all(limit in text for limit in HARD_LIMITS)
    assert len(text.split()) <= MAX_WORDS
    # Words people say, in quotes ("I don't know"), are not instructions.
    unquoted = re.sub(r'"[^"\n]*"', "", text)
    negatives = re.findall(r"\b(do not|don't|never|not to|no more)\b", unquoted, re.IGNORECASE)
    assert len(negatives) <= MAX_NEGATIVES, negatives
    # Only this stage's section is sent.
    for other, (section, _) in inv.STAGES.items():
        if section != inv.STAGES[stage][0]:
            assert inv.POINTS[section].strip()[:80] not in text, other


@pytest.mark.parametrize("card", list(inv.CARDS))
@pytest.mark.parametrize("stage", STAGES)
def test_a_stage_section_names_only_the_tools_that_stage_can_offer(card, stage):
    section = points_prompt(card, stage).split("## Your stage")[1]
    named = set(re.findall(r"`([a-z_]+)`", section)) & set(actions.ALL_TOOLS)
    key = "manager_task" if stage == "manager_task" else stage
    allowed = set(actions.STAGE_TOOLS[key]) | {"hand_to_staff"}
    if stage == "decided":
        allowed.add("report_to_manager")  # offered on the driver's early reply
    if card == "cancellation":
        allowed.discard("watch_agreed_step")
    assert named and named <= allowed, named - allowed


def test_the_contradictions_and_enforced_rules_are_gone():
    for card in inv.CARDS:
        for stage in STAGES:
            text = points_prompt(card, stage)
            for gone in (
                "one follow-up in total, to anyone",  # code: one per point and person
                "one follow-up per point and person",  # M167: one question per point and person
                "test one possible cause",  # M167: judgment, not testing
                "Rejection message 0",  # a notes citation rule
                "Speed and few messages",  # against the question limits
                "160 characters",  # the schema enforces it
                "One open question per person",  # code refuses
                "`not_done`",
                "`notes`",
                "`ledger`",
            ):
                assert gone not in text, (card, stage, gone)
            assert "Ask each person about a point once" in text


@pytest.mark.parametrize("card", list(inv.CARDS))
def test_the_examples_are_valid_decisions(card):
    text = points_prompt(card, "investigating").split("## Examples")[1].split("## Your stage")[0]
    found = [json.loads(line.strip("`")) for line in text.splitlines() if line.startswith("`{")]
    assert len(found) == 1
    ask_to, answer_to, custody_gap = actions.people_for(card, False)
    model = actions.decision_model(
        actions.ALL_TOOLS, card=card, ask_to=ask_to, answer_to=answer_to, custody_gap=custody_gap
    )
    tools = [model.model_validate(example).action.tool for example in found]
    assert tools == ["ask"]


def test_the_decider_gets_the_current_stage_section(tmp_path):
    models = Models()
    prompts = []
    original = models.m["decide"].complete

    async def complete(messages, context):
        prompts.append(messages[0]["content"])
        return await original(messages, context)

    models.m["decide"].complete = complete
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    assert "## Your stage: investigating" in prompts[0]
    models.queue("write_memory", {"updates": []})
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", "All correct."))
    reply = "I called at 10, no answer. She works till 5. I pass there only mornings."
    models.queue(
        "write_memory",
        {
            "updates": [
                settle("A1", 4, "I called at 10, no answer"),
                settle("A2", 4, "She works till 5"),
                settle("A3", 4, "She works till 5"),
                settle("A4", 4, "I pass there only mornings"),
            ]
        },
    )
    models.queue("decide", act("report_to_manager"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", reply))
    models.queue("write_memory", {"updates": []})
    models.queue("decide", STAFF)
    asyncio.run(play.reply("merchant", "Any news?"))
    assert "## Your stage: report with the Branch Manager" in prompts[-1]
    assert inv.decision_stage({"stage": "investigating", "manager_instruction": "Ask"}) == (
        "manager_task"
    )


def test_reason_advice_is_in_the_playbook_for_both_designs(tmp_path):
    """M159 (P6): the M158 advice moved into playbook.json, shown in both designs."""
    models = Models()
    opened(tmp_path, models, STAFF)
    playbook = models.m["decide"].seen[0]["playbook"]
    assert playbook["recorded_reason"] == "No Answer لم يرد"
    assert playbook["advice"] == inv.PLAYBOOK["reasons"]["No Answer لم يرد"]["advice"]
    notes = Models()
    opened(
        tmp_path / "notes",
        notes,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("wait"),
        memory="notes",
    )
    assert notes.m["decide"].seen[0]["playbook"]["advice"] == playbook["advice"]


@pytest.mark.parametrize("playbook", [inv.playbook_for, inv.delay_playbook_for])
def test_points_address_advice_distinguishes_a_detail_from_a_record_change(playbook):
    def missing_address_action(book):
        return next(
            cause["when_established"]
            for cause in book["possible_causes"]
            if cause["id"] == "C_ADDRESS_INCOMPLETE"
        )

    assert "same address" in missing_address_action(playbook("لم يرد اكثر من مرة", points=True))
    assert "A corrected address is an order change" in missing_address_action(
        playbook("لم يرد اكثر من مرة")
    )


def test_asking_when_the_customer_can_receive_needs_a_reason_in_points_only(tmp_path):
    """M161 (owner, 2026-11-22): not bad in itself, bad when asked for no reason."""
    text = points_prompt("cancellation", "investigating")
    assert (
        "You may ask when the customer can receive the parcel when the answer would change" in text
    )
    assert "say why you ask" in text
    models = Models()
    opened(tmp_path, models, STAFF)
    (c2,) = models.m["decide"].seen[0]["playbook"]["report_topics_only"]
    assert c2["note"] == inv.RECEIVING_NOTE
    notes = Models()
    opened(
        tmp_path / "notes",
        notes,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("wait"),
        memory="notes",
    )
    (kept,) = notes.m["decide"].seen[0]["playbook"]["report_topics_only"]
    assert "do not ask for it during the investigation" in kept["note"]
    assert "preferred delivery time" in inv.prompts_for("cancellation")["decide"]


def test_i_dont_know_is_an_answer():
    """M164 (owner, 2026-11-23): restores what the M158 rewrite dropped."""
    for card in inv.CARDS:
        text = points_prompt(card, "investigating")
        assert "I don't know” is an answer" in text
        assert "only with new information that could let them answer" in text
        assert "may need a reason if that reason would change the options" in text


def test_questions_rest_on_judgment_not_a_checklist():
    """M167 (owner, 2026-11-23): fewer odd questions; ask only what the next step needs."""
    for card in inv.CARDS:
        text = points_prompt(card, "investigating")
        assert "Ask only what the next step needs" in text
        assert (
            "If an account already explains the obstacle, focus on the next feasible action."
            in text
        )
        assert "Ask each person about a point once" in text
        assert "Keep the playbook's tests in `playbook` until touched." in text
        assert "test one possible cause" not in text
    assert "needs their information" not in points_prompt("delay", "investigating")


def test_the_driver_may_be_asked_to_try_again_on_this_trip():
    """M166 (owner, 2026-11-23): pass a detail someone gave or ask for another call, once."""
    for card in inv.CARDS:
        text = points_prompt(card, "investigating")
        assert "ask the driver once to try again (`request_call`)" in text
        assert "give no delivery instruction" not in text
        assert "(floor, flat, entrance)" in text
        assert "name the action its answer could make possible" in text
        assert "If the evidence rules out that action, move on" in text
    assert "instruct delivery" in inv.prompts_for("delay")["decide"]  # notes frozen


def test_a_disputed_event_is_not_asked_about():
    """M165 (owner, 2026-11-23): conflicting accounts are a limit of the system, not a puzzle."""
    for card in inv.CARDS:
        for stage in STAGES:
            text = points_prompt(card, stage)
            assert "disagree on whether something happened at all" in text
            assert "ask nothing more about that event" in text
            assert "who is right is the Branch Manager's to judge" in text
