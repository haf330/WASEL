"""Bounded attribution checks, not general Arabic/Arabizi interpretation.

Interpret copies of exact quotes. Never normalize stored evidence or source text.
Delivery instructions use the existing original/clarified address fields.
"""

import json
import re
from decimal import Decimal

NEGATION_PATTERN = (
    r"(?<!\w)(?:ما\s*|مش\s+|(?:ممنوع|عدم)(?!\w)\s+|"
    r"mish\s+|mesh\s+|bale\s+ma\s+|don't\s+|do\s+not\s+)$"
)
_NEGATION = re.compile(NEGATION_PATTERN, re.IGNORECASE)
_INSTRUCTION_FIELDS = {"original_address", "clarified_address"}
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫أإآ", "01234567890123456789.ااا")
_WORDS = {
    "صفر": "0",
    "عشرين": "20",
    "ثلاثين": "30",
    "تلاتين": "30",
    "اربعين": "40",
    "خمسين": "50",
    "خمسة وعشرين الف": "25000",
    "tletin": "30",
    "tleteen": "30",
    "khamsa w 3eshreen alf": "25000",
}
_FRAGILE = {
    "الطرد قابل للكسر": True,
    "قابل للكسر": True,
    "مش قابل للكسر": False,
    "fragile": True,
    "mish fragile": False,
    "mesh fragile": False,
    "not fragile": False,
}
PARCEL_QUESTIONS = ("Is the parcel bulky or heavy?", "هل الطرد كبير الحجم أو ثقيل؟")
# SV29: a full answer may wrap a known phrase in a yes/no and filler words.
_PARCEL_ANSWER = {
    "yes": "bulky_heavy",
    "نعم": "bulky_heavy",
    "اي": "bulky_heavy",
    "no": "normal",
    "لا": "normal",
}
_PARCEL_FILLER = re.compile(
    r"^(?:(?:it\s+is|it's|its|the\s+parcel\s+is|this\s+is|it\s+is\s+a|it's\s+a|a|الطرد|هو|هيدا)\s+)+",
    re.I,
)
_PARCEL_SERVICE = {
    "normal": "normal",
    "normal parcel": "normal",
    "the parcel is normal": "normal",
    "not bulky or heavy": "normal",
    "the parcel is not bulky or heavy": "normal",
    "طرد عادي": "normal",
    "عادي": "normal",
    "مش كبير ولا تقيل": "normal",
    "bulky_heavy": "bulky_heavy",
    "bulky": "bulky_heavy",
    "heavy": "bulky_heavy",
    "bulky or heavy": "bulky_heavy",
    "the parcel is bulky or heavy": "bulky_heavy",
    "كبير الحجم": "bulky_heavy",
    "ثقيل": "bulky_heavy",
    "تقيل": "bulky_heavy",
    "unknown": "unknown",
    "i don't know": "unknown",
    "not sure": "unknown",
    "مش عارف": "unknown",
    "ما بعرف": "unknown",
    "غير معروف": "unknown",
}
# OC9 (owner, 2026-11-23): Arabizi writes the Lebanese pound in Latin letters ("lira").
_CURRENCY = re.compile(
    r"(?<!\w)(?:usd|dollars?|دولار|lbp|ليرة|ل\.ل|liras?|leira|lera)(?!\w)|\$", re.I
)
_LABEL = re.compile(
    r"^(?:order price|price|السعر النهائي(?!\w)|السعر|سعر الطلب|تصحيح السعر)\s*:?\s*", re.I
)
# OC10 (owner, 2026-11-23, fresh chats en-f3, ar-f3, az-f3): a cited quote may also start with
# a collection-amount label ("collect 40", "الحساب 30", "el 7sab 35"). Only a quote is read this
# way; finding price statements in other messages keeps the strict labels above, because
# "collect" also starts pickup wording ("collect 2 parcels at 5").
# PE2 (owner, 2026-11-24): several amounts inside one price clause ("السعر صار 35 دولار مش 20")
# no longer make the price unclear; the model decides what she meant. A cited quote with
# several amounts is still refused, so the quoted number stays her own.
MULTIPLE_AMOUNTS = "Ambiguity: multiple candidate amounts need clarification."
_QUOTE_LABEL = re.compile(
    r"^(?:(?:order price|price|السعر النهائي|السعر|سعر الطلب|تصحيح السعر|(?:cash\s+)?to collect"
    r"|collection|collect|cod|amount|الحساب|المبلغ|(?:el|al|l)?\s*-?\s*(?:7s[ae]b|se3r|si3r))"
    r"(?!\w))\s*:?\s*",
    re.I,
)


