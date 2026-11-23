"""AM13 (owner, 2026-11-23): a single address is labelled "Address"; "Original address" is kept
only beside a clarified delivery address. Summaries saved in the older wording stay valid."""

from wasel_core.domain.order_summary import is_order_summary, order_summary_for_order


def test_a_single_address_is_labelled_address(sample_order):
    english = order_summary_for_order(sample_order, "en")
    arabic = order_summary_for_order(sample_order, "ar")
    assert "\nAddress: Fixture Area Alpha\n" in english and "Original address" not in english
    assert "\nالعنوان: Fixture Area Alpha\n" in arabic and "كما أُرسل" not in arabic


def test_a_clarified_address_keeps_both_labels(sample_order):
    order = sample_order.model_copy(update={"clarified_address": "Fixture Area Alpha, block B"})
    text = order_summary_for_order(order, "en")
    assert "\nOriginal address: Fixture Area Alpha\n" in text
    assert "\nClarified delivery address: Fixture Area Alpha, block B\n" in text


def test_summaries_in_the_older_wording_still_match(sample_order):
    old = order_summary_for_order(sample_order, "en", before_am13=True)
    assert "Original address: Fixture Area Alpha" in old
    assert is_order_summary(old, sample_order)
    assert is_order_summary(order_summary_for_order(sample_order, "ar"), sample_order)
    assert not is_order_summary(old.replace("Alpha", "Beta"), sample_order)
