"""Small line icons (Lucide 0.460.0, ISC licence, `static/icons/LICENSE`), drawn inline so they
take the text colour. Always placed next to a word; the icon itself is hidden from screen
readers (design refresh D7, owner 2026-11-22)."""

import re
from functools import cache
from pathlib import Path

FOLDER = Path(__file__).with_name("static") / "icons"


@cache
def _inner(name: str) -> str:
    text = (FOLDER / f"{name}.svg").read_text(encoding="utf-8")
    return re.search(r"<svg[^>]*>(.*)</svg>", text, re.S).group(1).strip()


def icon(name: str) -> str:
    return (
        "<svg class='icon' viewBox='0 0 24 24' fill='none' stroke='currentColor' "
        "stroke-width='2' stroke-linecap='round' stroke-linejoin='round' aria-hidden='true' "
        f"focusable='false'>{_inner(name)}</svg>"
    )