def price_correction(evidence, transcript):
    """PE1 (owner, 2026-11-16): where a cited price correction starts. Prices the merchant
    stated in earlier messages are superseded from the latest cited message on; an earlier
    currency is superseded only when the correction states one."""
    order = {message["id"]: index for index, message in enumerate(transcript)}
    cited = [e for e in evidence if e["message_id"] in order]
    if not cited:
        return None
    latest = max(cited, key=lambda e: order[e["message_id"]])["message_id"]
    try:
        if _structured(transcript[order[latest]]["text"]) is not None:
            return None  # structured records stay governed by their cited fields only
    except ValueError:
        return None
    stated = any(_CURRENCY.search(e["excerpt"]) for e in cited if e["message_id"] == latest)
    return {"message_id": latest, "currency": bool(stated)}


def _structured(excerpt):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Ambiguity: duplicate structured evidence keys.")
            result[key] = value
        return result

    if not excerpt.lstrip().startswith("{"):
        return None
    try:
        result = json.loads(excerpt, parse_float=Decimal, object_pairs_hook=unique)
    except json.JSONDecodeError as error:
        raise ValueError("Invalid evidence: unsupported structured quote.") from error
    return result if isinstance(result, dict) else None


def check_occurrences(text, excerpt, field):
    """Examine every raw occurrence; evidence has no offsets to select one."""
    starts, offset = [], 0
    while (start := text.find(excerpt, offset)) >= 0:
        starts.append(start)
        offset = start + 1
    if not starts:
        raise ValueError("Invalid evidence: quote is not verbatim in its source.")
    if field == "parcel_service" and any(
        re.search(
            r"(?:maybe|perhaps|possibly|not sure if|not sure whether|is it|هل|يمكن)\s+$",
            text[:start],
            re.I,
        )
        or text[start + len(excerpt) :].lstrip().startswith(("?", "؟"))
        for start in starts
    ):
        raise ValueError("Invalid evidence: category quote clips uncertainty or a question.")
    if field == "weight_kg" and any(
        re.search(
            r"(?:over|above|under|below|through|up to|at least|more than|about|"
            r"فوق|تحت|اكثر من|حوالي|[<>≥≤])\s*$",
            text[:start],
            re.I,
        )
        for start in starts
    ):
        raise ValueError("Invalid evidence: exact weight cannot clip a bound or approximation.")
    if field in ("fragile", "parcel_service") or field in _INSTRUCTION_FIELDS:
        negated = [
            bool(_NEGATION.search(text[:start]))
            or field in ("fragile", "parcel_service")
            and bool(re.search(r"(?<!\w)not\s+$", text[:start], re.I))
            for start in starts
        ]
        if any(negated):
            if not all(negated):
                raise ValueError(
                    "Ambiguity: identical excerpts have conflicting negation contexts."
                )
            raise ValueError("Invalid evidence: excerpt clips preceding negation.")
    if field in ("fragile", "order_price", "parcel_service", "weight_kg"):
        for start in starts:
            end = start + len(excerpt)
            if (
                start
                and re.match(r"\w", excerpt[0])
                and re.match(r"\w", text[start - 1])
                or end < len(text)
                and re.match(r"\w", excerpt[-1])
                and re.match(r"\w", text[end])
                or field == "order_price"
                and (
                    start > 1
                    and text[start - 1] in ".,٫٬"
                    and text[start - 2].isdigit()
                    or end + 1 < len(text)
                    and text[end] in ".,٫٬"
                    and text[end + 1].isdigit()
                )
            ):
                raise ValueError("Invalid evidence: excerpt cuts a word or numeric token.")


def _parcel_sentence(wording, *, answering):
    """SV29 (owner, 2026-11-17): a full answer that states one parcel type plainly, for example
    "No, it is not bulky or heavy." A leading yes/no must agree with the phrase when it answers
    the bulky-or-heavy question; otherwise the phrase alone decides. None when unclear."""
    answer, rest = None, wording
    match = re.match(r"^(yes|no|نعم|لا|اي)\s*[,،:-]?\s+", rest)
    if match:
        answer, rest = _PARCEL_ANSWER[match.group(1)], rest[match.end() :]
    rest = _PARCEL_FILLER.sub("", rest).strip().rstrip(".!؟?")
    phrase = _PARCEL_SERVICE.get(rest)
    if phrase is None:
        return None
    if answer is not None and answering and phrase != "unknown" and answer != phrase:
        raise ValueError("Ambiguity: the yes/no answer contradicts the stated parcel type.")
    return phrase


