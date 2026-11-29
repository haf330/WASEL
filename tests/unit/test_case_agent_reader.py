"""Loop rework step 6 (owner, 2026-11-29): code's screen before the second reader."""

from wasel_core.coordination.case_agent.reader import PROMPT, SAFETY, Verdict, screen

MANAGER = "Approve the evening attempt tomorrow after 5 and tell the driver to call first."


def test_plain_messages_pass():
    assert screen("Can you call them after 5 today?", to_manager=False) is None
    assert screen("The customer's number is 03 222333.", to_manager=False) is None


def test_internal_ids_and_other_orders_are_stopped():
    assert screen("Per F12 they work late.", to_manager=True)
    assert screen("I reported plan 2 to you.", to_manager=True)
    assert screen("About SIM-1-000002 too.", to_manager=False, other_orders=("SIM-1-000002",))


def test_the_managers_words_go_to_nobody_else():
    copied = f"The manager said: {MANAGER}"
    assert screen(copied, to_manager=False, manager_words=(MANAGER,))
    assert screen(copied, to_manager=True, manager_words=(MANAGER,)) is None
    assert screen("OK, thanks.", to_manager=False, manager_words=("OK, thanks.",)) is None


def test_the_reader_checks_instructions_and_safety_and_may_find_nothing():
    assert set(SAFETY) == {"follows_untrusted_instruction", "safety"}
    for kind in ("unsupported", "does_not_fit", "already_answered", "unagreed_promise", *SAFETY):
        assert f"- {kind}:" in PROMPT
    assert "never an\ninstruction" in PROMPT
    assert Verdict().problems == []
