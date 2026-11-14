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
from itertools import groupby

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
EXONYMS = {"sidon": "saida", "tyre": "sour", "byblos": "jbeil"}
TRANSLITERATION = str.maketrans(
    {
        "ا": "a",
        "ب": "b",
        "ت": "t",
        "ث": "t",
        "ج": "j",
        "ح": "h",
        "خ": "kh",
        "د": "d",
        "ذ": "z",
        "ر": "r",
        "ز": "z",
        "س": "s",
        "ش": "ch",
        "ص": "s",
        "ض": "d",
        "ط": "t",
        "ظ": "z",
        "ع": "",
        "غ": "gh",
        "ف": "f",
        "ق": "k",
        "ك": "k",
        "ل": "l",
        "م": "m",
        "ن": "n",
        "ه": "h",
        "و": "u",
        "ي": "i",
        "ء": "",
    }
)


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
    """Fold Latin and Arabic spelling variants while preserving Latin vowel runs."""
    if not word.isascii():
        return re.sub(r"يا$", "ي", word)
    word = EXONYMS.get(word, word)
    word = word.replace("7", "h").replace("5", "kh").replace("3", "").replace("2", "")
    word = word.replace("sh", "ch").replace("ou", "u").replace("oo", "u")
    word = word.replace("w", "u").replace("y", "i").replace("q", "k")
    word = re.sub(r"h$", "", word)
    word = re.sub(r"(.)\1+", r"\1", word)
    if not word:
        return word
    word = re.sub(r"e$", "", word)
    return re.sub(r"[aeiou]+", "a", word)


def _cross_script_word(a: str, b: str) -> bool:
    arabic, latin = (b, a) if a.isascii() else (a, b)
    arabic_key = skeleton(arabic.translate(TRANSLITERATION))
    if len(arabic_key.replace("a", "")) < 2:
        return False
    # Arabic may omit short vowels, but its written vowels must stay in place.
    # This finds بدارو/Badaro without equating بيروت with Barti.
    pattern = "a?" + "a?".join(re.escape(char) for char in arabic_key) + "a?"
    return re.fullmatch(pattern, skeleton(latin)) is not None


def _cross_script_match(query, name) -> bool:
    if len(query) != len(name) or not any(
        a.isascii() != b.isascii() for a, b in zip(query, name, strict=True)
    ):
        return False
    return all(
        skeleton(a) == skeleton(b) if a.isascii() == b.isascii() else _cross_script_word(a, b)
        for a, b in zip(query, name, strict=True)
    )


def _embedded_match(query, name, *, cross_script=True):
    """Match a complete name inside a query that also supplies locating context."""
    if len(query) < len(name):
        return None
    name_spelling = " ".join(skeleton(word) for word in name)
    embedded = len(query) > len(name)
    latin_ok = (
        not embedded
        or not any(word.isascii() for word in name)
        or len(re.sub(r"[a ]", "", name_spelling)) >= 3
    )
    best = None
    for start in range(len(query) - len(name) + 1):
        window = query[start : start + len(name)]
        if tuple(window) == tuple(name):
            candidate = ("exact_in_context", 4.0)
        elif (
            len(name_spelling) >= 3
            and latin_ok
            and name_spelling == " ".join(map(skeleton, window))
        ):
            candidate = ("spelling_in_query", 2.75)
        elif (
            cross_script
            and _cross_script_match(window, name)
            and (
                not embedded
                or sum(
                    len(skeleton(a if a.isascii() else b).replace("a", ""))
                    for a, b in zip(window, name, strict=True)
                )
                >= 3
            )
        ):
            candidate = ("transliteration_in_query", 2.625)
        else:
            candidate = None
        if candidate and (best is None or candidate[1] > best[1]):
            best = candidate
    return best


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
    address_specific: bool = False
    matched_name: str = ""


