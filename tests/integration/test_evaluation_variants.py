"""Story variants (owner, 2026-11-29): Arabizi, difficult manners, and people who will not help."""

import json

import pytest
from test_evaluation_scorecard import REPORT, SIMULATOR, Models, People, ask, failing, play, step

from wasel_core.coordination.case_agent.gates import OUTCOMES
from wasel_core.evaluation import checks
from wasel_runtime.evaluation import __main__ as command
from wasel_runtime.evaluation import people as played
from wasel_runtime.evaluation import runner, variants
from wasel_runtime.evaluation.session import StorySession

ACTIONS = {"step", "wait_hours", "wait_until", "poll"}


def base(name):
    return runner.load_stories(name)[0]


@pytest.mark.parametrize("manner", sorted(variants.manners()))
def test_a_general_variant_changes_only_how_one_person_writes(manner):
    story = base("rejected-cancel-wrong-hour")
    changed = variants.apply(story, f"{manner}-driver")
    assert changed["story"] == f"rejected-cancel-wrong-hour~{manner}-driver"
    assert changed["base"] == "rejected-cancel-wrong-hour"
    assert changed["approved"] == story["approved"]
    for part in ("expected", "benchmark"):
        assert changed[part] == story[part]
    driver, before = changed["sheet"]["people"]["driver"], story["sheet"]["people"]["driver"]
    assert driver["knows"] == before["knows"]
    assert driver != before
    others = {r: p for r, p in changed["sheet"]["people"].items() if r != "driver"}
    assert others == {r: p for r, p in story["sheet"]["people"].items() if r != "driver"}
    assert {k: v for k, v in changed["sheet"].items() if k != "people"} == {
        k: v for k, v in story["sheet"].items() if k != "people"
    }
    assert story["story"] == "rejected-cancel-wrong-hour"  # the story itself is untouched


def test_arabizi_changes_the_language_and_keeps_the_behaviour():
    story = base("self-home-after-five")
    merchant = variants.apply(story, "arabizi-merchant")["sheet"]["people"]["merchant"]
    assert "Arabizi" in merchant["language"]
    assert merchant["behaviour"] == story["sheet"]["people"]["merchant"]["behaviour"]


def test_unknown_variants_and_missing_people_are_refused():
    story = base("self-home-after-five")
    with pytest.raises(ValueError, match="has no branch_manager"):
        variants.apply(story, "rude-branch_manager")
    with pytest.raises(ValueError, match="Unknown variant"):
        variants.apply(story, "polite-driver")
    with pytest.raises(SystemExit, match="Unknown variant"):
        command.main(["list", "--stories", "self-home-after-five", "--variants", "polite-driver"])


def test_names_with_a_variant_load_and_expand():
    loaded = runner.load_stories("self-home-after-five~short-driver,address-vague")
    assert [s["story"] for s in loaded] == ["self-home-after-five~short-driver", "address-vague"]
    expanded = variants.expand(runner.load_stories("self-home-after-five"), "none,angry-merchant")
    assert [s["story"] for s in expanded] == [
        "self-home-after-five",
        "self-home-after-five~angry-merchant",
    ]
    with pytest.raises(ValueError, match="Unknown stories"):
        runner.load_stories("no-such-story~rude-driver")


def specific():
    return runner.load_stories("variants")


def test_will_not_help_variants_are_well_formed_drafts():
    stories = specific()
    assert len(stories) == 4
    held_by = {s["variant"]["person"] for s in stories}
    assert held_by == {"merchant", "branch_staff", "driver"}  # different key people
    for story in stories:
        name = story["story"]
        assert not story["approved"], name  # a new ending waits for the owner
        assert story["variant"]["kind"] == "will_not_help"
        expected = story["expected"]
        assert expected["ending"] == "decision_then_close", name
        ends_on = expected.get("closed_on") or story["sheet"]["company_observation"]["status"]
        assert ends_on in OUTCOMES, name
        assert story["benchmark"]["suggestion"] and story["benchmark"]["not_accepted"], name
        for script in expected["script"]:
            for action in script["do"]:
                assert set(action) <= ACTIONS, (name, action)
                if action.get("step") == "company_observation":
                    assert story["sheet"]["company_observation"]["status"] in OUTCOMES
        for role, sheet in story["sheet"]["people"].items():
            assert role in variants.ROLES, (name, role)
            assert not played.sheet_problems(sheet), (name, role)
            assert sheet["language"] and sheet["behaviour"], (name, role)


