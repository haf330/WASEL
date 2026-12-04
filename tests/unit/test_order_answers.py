"""Short answers to "which order did you mean?" name an order by its digits (owner, 2026-12-04)."""

import pytest

from wasel_core.domain.order_references import answers_with_order, order_label

SIM = "SIM-" + "a" * 32 + "-000011"


@pytest.mark.parametrize(
    "text", ["#000011", "000011", "11", "order 000011", "Order #11.", "the order 11", "طلب 11"]
)
def test_the_digits_name_the_order(text):
    assert answers_with_order(text, SIM)


@pytest.mark.parametrize("text", ["1", "110", "order 12", "11 and 12", "called 11 times", ""])
def test_other_numbers_and_sentences_do_not(text):
    assert not answers_with_order(text, SIM)


def test_a_number_without_digits_is_never_answered():
    assert not answers_with_order("11", "ABC")


def test_the_label_is_the_simulator_short_form_or_the_number():
    assert order_label(SIM) == "#000011"
    assert order_label("4011") == "4011"