def _price(excerpt, *, cited=False):
    """`cited` (PE1): in a quoted excerpt a comma between words is punctuation, not a number
    separator. The wording must still be a bare price phrase: words around the amount can
    change its meaning, so they stay refused and the model is asked for a tighter quote."""
    text = " ".join(excerpt.translate(_DIGITS).casefold().split())
    currencies = {
        "USD" if token in ("usd", "$", "dollar", "dollars", "دولار") else "LBP"
        for token in _CURRENCY.findall(text)
    }
    if len(currencies) > 1:
        raise ValueError("Ambiguity: conflicting currencies in price evidence.")
    text = (_QUOTE_LABEL if cited else _LABEL).sub("", _CURRENCY.sub("", text)).strip()
    if text in _WORDS:
        return Decimal(_WORDS[text]), currencies
    if "٬" in text:
        if not re.fullmatch(r"\d{1,3}(?:٬\d{3})+(?:\.\d+)?", text):
            raise ValueError("Ambiguity: invalid thousands grouping in price evidence.")
        text = text.replace("٬", "")
    # PE2: outside a quote only a comma between digits ("1,500") is a number separator; a
    # comma between words ("35 dollars, not 20") is punctuation.
    separator = re.search(r"\d\s*,|,\s*\d" if cited else r"\d\s*,\s*\d", text)
    if separator:
        raise ValueError("Ambiguity: number separators need clarification.")
    if len(re.findall(r"(?<!\w)\d+(?:\.\d+)?(?!\w)", text)) > 1:
        raise ValueError(MULTIPLE_AMOUNTS)
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        raise ValueError("Invalid evidence: unsupported price wording.")
    return Decimal(text), currencies


def normalize_currency_price(value, *, currency=None):
    """Parse a currency-bearing proposal without relaxing cited-value validation."""
    if not isinstance(value, str) or not _CURRENCY.search(value):
        return value, None
    amount, units = _price(value)
    if units and currency is not None and currency not in units:
        raise ValueError("Ambiguity: proposed currency conflicts with the order currency.")
    return str(amount), next(iter(units), None)


def check_price_context(value, messages, *, currency=None, correction=None):
    """Compare supported complete merchant price clauses, never arbitrary numbers.

    `correction` (PE1, from `price_correction`): an accepted cited correction supersedes
    prices from earlier messages. Different prices in separate clauses of one message still
    conflict; several amounts inside one clause are left to the model (PE2).

    Structured canonical price changes remain governed by cited evidence. Only
    their address carriers supply additional context; JSON key order cannot
    authorize a correction. Plain explicit corrections follow transcript order.
    """
    identifiers = [m["id"] for m in messages]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Ambiguity: price context requires unique source identifiers.")
    amounts, currencies = set(), set()
    ambiguous = False
    for message in messages:
        if correction is not None and message["id"] == correction["message_id"]:
            amounts.clear()
            if correction["currency"]:
                currencies.clear()
                ambiguous = False
        if message["role"] != "merchant":
            continue
        try:
            record = _structured(message["text"])
        except ValueError:
            continue
        texts = (
            [record.get(field) for field in ("original_address", "clarified_address")]
            if record is not None
            else [message["text"]]
        )
        for text in texts:
            if not isinstance(text, str):
                continue
            for clause in re.split(r"[;؛\n]", text):
                normalized = " ".join(clause.translate(_DIGITS).casefold().split())
                label = _LABEL.match(normalized)
                if (
                    label
                    and re.match(r"\w", normalized[label.end() - 1])
                    and re.match(r"\w", normalized[label.end() :])
                ):
                    continue
                if not label and not _CURRENCY.search(normalized):
                    continue
                try:
                    amount, units = _price(clause)
                except ValueError as error:
                    # PE2: several amounts in one clause are the model's to read; a currency
                    # conflict or a number separator in a labelled clause still holds.
                    if (
                        label
                        and str(error).startswith("Ambiguity:")
                        and str(error) != MULTIPLE_AMOUNTS
                    ):
                        ambiguous = True
                    # Unsupported surrounding prose stays a semantic-review concern.
                    continue
                if record is None and re.match(r"^تصحيح السعر(?=\s|:)", normalized):
                    amounts.clear()
                    if units:
                        currencies.clear()
                        ambiguous = False
                amounts.add(amount)
                currencies.update(units)
    if ambiguous:
        raise ValueError("Ambiguity: explicit contextual price needs clarification.")
    amounts.add(Decimal(value))
    if currency is not None:
        currencies.add(currency)
    if len(amounts) > 1 or len(currencies) > 1:
        raise ValueError(
            "Ambiguity: conflicting explicit price statements; merchant clarification is required."
        )


