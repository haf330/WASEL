"""SV17: the summary's fixed text in the merchant's language; values unchanged."""

from decimal import Decimal

from wasel_core.domain.order_summary import is_order_summary, order_summary_for_order


def test_both_languages_carry_the_same_values_and_are_recognised(sample_order):
    order = sample_order
    english = order_summary_for_order(order, "en")
    arabic = order_summary_for_order(order, "ar")
    assert english.startswith("Full order summary") and arabic.startswith("ملخص الطلب الكامل")
    for value in (order.customer_name, order.customer_phone, order.original_address):
        assert value in english and value in arabic
    assert format(Decimal(order.order_price), "f") in arabic
    assert is_order_summary(english, order) and is_order_summary(arabic, order)
    assert not is_order_summary(arabic.replace(order.customer_name, "Someone else"), order)
    assert order_summary_for_order(order, "fr") == english  # unknown language: English
