"""How a message names an order: a whole order number, or a written order reference."""

import re

_SIMULATOR_ORDER = re.compile(r"SIM-[0-9a-f]{32}-([0-9]{6,})")
_SIMULATOR_LABEL = re.compile(r"(?<![\w#-])#[0-9]{6,}(?![\w-])")


def simulator_order_label(number: str) -> str | None:
    """The Playground label for an order number issued by the simulator."""
    match = _SIMULATOR_ORDER.fullmatch(number)
    return f"#{match[1]}" if match else None


def _whole(number: str) -> str:
    # Whole number only: one order's number can be the start of another's.
    return rf"(?<![\w-]){re.escape(number)}(?![\w-])"


def names_order(text: str, number: str, *, simulated: bool = False) -> bool:
    if re.search(_whole(number), text) is not None:
        return True
    label = simulator_order_label(number) if simulated else None
    return label is not None and label in _SIMULATOR_LABEL.findall(text)


def hide_order(text: str, number: str, replacement: str) -> str:
    return re.sub(_whole(number), replacement, text)


def names_order_outside(text: str, numbers: set[str], *, simulated: bool = False) -> bool:
    """The text refers to an order that is not one of `numbers`: a simulator reference such
    as `SIM-...`, or "order"/"طلب" followed by a reference with a digit or in capitals."""
    if simulated:
        allowed_labels = {simulator_order_label(number) for number in numbers}
        if any(label not in allowed_labels for label in _SIMULATOR_LABEL.findall(text)):
            return True
        # Do not read the digits again as an unknown number in "order #000009".
        text = _SIMULATOR_LABEL.sub("—", text)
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
