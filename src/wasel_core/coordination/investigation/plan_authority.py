"""Explicit references to previous plans and authorized delivery windows."""

import re
import unicodedata
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta

from wasel_core.coordination.timing import BEIRUT
from wasel_core.domain.coordination import OutboundMessage

CLOCK = re.compile(
    r"(?<![\w:])(?:(?P<hour>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)"
    r"(?:\s*(?P<suffix>a\.?m\.?|p\.?m\.?))?|"
    r"(?P<short_hour>0?[1-9]|1[0-2])\s*(?P<short_suffix>a\.?m\.?|p\.?m\.?))(?![\w:])"
)
WEEKDAYS = (
    ("monday", "الاثنين", "الإثنين"),
    ("tuesday", "الثلاثاء"),
    ("wednesday", "الأربعاء", "الاربعاء"),
    ("thursday", "الخميس"),
    ("friday", "الجمعة"),
    ("saturday", "السبت"),
    ("sunday", "الأحد", "الاحد"),
)
DAY = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|today|tomorrow|اليوم|غدا|بكرا|"
    + "|".join(word for names in WEEKDAYS for word in names)
    + r")\b"
)
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
PLAIN_YES = re.compile(r"(?:yes|approved|approve|ok(?:ay)?|نعم|موافق|اي|إي|تمام)[.!، ]*")


def _normalized(text: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", text).casefold().translate(DIGITS)
        if not unicodedata.combining(char)
    )


def _clocks(text: str) -> list[tuple[re.Match, time]]:
    results = []
    for match in CLOCK.finditer(text):
        hour = int(match["hour"] or match["short_hour"])
        minute = int(match["minute"] or 0)
        suffix = match["suffix"] or match["short_suffix"]
        if suffix:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if suffix.startswith("p") else 0)
        results.append((match, time(hour, minute)))
    return results


def _day(text: str, at: datetime) -> date | None:
    hints = set(DAY.findall(text))
    if len(hints) != 1:
        return None
    (hint,) = hints
    local = at.astimezone(BEIRUT).date()
    if hint in {"today", "اليوم"}:
        return local
    if hint in {"tomorrow", "غدا", "بكرا"}:
        return local + timedelta(days=1)
    for weekday, names in enumerate(WEEKDAYS):
        if hint in {_normalized(name) for name in names}:
            return local + timedelta(days=(weekday - local.weekday()) % 7)
    try:
        return date.fromisoformat(hint)
    except ValueError:
        return None


def _driver_names(text: str, driver_names) -> set[str]:
    names = {_normalized(name) for name in driver_names if name}
    first_counts = Counter(name.split()[0] for name in names if name.split())
    return {
        name
        for name in names
        if name.split()
        and (
            re.search(rf"\b{re.escape(name)}\b", text)
            or (
                len(first := name.split()[0]) >= 3
                and first_counts[first] == 1
                and re.search(rf"\b{re.escape(first)}\b", text)
            )
        )
    }


def _plan_facts(words: str, at: datetime, driver_names) -> set:
    text = _normalized(words)
    facts = {("time", clock) for _, clock in _clocks(text)}
    facts.update(("driver", name) for name in _driver_names(text, driver_names))
    if day := _day(text, at):
        facts.add(("day", day))
    return facts


def earlier_plan_reply(message, proposal, earlier, outbound, driver_names) -> bool:
    """A channel reference or distinguishing plan details can identify an older plan."""
    if not earlier:
        return False
    if message.reply_to:
        old_keys = {
            (kind, str(old.proposal_id)) for old in earlier for kind in ("proposal", "details")
        }
        if any(
            isinstance(sent, OutboundMessage)
            and sent.send_result is not None
            and sent.send_result.provider_reference == message.reply_to
            and tuple(sent.dedupe_key.split(":", 2)[:2]) in old_keys
            for sent in outbound
        ):
            return True
    reply = _plan_facts(message.text, message.received_at, driver_names)
    current = _plan_facts(proposal.proposed_solution, proposal.created_at, driver_names)
    for old in earlier:
        old_facts = _plan_facts(old.proposed_solution, old.created_at, driver_names)
        if old.decision_words:
            old_facts |= _plan_facts(old.decision_words, old.decided_at, driver_names)
        if reply & (old_facts - current) and not reply & (current - old_facts):
            return True
    return False


def delivery_window(proposal, manager_words: str, driver_name: str, *, same_holder: bool):
    """Read only an explicit single-day delivery window for the named/assigned driver."""
    text = _normalized(manager_words).strip()
    at = proposal.decided_at
    if PLAIN_YES.fullmatch(text) and proposal.state == "approved":
        text = _normalized(proposal.proposed_solution)
        at = proposal.created_at
    actors = {re.escape(_normalized(driver_name))}
    if same_holder:
        actors.update(
            {
                r"the (?:same |current |assigned )?driver",
                r"السائق(?: نفسه)?",
                re.escape(_normalized(driver_name).split()[0]),
            }
        )
    actor = "(?:" + "|".join(sorted(actors)) + ")"
    clocks = _clocks(text)
    day = _day(text, at)
    if day is None or len(clocks) != 2:
        return None
    (first, start), (second, end) = clocks
    # Bind the delivery instruction to this driver in the clause that gives the window.
    clause = re.split(r"[,،;؛\n]", text[: first.start()])[-1]
    if not re.search(
        rf"\b(?:{actor}\s+(?:(?:may|can|will|should|must|to)\s+)?(?:deliver|يوصل|يسلم)"
        rf"|(?:delivery|deliver|التوصيل)\s+(?:with|مع)\s+{actor})\b",
        clause,
    ):
        return None
    connector = text[first.end() : second.start()].strip()
    prefix = text[: first.start()].rstrip()
    if (
        not (
            connector in {"-", "–", "—", "to", "الى", "إلى", "حتى"}
            or (connector in {"and", "و"} and re.search(r"\b(?:between|بين)\b", prefix))
        )
        or start >= end
    ):
        return None
    return datetime.combine(day, start, BEIRUT), datetime.combine(day, end, BEIRUT)


def agreed_delivery_time(words: str, at: datetime, window) -> datetime | None:
    """Resolve a quoted clock within the approved date/window; implicit dates mean today."""
    text = _normalized(words)
    clocks = _clocks(text)
    if len(clocks) != 1:
        return None
    day = _day(text, at)
    if day is None:
        if DAY.search(text):
            return None
        day = at.astimezone(BEIRUT).date()
    moment = datetime.combine(day, clocks[0][1], BEIRUT)
    if moment > at and window[0] <= moment <= window[1]:
        return moment.astimezone(UTC)
    return None
