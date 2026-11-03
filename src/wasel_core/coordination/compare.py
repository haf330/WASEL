"""Exact comparison of values the agent has gathered. Code compares; a model never does by eye.

A result says how two values relate and nothing about which one is right.
"""

from enum import StrEnum

import phonenumbers

from wasel_core.domain.records import Record, Text


class PhoneRelation(StrEnum):
    SAME = "same"
    # Same length, with one or two digits changed or two neighbours swapped: a likely typo.
    NEAR = "near"
    DIFFERENT = "different"
    UNREADABLE = "unreadable"


class PhoneComparison(Record):
    first: str
    second: str
    relation: PhoneRelation
    # Each value in international form when it could be read.
    first_normalized: Text | None = None
    second_normalized: Text | None = None


def _normalized(value: str, region: str) -> str | None:
    try:
        number = phonenumbers.parse(value, region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def _is_near(first: str, second: str) -> bool:
    if len(first) != len(second):
        return False
    changed = [index for index, (a, b) in enumerate(zip(first, second, strict=True)) if a != b]
    return len(changed) <= 2


def compare_phones(first: str, second: str, *, region: str = "LB") -> PhoneComparison:
    """Compare two phone numbers as written by people, in any common format or digits."""
    one, two = _normalized(first, region), _normalized(second, region)
    if one is None or two is None:
        relation = PhoneRelation.UNREADABLE
    elif one == two:
        relation = PhoneRelation.SAME
    elif _is_near(one, two):
        relation = PhoneRelation.NEAR
    else:
        relation = PhoneRelation.DIFFERENT
    return PhoneComparison(
        first=first,
        second=second,
        relation=relation,
        first_normalized=one,
        second_normalized=two,
    )
