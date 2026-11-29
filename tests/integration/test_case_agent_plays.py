"""Loop rework (2026-11-29): the case agent plays scorecard stories through today's coordinator.

Wiring only, with a scripted model and fixed-line people: a story opens a case, the agent's
message reaches the played person, their reply wakes the agent, and its own wake time fires.
No reasoning is checked here; that needs real plays.
"""

import asyncio
import json

import pytest
from test_case_agent_wake import calls
from test_evaluation_scorecard import SIMULATOR, People, story_named

from wasel_core.coordination.case_agent.plug import CaseAgentCoordinator, CaseAgentLoop
from wasel_core.coordination.case_agent.wake import ModelTurn, ToolCall
from wasel_runtime.evaluation import runner
from wasel_runtime.evaluation.session import ACTOR


class AskThenWait:
    """Asks the driver once, then waits; after their reply sets its own wake time."""

    def __init__(self):
        self.steps, self.reasons = 0, []

    async def step(self, messages, tools):
        self.steps += 1
        view = json.loads(messages[1]["content"])
        driver = next(p for p in view["people"] if p["role"] == "driver")
        said = [m for m in messages if m["role"] == "tool"]
        if not driver["conversation"] and not said:
            return ModelTurn(
                calls=(
                    ToolCall(
                        id="1",
                        name="send_message",
                        arguments={
                            "to": driver["id"],
                            "text": "What happened when you tried to deliver?",
                            "purpose": "ask",
                            "expects": "fact",
                        },
                    ),
                )
            )
        if said:
            return ModelTurn(
                calls=(ToolCall(id="9", name="wake_me", arguments={"why": "waiting"}),)
            )
        return ModelTurn(
            calls=(
                ToolCall(
                    id="2",
                    name="wake_me",
                    arguments={"at": {"kind": "in", "minutes": 90}, "why": "check later"},
                ),
            )
        )


def factory_for(model, built):
    def factory(store, messaging, company, policy, clock):
        coordinator = CaseAgentCoordinator(
            store,
            messaging,
            company,
            policy,
            lambda messenger: CaseAgentLoop(store, messenger, company, policy, model, clock=clock),
            actor_reference=ACTOR,
            clock=clock,
        )
        built.append(coordinator)
        return coordinator

    return factory


def test_a_story_plays_through_the_coordinator_with_the_case_agent(tmp_path):
    model, built = AskThenWait(), []
    people = People({"Parcel holder": "Nobody answered at 10."})
    summary = asyncio.run(
        runner.play_story(
            story_named("rejected-cancel-wrong-hour"),
            tmp_path / "try",
            factory=factory_for(model, built),
            people_for=lambda folder: people,
            base_settings=SIMULATOR,
        )
    )
    assert summary["messages_to"]["driver"] >= 1
    assert summary["asked"] == ["driver"]
    assert summary["questions_before_report"] == {"driver": 1}
    assert "Parcel holder" in people.roles
    assert model.steps >= 3  # opened, then woken by the reply, then by its own time


@pytest.mark.parametrize(
    ("story", "role", "contact", "outcome"),
    [
        ("self-home-after-five", "driver", "Parcel holder", "Delivered"),
        ("d5-clock-branch-handover", "branch staff", "Branch staff", "Picked Up"),
    ],
)
def test_a_case_agent_promise_triggers_the_watching_script(tmp_path, story, role, contact, outcome):
    promise = "I will try delivery by 18:00 today."

    class AskThenWatch:
        async def step(self, messages, tools):
            view = json.loads(messages[1]["content"])
            latest = view["steps"][-1]
            if latest["status"] == outcome:
                return calls(("close_case", {"step": latest["number"]}))
            person = next(person for person in view["people"] if person["role"] == role)
            reply = next(
                (line for line in person["conversation"] if line["said_by"] == "them"), None
            )
            if any(message["role"] == "tool" for message in messages):
                return calls(("wake_me", {"on_reply_from": person["id"], "why": "waiting"}))
            if reply is None:
                return calls(
                    (
                        "send_message",
                        {
                            "to": person["id"],
                            "text": "What is the next step for the parcel?",
                            "purpose": "ask",
                            "expects": "fact",
                        },
                    )
                )
            return calls(
                (
                    "watch_promise",
                    {
                        "person": person["id"],
                        "step": outcome,
                        "message": reply["number"],
                        "quote": promise,
                        "by": {"kind": "by", "clock": "18:00"},
                        "branch_pickup": outcome == "Picked Up",
                    },
                )
            )

    built = []
    try:
        summary = asyncio.run(
            runner.play_story(
                story_named(story),
                tmp_path / "try",
                factory=factory_for(AskThenWatch(), built),
                people_for=lambda folder: People({contact: promise}),
                base_settings=SIMULATOR,
            )
        )
    finally:
        for coordinator in built:
            coordinator.close()
    assert summary["asked"] == [role.replace(" ", "_")]
    assert summary["questions_before_report"] == {role.replace(" ", "_"): 1}
    assert summary["watched"]
    assert summary["closed_on_status"] == outcome