def _cited_price(text, excerpt, quote, record):
    """Amount and currencies of one cited price quote."""
    if isinstance(quote, bool) or not isinstance(quote, (str, int, Decimal)):
        raise ValueError("Invalid evidence: unsupported cited price.")
    amount, units = _price(str(quote), cited=record is None)
    # A numeric-only quote must not select a convenient occurrence when
    # adjacent explicit units disagree. Do not scan unrelated numbers.
    if record is None:
        for match in re.finditer(re.escape(excerpt), text):
            before = list(_CURRENCY.finditer(text[: match.start()]))
            before = before[-1] if before else None
            if before and not text[before.end() : match.start()].strip():
                units.update(_price("0 " + before.group())[1])
            after = _CURRENCY.match(text[match.end() :].lstrip())
            if after:
                units.update(_price("0 " + after.group())[1])
    if record is not None and record.get("currency") is not None:
        if record["currency"] not in ("USD", "LBP"):
            raise ValueError("Invalid evidence: unsupported cited currency.")
        units.add(record["currency"])
    return amount, units


def cited_currency(sources):
    """OC7 (owner, 2026-11-23): the one currency written with the cited price, else None.

    Invalid or conflicting evidence returns None; `grounded_value` reports it."""
    units = set()
    for text, excerpt in sources:
        try:
            record = _structured(excerpt)
            if record is not None and "order_price" not in record:
                continue
            quote = record["order_price"] if record is not None else excerpt
            units |= _cited_price(text, excerpt, quote, record)[1]
        except ValueError:
            return None
    return next(iter(units)) if len(units) == 1 else None


# A label the merchant put before the address ("el 3enwen", "العنوان:", "Address:") is not
# part of it (az-2, az-4, 2026-11-22). Without a colon, a following definite word may still
# belong to the label ("el 3enwen el jdid", "the new address"), so it stays as written.
_ADDRESS_LABEL = re.compile(
    r"^\s*(?:(?:el|al|l)\s*-?\s*3[ae]nw[ae]n|العنوان|(?:the\s+)?(?:delivery\s+)?address)"
    r"(?:\s+(?:huwe|hwe|howe|هو|is)(?!\w))?+"
    r"(?:\s*:\s*|\s+(?!(?:el|al|l)[\s-]|ال))",
    re.I,
)


def address_text(value):
    """The address without a plain leading label; unchanged when nothing would remain."""
    match = _ADDRESS_LABEL.match(value) if isinstance(value, str) else None
    rest = value[match.end() :].strip() if match else ""
    return rest or value


PHONE_FIELDS = ("customer_phone", "alternative_phone")
# A written phone: digits with the separators merchants use between digit groups.
_PHONE_RUN = re.compile(r"\+?\d[\d\s().\-/]*")


def _written_phones(quote, normalize):
    """Every number the quote writes, normalized like the proposal. A run of digit groups
    ("03 123 456 20$") is tried at each group boundary, never by splitting a group, so an
    adjacent number cannot be borrowed and a changed digit cannot match."""
    numbers = set()
    for run in _PHONE_RUN.finditer(quote.translate(_DIGITS)):
        groups = re.findall(r"\d+", run.group())[:20]
        for first in range(len(groups)):
            for last in range(first + 1, len(groups) + 1):
                written = "+" * (run.group().startswith("+") and first == 0)
                try:
                    numbers.add(normalize(written + "".join(groups[first:last])))
                except ValueError:
                    continue
    return numbers


def _grounded_phone(field, value, sources, normalize):
    """Intake review, 2026-12-02 (owner: "Yes, build it"): a quote proved that the merchant
    wrote a number, not that the proposal copied it. The proposed phone must equal, after the
    same normalization, a number written in one cited quote; otherwise the field is held."""
    if value is None:
        return value
    written = set()
    for text, excerpt in sources:
        start = text.find(excerpt)
        while start >= 0:
            end = start + len(excerpt)
            if (start and excerpt[:1].isdigit() and text[start - 1].isdigit()) or (
                end < len(text) and excerpt[-1:].isdigit() and text[end].isdigit()
            ):
                raise ValueError("Invalid evidence: excerpt cuts a word or numeric token.")
            start = text.find(excerpt, start + 1)
        record = _structured(excerpt)
        quote = excerpt if record is None else record.get(field)
        if isinstance(quote, str):
            written |= _written_phones(quote, normalize)
    if value not in written:
        raise ValueError(
            f"Invalid evidence: proposed {field} differs from the number in its cited quote."
        )
    return value


