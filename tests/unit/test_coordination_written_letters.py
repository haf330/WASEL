"""R184: a written message with stray letters from another script is sent back to be rewritten."""

import pytest
from pydantic import ValidationError

from wasel_core.coordination.investigation.base import Written, odd_letters


def test_english_and_arabic_messages_pass():
    Written(
        text="Please bring the parcel to Invented Branch by 9 a.m. — thanks!",
        arabic_text="يرجى إحضار الطرد إلى الفرع قبل الساعة 9 صباحاً.",
    )


def test_stray_letters_from_another_script_are_refused():
    with pytest.raises(ValidationError, match="stray letters"):
        Written(text="The order will stay unchanged.ір", arabic_text=None)
    with pytest.raises(ValidationError, match="stray letters"):
        Written(text="Fine.", arabic_text="الطلب كما هو 好")


def test_digits_symbols_and_accents_are_not_stray():
    assert odd_letters("Café, 03 000111, $30, 10:00 ✓") == ""
