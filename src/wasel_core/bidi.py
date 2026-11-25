"""Keep numbers readable inside Arabic text.

An Arabic line is shown right to left. A number group with a space in it, such as the phone
"03 000111" or the amount "30 USD", is then shown in the wrong order ("000111 03", "USD 30").
Owner, 2026-11-25: "we need to get around this". A left-to-right mark (U+200E, invisible) on
each side of such a group keeps it in reading order. It is the oldest and most widely supported
mark, so it also works on older phones. Lines without Arabic letters are left alone.

Only the outbound connections apply this; stored message text stays as written.
"""

import re

LRM = "\u200e"
_ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")
# A group that starts and ends with a Latin letter, a European digit or "+", holds at least
# one digit, and has a space inside: phones ("03 000111", "+961 3 112 222") and amounts with
# a currency ("30 USD", "USD 30"). Hyphens, dots, slashes and colons may join its parts.
_GROUP = re.compile(r"\+?[0-9A-Za-z](?:[0-9A-Za-z+\-./: ]*[0-9A-Za-z])?")


def _mark(match: re.Match) -> str:
    group = match.group(0)
    if " " not in group or not any(c.isdigit() for c in group):
        return group
    return f"{LRM}{group}{LRM}"


def _line(line: str) -> str:
    if LRM in line or not _ARABIC.search(line):
        return line
    return _GROUP.sub(_mark, line)


def numbers_in_order(text: str) -> str:
    """The text with each spaced number group on an Arabic line kept left to right."""
    return "\n".join(_line(line) for line in text.split("\n"))
