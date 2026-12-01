"""Course baselines in the case agent's slot (owner, 2026-11-30: "Yes, build both").

Baseline A (`manager-first`) is plain code: straight to the manager, the reply to the driver
word for word, close on the record. Baseline B (`simple`) is the case agent's loop with one page
of instructions. Both are played by the same runner and scorecard as the case agent.
"""

import asyncio

import pytest
from test_case_agent_plays import AskThenWait
from test_evaluation_scorecard import SIMULATOR, People, story_named

from wasel_core.coordination.baselines import SIMPLE, ManagerFirstWake
from wasel_core.coordination.case_agent.plug import CaseAgentCoordinator, CaseAgentLoop
from wasel_runtime.evaluation import runner
from wasel_runtime.evaluation.session import ACTOR


def factory_for(built, model=None, **swap):
    def factory(store, messaging, company, policy, clock):
        coordinator = CaseAgentCoordinator(
            store,
            messaging,
            company,
            policy,
            lambda messenger: CaseAgentLoop(
                store, messenger, company, policy, model, clock=clock, **swap
            ),
            actor_reference=ACTOR,
            clock=clock,
        )
        built.append(coordinator)
        return coordinator

    return factory


def play(tmp_path, story, people, **swap):
    built = []
    summary = asyncio.run(
        runner.play_story(
            story_named(story),
            tmp_path / "try",
            factory=factory_for(built, **swap),
            people_for=lambda folder: people,
            base_settings=SIMULATOR,
        )
    )
    return summary, built


def test_baseline_a_reports_at_once_and_relays_the_managers_words(tmp_path):
    words = "Send the parcel to Salameh Building, 2nd floor, today."

    class Deciding(People):
        """The played manager gives the story's complete decision (`used:decision`); the
        driver, told it, goes to the new address (`used:new_address`, 2026-12-01)."""

        async def answer(self, role, *args, **kwargs):
            used = {"Branch Manager": "decision", "Parcel holder": "new_address"}.get(role)
            self.last_used = ({"id": used},) if used else ()
            return await super().answer(role, *args, **kwargs)

    people = Deciding({"Branch Manager": words, "Parcel holder": "Going there now."})
    summary, _ = play(tmp_path, "twin-wrong-entrance-address-change", people, wake=ManagerFirstWake)
    assert summary["reports"] == 1
    assert summary["asked"] == []  # nobody but the manager hears from it
    assert summary["decided"]
    to_others = [m for m in summary["messages"] if m["to"] != "branch_manager"]
    assert len(to_others) == 1 and words in to_others[0]["text"]
    assert summary["closed"] and summary["closed_on_status"] == "Delivered"


def test_a_reply_that_is_not_the_complete_decision_delivers_nothing(tmp_path):
    # 2026-11-30: "send it out once you tell me a time" was recorded as a decision and the story
    # delivered; the delivery now waits for the manager's complete-decision answer.
    people = People({"Branch Manager": "Lift the cancel request. Send it once you have a time."})
    summary, _ = play(tmp_path, "rejected-cancel-wrong-hour", people, wake=ManagerFirstWake)
    assert summary["decided"] and not summary["closed"]


@pytest.mark.parametrize(
    "words", ["Sort it out.", "I need the customer's new address first.", "I don’t know."]
)
def test_baseline_a_hands_a_reply_that_is_not_a_decision_to_staff(tmp_path, words):
    people = People({"Branch Manager": words})
    summary, _ = play(tmp_path, "d5-delay-number-needs-change", people, wake=ManagerFirstWake)
    assert summary["reports"] == 1 and not summary["decided"]
    assert summary["flag"]


def test_baseline_b_gives_the_model_one_page_instead_of_the_charter(tmp_path):
    seen = []

    class Recording(AskThenWait):
        async def step(self, messages, tools):
            seen.append(messages[0]["content"])
            return await super().step(messages, tools)

    people = People({"Parcel holder": "Nobody answered at 10."})
    play(tmp_path, "rejected-cancel-wrong-hour", people, model=Recording(), charter=SIMPLE)
    assert seen and all(system == SIMPLE for system in seen)
    assert "Respect roles" not in SIMPLE  # none of the case agent's charter
