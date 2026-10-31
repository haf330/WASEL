"""Search company area labels the way a person would; offline and deterministic.

Matching ignores Arabic/Latin articles and common Lebanese spelling differences
(ie/iye/ieh, ou/u, sh/ch, 7/3/2 in Latin-letter Arabic). A match is a candidate
for the model to judge, never proof that an address is in that area.
"""

import re
import unicodedata
from collections.abc import Hashable
from dataclasses import dataclass
from difflib import SequenceMatcher

ARABIC = str.maketrans(
    {"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي", "ـ": ""}
)
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
LATIN_ARTICLES = {
    "el",
    "al",
    "ech",
    "ed",
    "es",
    "er",
    "ez",
    "en",
    "et",
    "ej",
    "ash",
    "as",
}
VOWELS = set("aeiou")


def tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.translate(ARABIC).translate(DIGITS)
    words = []
    for word in re.findall(r"[^\W_]+", text, flags=re.UNICODE):
        if word in LATIN_ARTICLES:
            continue
        if word.startswith("ال") and len(word) > 3:
            word = word[2:]
        words.append(word)
    return words


def skeleton(word: str) -> str:
    """Collapse a Latin-script word to its spelling-insensitive consonant form."""
    if not word.isascii():
        return word
    word = word.replace("7", "h").replace("5", "kh").replace("3", "").replace("2", "")
    word = word.replace("sh", "ch").replace("ou", "u").replace("oo", "u")
    word = word.replace("w", "u").replace("y", "i").replace("q", "k")
    word = re.sub(r"h$", "", word)
    word = re.sub(r"(.)\1+", r"\1", word)
    if not word:
        return word
    return word[0] + "".join(char for char in word[1:] if char not in VOWELS)


@dataclass(frozen=True)
class Area:
    """One searchable company area; key is the integration's own area identity."""

    label: str
    group: str
    route_id: str
    route_name: str
    key: Hashable


@dataclass(frozen=True)
class Hit:
    area: Area
    match: str
    score: float


class CompanySearch:
    def __init__(self, areas: list[Area]):
        if len({area.label for area in areas}) != len(areas):
            raise ValueError("company area labels must be unique for search")
        self.areas = areas
        self.indexed = []
        for area in areas:
            parts = [area.label, *re.split(r"\s+-\s+", area.label)]
            names = {tuple(tokens(part)) for part in parts} - {()}
            self.indexed.append((area, names))

    def search(self, query: str, limit: int = 10) -> list[Hit]:
        query_words = tokens(query)
        if not query_words:
            return []
        query_text = " " + " ".join(query_words) + " "
        query_skeleton = " ".join(skeleton(word) for word in query_words)
        hits = []
        for area, names in self.indexed:
            best = None
            for name in names:
                name_text = " ".join(name)
                name_skeleton = " ".join(skeleton(word) for word in name)
                # A whole-name match in any spelling outranks a longer label
                # that merely contains the queried word.
                if query_words == list(name):
                    candidate = ("exact", 4.0)
                elif len(query_skeleton) >= 3 and query_skeleton == name_skeleton:
                    candidate = ("spelling", 3.5)
                elif " " + name_text + " " in query_text:
                    candidate = ("name_in_query", 3.0)
                elif " " + " ".join(query_words) + " " in " " + name_text + " ":
                    candidate = ("query_in_name", 2.5)
                elif len(query_skeleton) >= 3 and (
                    " " + query_skeleton + " " in " " + name_skeleton + " "
                ):
                    candidate = ("spelling_part", 2.0)
                else:
                    ratio = SequenceMatcher(None, " ".join(query_words), name_text).ratio()
                    candidate = ("similar", ratio) if ratio >= 0.8 else None
                if candidate and (best is None or candidate[1] > best[1]):
                    best = candidate
            if best:
                hits.append(Hit(area, best[0], best[1]))
        hits.sort(key=lambda hit: (-hit.score, len(hit.area.label), hit.area.label))
        return hits[:limit]
