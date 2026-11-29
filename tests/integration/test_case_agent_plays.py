"""Loop rework (2026-11-29): the case agent plays scorecard stories through today's coordinator.

Wiring only, with a scripted model and fixed-line people: a story opens a case, the agent's
message reaches the played person, their reply wakes the agent, and its own wake time fires.
No reasoning is checked here; that needs real plays.
"""

import asyncio
import json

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
    assert "Parcel holder" in people.roles
    assert model.steps >= 3  # opened, then woken by the reply, then by its own time