def grounded_value(
    field, value, sources, *, currency=None, parcel_answer_contexts=(), normalize_phone=None
):
    """Return an attributed value or an existing reducer-compatible ValueError.

    `normalize_phone` is required for phone fields: it is the same normalization the
    proposed value went through."""
    if field in PHONE_FIELDS:
        if normalize_phone is None:
            raise TypeError("Phone grounding needs the proposal's phone normalization.")
        return _grounded_phone(field, value, sources, normalize_phone)
    if field not in {"order_price", "fragile", "parcel_service", "weight_kg", *_INSTRUCTION_FIELDS}:
        return value
    amounts, currencies = [], set()
    for index, (text, excerpt) in enumerate(sources):
        check_occurrences(text, excerpt, field)
        record = _structured(excerpt)
        quote = excerpt
        if record is not None:
            if field not in record:
                raise ValueError(
                    "Invalid evidence: structured quote does not attribute this field."
                )
            quote = record[field]
        if field == "order_price":
            amount, units = _cited_price(text, excerpt, quote, record)
            amounts.append(amount)
            currencies.update(units)
        elif field == "parcel_service":
            if record is not None:
                if quote not in ("normal", "bulky_heavy", "unknown", None):
                    raise ValueError("Invalid evidence: unsupported parcel service.")
                expected = quote
            else:
                wording = " ".join(quote.casefold().split()).rstrip(".!؟?")
                expected = _PARCEL_SERVICE.get(wording) or _parcel_sentence(
                    wording,
                    answering=index < len(parcel_answer_contexts) and parcel_answer_contexts[index],
                )
                if (
                    index < len(parcel_answer_contexts)
                    and parcel_answer_contexts[index]
                    and text.strip() == excerpt.strip()
                ):
                    expected = {
                        "yes": "bulky_heavy",
                        "نعم": "bulky_heavy",
                        "اي": "bulky_heavy",
                        "no": "normal",
                        "لا": "normal",
                    }.get(wording, expected)
                if expected is None:
                    raise ValueError("Invalid evidence: explicit parcel service evidence required.")
            amounts.append(expected)
        elif field == "weight_kg":
            if quote is None and record is not None:
                expected = None
            else:
                wording = str(quote).translate(_DIGITS).casefold().strip()
                match = re.fullmatch(
                    r"(?:weight\s*:?\s*)?(-?\d+(?:\.\d+)?)\s*(?:kg|kilograms?|كغ|كيلوغرام)?",
                    wording,
                )
                if not match:
                    raise ValueError("Invalid evidence: explicit numeric weight required.")
                if record is None and wording == match[1] and text.strip() != excerpt.strip():
                    raise ValueError(
                        "Invalid evidence: weight needs its own numeric source or units."
                    )
                expected = Decimal(match[1])
            amounts.append(expected)
        elif field == "fragile":
            if record is not None and (isinstance(quote, bool) or quote is None):
                expected = quote
            elif isinstance(quote, str) and " ".join(quote.casefold().split()) in _FRAGILE:
                expected = _FRAGILE[" ".join(quote.casefold().split())]
            else:
                raise ValueError("Invalid evidence: unsupported fragility wording.")
            amounts.append(expected)
        elif re.search(NEGATION_PATTERN.removesuffix("$"), str(quote), re.I):
            if not isinstance(quote, str) or not isinstance(value, str) or quote not in value:
                raise ValueError("Invalid evidence: preserve full negated instructions verbatim.")
    if field in ("order_price", "fragile", "parcel_service", "weight_kg"):
        if len(set(amounts)) != 1 or len(currencies) > 1:
            raise ValueError("Ambiguity: conflicting cited values or currencies.")
        if currencies and currency is not None and currency not in currencies:
            raise ValueError("Ambiguity: cited currency conflicts with the order currency.")
        expected_value = (
            Decimal(value) if field in ("order_price", "weight_kg") and value is not None else value
        )
        if amounts[0] != expected_value:
            raise ValueError(f"Invalid evidence: proposed {field} differs from its cited value.")
        # Keep the first cited representation and the caller's evidence ordering.
        return str(amounts[0]) if field == "order_price" else value
    return value
