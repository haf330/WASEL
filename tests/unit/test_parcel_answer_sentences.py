"""SV29: a full answer that plainly states one parcel type counts as evidence; a yes/no that
answers the bulky-or-heavy question must agree with it; unclear wording stays refused."""

import pytest

from wasel_core.intake.grounding import grounded_value


def ground(text, value, answering):
    return grounded_value(
        "parcel_service", value, [(text, text)], parcel_answer_contexts=(answering,)
    )


@pytest.mark.parametrize(
    ("text", "answering", "value"),
    [
        ("No, it is not bulky or heavy.", True, "normal"),
        ("it is not bulky or heavy", False, "normal"),
        ("it is a normal parcel", False, "normal"),
        ("Yes, it is heavy.", True, "bulky_heavy"),
        ("لا، الطرد عادي", True, "normal"),
        ("نعم، ثقيل", True, "bulky_heavy"),
        ("No.", True, "normal"),
    ],
)
def test_plain_full_answers_are_accepted(text, answering, value):
    assert ground(text, value, answering) == value


@pytest.mark.parametrize(
    ("text", "value"), [("No, it is heavy.", "bulky_heavy"), ("Yes, it is normal", "normal")]
)
def test_a_yes_or_no_that_contradicts_the_type_is_refused(text, value):
    with pytest.raises(ValueError, match="contradicts"):
        ground(text, value, True)


def test_unclear_wording_is_still_refused():
    with pytest.raises(ValueError, match="explicit parcel service evidence"):
        ground("maybe heavy", "bulky_heavy", False)