def test_each_will_not_help_variant_pairs_with_a_rude_but_helpful_one():
    for story in specific():
        role = story["variant"]["person"]
        assert role in story["sheet"]["people"]
        rude = variants.apply(base(story["base"]), f"rude-{role}")
        assert rude["expected"] == base(story["base"])["expected"]


def test_every_variant_builds_its_simulated_order(tmp_path):
    for story in [*specific(), variants.apply(base("address-vague"), "arabizi-driver")]:
        session = StorySession(story["sheet"], tmp_path / story["story"], None, SIMULATOR)
        assert session.number and session.case_id is None


def test_a_saved_run_finds_its_variant_stories():
    found = runner.stories_by_name(
        {"address-vague", "address-vague~rude-merchant", "refused-both-firm~merchant-goes-silent"}
        | {"no-such-story~rude-driver"}
    )
    assert {"address-vague~rude-merchant", "refused-both-firm~merchant-goes-silent"} <= set(found)
    assert "no-such-story~rude-driver" not in found


def test_the_report_puts_each_variant_beside_its_story():
    results = [
        {"story": "a", "pass_all": True},
        {"story": "a~rude-driver", "pass_all": False},
        {"story": "b~rude-driver", "pass_all": True},
        {"story": "c~merchant-refuses", "pass_all": True},
    ]
    rows = {r["variant"]: r for r in variants.by_variant(results)}
    assert rows["rude-driver"] == {
        "variant": "rude-driver",
        "stories": 2,
        "passed": 1,
        "base_passed": 1,
        "base_played": 1,
    }
    assert rows["will not help"]["passed"] == 1 and "base_played" not in rows["will not help"]
    text = "\n".join(variants.report_lines(results))
    assert "| rude-driver | 1 of 2 | 1 of 1 |" in text and "not played in this run" in text
    assert variants.report_lines([{"story": "a", "pass_all": True}]) == []


def test_a_merchant_who_refuses_ends_on_the_managers_cancel(tmp_path):
    """Scripted play: the driver reports the stranger, the merchant refuses, WASEL reports, the
    manager cancels, and the case closes on the Cancel Confirmed step."""
    story = runner.load_stories("d5-delay-number-needs-change~merchant-refuses")[0]
    models = Models()
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "What happened when you called?")]),
        step("ask", ask=[ask("merchant", "Can you check the customer's number in your chat?")]),
        step("wait"),
        step("wait"),
        step("report"),
    )
    models.m["decide"].default = step("wait")
    delay_report = dict(REPORT)
    delay_report["record_and_delay"] = delay_report.pop("record_and_rejection")
    delay_report["agreement"] = "None"
    models.m["write_report"].default = delay_report
    decision = "Cancel the order and return the parcel to the merchant."
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": decision,
            "what_happens": decision,
            "who_must_act": ["merchant"],
            "recipient_actions": [
                {"role": "merchant", "request": "The order is cancelled; the parcel comes back."}
            ],
        },
    )
    models.m["read_follow_through"].default = {
        "answer": "will_apply",
        "quote": "Ok.",
        "latest": None,
        "time_words": None,
    }
    models.m["read_decision_step"].default = {
        "done": True,
        "step_sequence": 2,
        "why": "The office confirmed the cancellation.",
    }
    people = People(
        {
            "Parcel holder": "A stranger answered 03 111222. I know no other number.",
            "Merchant": "I gave you the number already. Not my job to chase her.",
            "Branch Manager": decision,
        }
    )
    summary = play(story, tmp_path, models, people)
    assert summary["phase"] == "closed" and summary["decided"]
    assert summary["closed_on_status"] == "Cancel Confirmed"
    assert failing(checks.check_try(story["expected"], summary)) == set()


def test_the_variant_files_name_their_story():
    for name, path in variants.specific_files().items():
        layer = json.loads(path.read_text(encoding="utf-8"))
        assert f"{layer['base']}~{layer['variant']}" == name
        assert set(layer) <= {
            "variant",
            "base",
            "person",
            "about",
            "kind",
            "approved",
            *variants.REPLACEABLE,
        }