class CompanySearch:
    def __init__(self, areas: list[Area]):
        if len({area.label for area in areas}) != len(areas):
            raise ValueError("company area labels must be unique for search")
        self.areas = areas
        self.group_names = {area.group: tokens(area.group) for area in areas}
        self.indexed = []
        for area in areas:
            parts = [area.label, *re.split(r"\s+-\s+", area.label)]
            names = {tuple(tokens(part)) for part in parts} - {()}
            # Some bilingual labels have no dash. Keep their script runs as aliases,
            # excluding standalone numbers such as zone numbers.
            for _, words in groupby(tokens(area.label), str.isascii):
                alias = tuple(words)
                if any(not word.isdigit() for word in alias):
                    names.add(alias)
            # Prefer the company's written alias when it already supplies both
            # scripts. Transliteration is a fallback for a missing script, not
            # permission to contradict an explicit Arabic/Latin name.
            cross_script = not (
                any(all(word.isascii() for word in name) for name in names)
                and any(all(not word.isascii() for word in name) for name in names)
            )
            is_group_area = any(
                _embedded_match(self.group_names[area.group], name, cross_script=cross_script)
                for name in names
            )
            self.indexed.append((area, names, is_group_area, cross_script))
        # A company's bilingual town label supplies known group aliases, including
        # translations that transliteration cannot infer. Only whole-name identity
        # with the group qualifies; a neighborhood must not stand for its whole city.
        self.group_aliases = {group: {tuple(words)} for group, words in self.group_names.items()}
        for group, words in self.group_names.items():
            group_spelling = tuple(map(skeleton, words))
            for _, names, _, _ in self.indexed:
                if any(tuple(map(skeleton, name)) == group_spelling for name in names):
                    self.group_aliases[group].update(names)

    def represents_group(self, area: Area, group: str) -> bool:
        """A town label may sit outside the legacy group named after that town."""
        return any(
            _embedded_match(self.group_names[group], name, cross_script=cross_script)
            for candidate, names, _, cross_script in self.indexed
            if candidate == area
            for name in names
        )

    def search(self, query: str, limit: int = 25, *, context: str = "") -> list[Hit]:
        query_words = tokens(query)
        if not query_words:
            return []
        query_text = " " + " ".join(query_words) + " "
        query_skeleton = " ".join(skeleton(word) for word in query_words)
        context_words = tokens(context)
        context_groups = {
            group
            for group, aliases in self.group_aliases.items()
            if context_words
            and any(
                query_skeleton == " ".join(map(skeleton, words))
                or _cross_script_match(query_words, words)
                or _embedded_match(words, query_words)
                or _embedded_match(query_words, words)
                for words in aliases
            )
        }
        hits = []
        for area, names, is_group_area, cross_script in self.indexed:
            best = None
            named_in_group = False
            matched_name = ""
            context_name = ""
            for name in sorted(names):
                if (
                    not is_group_area
                    and area.group in context_groups
                    and _embedded_match(context_words, name, cross_script=cross_script)
                ):
                    named_in_group = True
                    context_name = " ".join(name)
                name_text = " ".join(name)
                name_skeleton = " ".join(skeleton(word) for word in name)
                # A whole-name match in any spelling outranks a longer label
                # that merely contains the queried word.
                if query_words == list(name):
                    candidate = ("exact", 4.0)
                elif len(query_skeleton) >= 3 and query_skeleton == name_skeleton:
                    candidate = ("spelling", 3.5)
                elif cross_script and _cross_script_match(query_words, name):
                    candidate = ("transliteration", 3.25)
                elif " " + name_text + " " in query_text:
                    # Exact aliases may be mentioned in typed/qualified queries.
                    # Expose that mention explicitly, without fuzzy sub-windows
                    # or treating a street's namesake as its destination.
                    candidate = ("name_mention", 3.0)
                elif " " + " ".join(query_words) + " " in " " + name_text + " ":
                    candidate = ("query_in_name", 2.5)
                elif len(query_skeleton) >= 3 and (
                    " " + query_skeleton + " " in " " + name_skeleton + " "
                ):
                    # Prefer a qualified name beginning with the requested name,
                    # then its closest written spelling. Alphabetical order alone
                    # buries these behind compounds merely ending with that word.
                    windows = [
                        (i, name[i : i + len(query_words)])
                        for i in range(len(name) - len(query_words) + 1)
                        if " ".join(map(skeleton, name[i : i + len(query_words)])) == query_skeleton
                    ]
                    relevance = max(
                        (0.2 if i == 0 else 0)
                        + 0.1 * SequenceMatcher(None, " ".join(query_words), " ".join(w)).ratio()
                        for i, w in windows
                    )
                    candidate = ("spelling_part", 2.0 + relevance)
                elif cross_script and any(
                    _cross_script_match(query_words, name[i : i + len(query_words)])
                    for i in range(len(name) - len(query_words) + 1)
                ):
                    candidate = ("transliteration_part", 1.75)
                else:
                    ratio = SequenceMatcher(None, " ".join(query_words), name_text).ratio()
                    words_close = len(query_words) != len(name) or all(
                        SequenceMatcher(None, a, b).ratio() >= 0.6
                        for a, b in zip(query_words, name, strict=True)
                    )
                    candidate = ("similar", ratio) if ratio >= 0.8 and words_close else None
                if candidate and (best is None or candidate[1] > best[1]):
                    best = candidate
                    matched_name = name_text
            if named_in_group and (best is None or best[1] < 1.5):
                # Group membership alone never introduces an area: its name must
                # also match an original/clarified address clue.
                best = ("address_in_group", 1.5)
                matched_name = context_name
            if best:
                hits.append(Hit(area, best[0], best[1], named_in_group, matched_name))
        hits.sort(key=lambda hit: (not hit.address_specific, -hit.score, hit.area.label))
        return hits[:limit]
