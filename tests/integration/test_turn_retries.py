"""K3 (owner, 2026-11-17): a failed turn is tried again by itself; the person is never asked
to resend, gets a "slow" note after the second failure and a "team will follow up" note after
the last; every failure is recorded; operations can retry now. Scripted model answers, the
simulator and real SQLite; no model or provider calls."""

from datetime import timedelta

import pytest
from test_service import DETAILS, MERCHANT, world  # noqa: F401  (fixture)

from wasel_core.conversation.front_door import SLOW, TEAM
from wasel_core.conversation.topics import TopicKind
from wasel_runtime.operations import Operations


@pytest.fixture
def broken(world):  # noqa: F811
    """The model returns no proposal until `fixed()` is called."""
    original = world.model.generate

    def failing(messages, *, proposal, **kwargs):
        if proposal:
            return {"content": "not a tool call"}, {}
        return original(messages, proposal=proposal, **kwargs)

    world.model.generate = failing
    world.fixed = lambda: setattr(world.model, "generate", original)
    world.send(menu=TopicKind.ORDER)
    return world


def tick(world, seconds):  # noqa: F811
    world.now += timedelta(seconds=seconds)
    world.service.runtime.run_bursts()


def test_a_failed_turn_is_tried_again_without_asking_the_person(broken):
    before = len(broken.sent())
    broken.say(*(text for _, _, text, _ in DETAILS))
    assert len(broken.sent()) == before  # nothing technical, no "send it again"
    [failure] = broken.service.memory.turn_failures()
    assert "Expected one tool action" in failure["reason"] and failure["attempt"] == 1
    assert failure["messages"] == [text for _, _, text, _ in DETAILS]
    broken.fixed()
    tick(broken, 5)
    assert len(broken.sent()) == before  # not yet due
    tick(broken, 6)
    assert broken.sent()[-1] == "New order\nNoted. Anything else?"
    assert broken.service.memory.pending(MERCHANT) == ()


def test_slow_note_after_the_second_failure_then_the_team_after_the_last(broken):
    broken.say("New order for Rana Khoury")
    tick(broken, 11)
    assert SLOW[0] in broken.sent()[-1]
    tick(broken, 31)
    tick(broken, 121)
    assert TEAM[0] in broken.sent()[-1]
    assert [f["attempt"] for f in broken.service.memory.turn_failures()] == [4, 3, 2, 1]
    sent = len(broken.sent())
    tick(broken, 600)
    assert len(broken.sent()) == sent  # retries used up: no loop, no more paid calls
    ops = Operations(broken.service)
    [waiting] = ops.view()["waiting_for_team"]
    assert waiting["person"] == f"whatsapp:{MERCHANT.recipient_reference}"
    assert waiting["messages"] == 1 and "tool action" in waiting["last_reason"]
    broken.fixed()
    result = ops.act(
        action_id="r-1",
        actor="Fixture Staff",
        action="retry_now",
        target=MERCHANT.recipient_reference,
    )
    assert result["result"] == "done"
    tick(broken, 1)
    assert broken.sent()[-1] == "New order\nNoted. Anything else?"
    assert ops.view()["waiting_for_team"] == []


def test_a_new_message_from_the_person_is_handled_with_the_failed_ones(broken):
    broken.say("New order for Rana Khoury")
    broken.fixed()
    broken.say(*(text for _, _, text, _ in DETAILS[1:]))
    assert broken.sent()[-1] == "New order\nNoted. Anything else?"
    assert broken.service.memory.pending(MERCHANT) == ()
