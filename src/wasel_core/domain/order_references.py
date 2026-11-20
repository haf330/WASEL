"""How a message names an order: a whole order number, or a written order reference."""

import re


def _whole(number: str) -> str:
    # Whole number only: one order's number can be the start of another's.
    return rf"(?<![\w-]){re.escape(number)}(?![\w-])"


def names_order(text: str, number: str) -> bool:
    return re.search(_whole(number), text) is not None


def hide_order(text: str, number: str, replacement: str) -> str:
    return re.sub(_whole(number), replacement, text)


def names_order_outside(text: str, numbers: set[str]) -> bool:
    """The text refers to an order that is not one of `numbers`: a simulator reference such
    as `SIM-...`, or "order"/"طلب" followed by a reference with a digit or in capitals."""
    references = re.findall(r"(?<![\w-])SIM-[\w-]+(?![\w-])", text, re.IGNORECASE)
    references += re.findall(
        r"(?:\border\b|\borders\b|\bطلب\b|\bالطلب\b)\s*[:#-]?\s*([\w-]+)",
        text,
        re.IGNORECASE,
    )
    return any(
        reference not in numbers
        and (any(char.isdigit() for char in reference) or reference.isupper())
        for reference in references
    )
