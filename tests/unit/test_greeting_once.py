"""R172: the first message already opens with WASEL's greeting, so a written greeting is dropped."""

import pytest

from wasel_core.coordination.tools import CaseTools


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Hi, could you tell me what happened?", "Could you tell me what happened?"),
        ("Hello there! What happened?", "What happened?"),
        ("Good morning, what happened?", "What happened?"),
        ("مرحبًا، هل يمكنك إخباري بما حدث؟", "هل يمكنك إخباري بما حدث؟"),
        ("What happened? Hi again.", "What happened? Hi again."),
        ("Hiring is not a greeting.", "Hiring is not a greeting."),
        ("Hi", "Hi"),
    ],
)
def test_a_written_greeting_is_dropped_after_the_code_greeting(text, expected):
    assert CaseTools._without_greeting(text) == expected
