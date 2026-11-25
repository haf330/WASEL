"""Owner, 2026-11-25: on an Arabic line "03 000111" showed as "000111 03" and "30 USD" as
"USD 30". A left-to-right mark on each side keeps a spaced number group in reading order
(checked in a browser: both wrong before, both right after, also mid-sentence and "+961")."""

import pytest

from wasel_core.bidi import LRM, numbers_in_order


@pytest.mark.parametrize(
    ("line", "group"),
    [
        ("• الهاتف: 03 000111", "03 000111"),
        ("• المبلغ المطلوب: 30 USD", "30 USD"),
        ("هل ستتصل بالزبون على الرقم المصحح 03 112222 في هذه الجولة؟", "03 112222"),
        ("يُرجى الاتصال بـ +961 3 112 222 الساعة 17:30", "+961 3 112 222"),
    ],
)
def test_a_spaced_number_on_an_arabic_line_is_kept_in_reading_order(line, group):
    assert numbers_in_order(line) == line.replace(group, f"{LRM}{group}{LRM}")


@pytest.mark.parametrize(
    "line",
    [
        "• Phone: 03 000111",  # no Arabic: shown left to right already
        "• العنوان: شارع الحمرا، بناية ٥",  # no spaced group
        "المبلغ المطلوب: 30 (العملة غير محددة)",  # a single number cannot be reversed
        "الساعة 17:30",
    ],
)
def test_other_lines_are_left_alone(line):
    assert numbers_in_order(line) == line


def test_only_arabic_lines_of_a_two_language_message_change_and_twice_is_once():
    text = "• Phone: 03 000111\n\n— — —\n\n• الهاتف: 03 000111"
    once = numbers_in_order(text)
    assert once.split("\n")[0] == "• Phone: 03 000111"
    assert once.split("\n")[-1] == f"• الهاتف: {LRM}03 000111{LRM}"
    assert numbers_in_order(once) == once
