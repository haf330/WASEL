"""Case points: the coordination agent's checked memory (M156, owner 2026-11-22).

A case keeps a short list of the facts it needs. Code draws the list up when it is read; nothing
about the list is the model's to invent (AM1): the facts every report covers for this kind of case
(core points), plus the playbook's tests for the recorded reason (optional points), plus any point
the decider adds with a reason. Each point has one state, folded from append-only trace events:

- open: not yet asked;
- asked: a question naming it went out and no reply has settled it;
- vague: a reply touched it without answering it (someone else who could know may be asked);
- settled: a reply answered it; an exact quote and its message number are kept;
- disputed: two first-hand accounts differ;
- unavailable: the person who could know said they do not, the question limit was reached, or
  two people were asked and it is still vague.

A small model call (the memory writer) proposes updates after each reply; code accepts an update
only when its quote is found word for word in the cited new message (AM2). A settled point changes
only on a newer message (AM3). Code also keeps the question limits: an ask names an open point,
one question per point and person (M167 replaced AM7's one follow-up), 3 question rounds per
person before the report (a 4th was
tried on 2026-11-22 and removed on 2026-11-23), and a safety stop at 8 for the whole case
(AM4). Core points record evidence for the report. Completing them does not restrict questions
(M176).
The decider's view lists the playbook's tests only once touched (M167): untouched, they
read as a to-do list and drew checklist questions after a full first answer.
"""

import re
import unicodedata

from pydantic import Field

from wasel_core.domain.records import Record

STATES = ("open", "asked", "vague", "settled", "disputed", "unavailable")
DONE = frozenset({"settled", "disputed", "unavailable"})
WRITER_STATES = ("settled", "vague", "disputed", "unavailable")

# AM4 (owner, 2026-11-22): rounds, not questions in one message. Reminders, the details check and
# plain updates are not questions; the Branch Manager is not counted.
# AM4: 3 rounds per person. Owner, 2026-11-22 (M160), tried a 4th; the agent used it and the
# points design failed more question limits, so back to 3 (owner, 2026-11-23: "Yes, fix both").
ROUNDS_PER_PERSON = 3
ROUNDS_PER_CASE = 8
# Manager task (owner, 2026-11-24: "Yes, enforce it"): the question the manager asked plus one
# follow-up per person, counted from the latest task; a new task starts a fresh count.
TASK_ROUNDS_PER_PERSON = 2
# M167 (owner, 2026-11-23: "Yes, build 1, 2, 3, 5"): one question per point and person; a reply
# is their answer. A re-ask in other words read as odd interrogation. Still vague once two people
# were asked: unavailable.
ASKS_PER_POINT_AND_PERSON = 1
# M187 (owner, 2026-11-24: "Yes, allow one re-ask"): a reply that did not address the question
# (the point is `vague`) gets one clear re-ask from the same person.
ASKS_AFTER_A_NON_ANSWER = 2
VAGUE_ASKS_BEFORE_UNAVAILABLE = 2

# Core points: what every report for this kind of case covers (the decide prompt's report topics).
# Each asks for one fact, so a clear answer settles it (owner, 2026-11-23: "and why" left clear
# answers vague and opened follow-ups).
# `who` names the roles that could know; a relay keeps its source in the quote.
CORE = {
    "cancellation": (
        (
            "A1",
            "The parcel holder's own account of what happened",
            ("parcel_holder", "branch_staff"),
        ),
        (
            "A2",
            "Why delivery failed, beyond the reason the record repeats",
            ("parcel_holder", "merchant", "branch_staff"),
        ),
        (
            "A3",
            "What the customer said, passed on by the merchant or the holder",
            ("merchant", "parcel_holder"),
        ),
        (
            "A4",
            "Whether delivery on this trip is still possible",
            ("parcel_holder", "merchant"),
        ),
    ),
    "delay": (
        (
            "A1",
            "The parcel holder's own account of what happened",
            ("parcel_holder", "branch_staff"),
        ),
        (
            "A2",
            "Why delivery failed, beyond the reason the record repeats",
            ("parcel_holder", "merchant", "branch_staff"),
        ),
        (
            "A5",
            "What the holder will do next",
            ("parcel_holder", "branch_staff"),
        ),
    ),
}
OPTIONAL = {
    "cancellation": (
        (
            "A6",
            "Any limit people gave for the next delivery, in their words",
            ("merchant", "parcel_holder"),
        ),
    ),
    "delay": (
        (
            "A3",
            "What the customer said, passed on by the merchant or the holder",
            ("merchant", "parcel_holder"),
        ),
        (
            "A4",
            "Whether delivery on this trip is still possible",
            ("parcel_holder", "merchant"),
        ),
        (
            "A6",
            "Any limit people gave for the next delivery, in their words",
            ("merchant", "parcel_holder"),
        ),
    ),
}


class Point(Record):
    id: str
    label: str
    core: bool
    who: tuple[str, ...]
    state: str = "open"
    quote: str | None = None
    message: int | None = None
    reason: str | None = None
    asked: tuple[str, ...] = ()  # question ids
    asked_of: tuple[str, ...] = ()  # roles asked about it, in order
    added: bool = False  # by the decider (`new:`)
    test: bool = False  # one of the playbook's tests


class MemoryUpdate(Record):
    """The memory writer's reading of one point after new replies."""

    # The point's `id`. Up to 200 characters so a copied label reaches `with_ids` and
    # `check_updates`, which explain the mistake; a 40-character limit only said "too long" and
    # stopped three cases on 2026-11-25 after three failed corrections.
    point: str = Field(max_length=200)
    state: str = Field(pattern="^(settled|vague|disputed|unavailable)$")
    message: int = Field(strict=True, gt=0)
    quote: str = Field(min_length=1, max_length=400)
    why: str = Field(max_length=300)


class MemoryWrite(Record):
    """Zero or more point updates; an empty list when the new replies touch no point."""

    updates: tuple[MemoryUpdate, ...] = Field(default=(), max_length=12)


def _tests(view) -> list[tuple[str, str, tuple[str, ...]]]:
    """Every playbook test (id, question, who) found in the playbook view for this case."""
    found = []

    def walk(value):
        if isinstance(value, dict):
            if {"id", "question", "who"} <= value.keys():
                who = value["who"]
                found.append(
                    (
                        value["id"],
                        value["question"],
                        tuple(who) if isinstance(who, list) else (who,),
                    )
                )
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(view)
    seen, unique = set(), []
    for item in found:
        if item[0] not in seen:
            seen.add(item[0])
            unique.append(item)
    return unique


def catalogue(kind: str, playbook: dict, added=()) -> dict[str, Point]:
    """The case's points before any update: core, the playbook's tests, then decider-added ones."""
    points = {}
    for pid, label, who in CORE[kind]:
        points[pid] = Point(id=pid, label=label, core=True, who=who)
    for pid, label, who in OPTIONAL[kind]:
        points.setdefault(pid, Point(id=pid, label=label, core=False, who=who))
    for pid, label, who in _tests(playbook):
        points.setdefault(pid, Point(id=pid, label=label, core=False, who=who, test=True))
    for pid, label, who in added:
        points.setdefault(pid, Point(id=pid, label=label, core=False, who=who, added=True))
    return points


def fold(points: dict[str, Point], events) -> dict[str, Point]:
    """Apply `point_asked` and `point_update` trace events in order (append-only memory)."""
    asks_by_point: dict[str, list[str]] = {}
    roles_by_point: dict[str, list[str]] = {}
    for event in events:
        data = event.data
        pid = data.get("point")
        if pid not in points:
            continue
        point = points[pid]
        if event.kind == "point_asked":
            asks_by_point.setdefault(pid, []).append(data["question"])
            if data.get("to"):
                roles_by_point.setdefault(pid, []).append(data["to"])
            update = {
                "asked": tuple(asks_by_point[pid]),
                "asked_of": tuple(roles_by_point.get(pid, ())),
            }
            if point.state in ("open", "vague"):
                update["state"] = "asked"
            points[pid] = point.model_copy(update=update)
        elif event.kind == "point_update":
            points[pid] = point.model_copy(
                update={
                    "state": data["state"],
                    "quote": data.get("quote"),
                    "message": data.get("message"),
                    "reason": data.get("why"),
                }
            )
    # Still vague after two people were asked: unavailable (M167; was AM7's one follow-up).
    for pid, point in points.items():
        if point.state == "vague" and len(point.asked) >= VAGUE_ASKS_BEFORE_UNAVAILABLE:
            points[pid] = point.model_copy(
                update={"state": "unavailable", "reason": "still vague after two questions"}
            )
    return points


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().casefold()


_CUSTOMER_CHECK = re.compile(
    r"(?:^|[.!?] )(?:(?:will|would|could|can) you check|please check|have you (?:now )?checked)"
    r" with the customer(?: now)?(?: and confirm)? whether (.+)$"
)
_AGREED_ATTEMPT = re.compile(r"^(?:you|they|we) agreed (?:on|to) (?:an|a delivery) attempt\b")
_CHECK_NON_ANSWER = re.compile(
    r"(?:ok|okay|not yet|i don't know|"
    r"i (?:haven't|have not) checked(?: with (?:them|the customer))?(?: yet)?"
    r"(?:,? so i don't know(?: if (?:we|they) agreed)?)?|"
    r"بعد ما سألت الزبون|بعد ما تأكدت|ما بعرف|تمام)"
)


def customer_check(question: str) -> str | None:
    """Compare explicit requests to check, keeping the fact and time they ask to confirm."""
    match = _CUSTOMER_CHECK.search(normalize(question).rstrip("?"))
    if match is None:
        return None
    return _AGREED_ATTEMPT.sub("agreed attempt", match[1])


def check_non_answer(reply: str, earlier_replies: list[str]) -> bool:
    """Recognize an unperformed check without discarding additional information."""
    first, *rest = normalize(reply).rstrip(".!?؟").split(". ")
    if _CHECK_NON_ANSWER.fullmatch(first) is None:
        return False
    if not rest:
        return True
    known = {
        sentence
        for text in earlier_replies
        for sentence in normalize(text).rstrip(".!?؟").split(". ")
    }
    return all(sentence in known for sentence in rest)


def with_ids(write: MemoryWrite, points: dict[str, Point]) -> MemoryWrite:
    """The writer's answer with a point given by its exact label (any case, spacing or final
    full stop) replaced by that point's id. Anything else is left for `check_updates`."""
    by_label = {normalize(p.label).rstrip("."): pid for pid, p in points.items()}
    updates = tuple(
        update
        if update.point in points
        else update.model_copy(
            update={"point": by_label.get(normalize(update.point).rstrip("."), update.point)}
        )
        for update in write.updates
    )
    return write.model_copy(update={"updates": updates})


def check_updates(write: MemoryWrite, points: dict[str, Point], new_messages: dict[int, str]):
    """Problems that send the writer's answer back; empty when every update is acceptable."""
    problems = []
    for update in write.updates:
        if update.point not in points:
            problems.append(
                f"{update.point} is not a point of this case; use an `id` from `points`."
            )
            continue
        if update.message not in new_messages:
            problems.append(
                f"{update.point}: message {update.message} is not one of the new replies; cite "
                "only a `number` from `new_replies`."
            )
            continue
        if normalize(update.quote) not in normalize(new_messages[update.message]):
            problems.append(
                f"{update.point}: the quote is not found word for word in message "
                f"{update.message}; copy the words exactly."
            )
    return problems


def screen(write: MemoryWrite, points: dict[str, Point], senders: dict[int, str], asked: set):
    """Split the writer's updates into those code accepts and those it drops, with why (live smoke
    check, 2026-11-22). `senders` maps a new reply's number to its sender's role; `asked` holds
    (point, role) pairs a question went out for. Two rules, each a general principle:
    - a reply leaves a point vague only when a question asked its sender about that point;
    - a point is unavailable only when a person who could know it says so.
    """
    kept, dropped = [], []
    for update in write.updates:
        role = senders.get(update.message)
        point = points[update.point]
        if update.state == "vague" and (update.point, role) not in asked:
            dropped.append(
                (update, f"nobody asked the {role} about {update.point}; it keeps its state")
            )
        elif update.state == "unavailable" and role not in point.who:
            dropped.append((update, f"the {role} is not among who could know {update.point}"))
        else:
            kept.append(update)
    return kept, dropped


def shown_to_decider(point: Point) -> bool:
    """M167: an untouched playbook test stays in `playbook`, not in the list of things to find
    out; every other point, and a test once asked or answered, is listed."""
    return not point.test or point.state != "open" or bool(point.asked)


def view(points: dict[str, Point]) -> list[dict]:
    """The decider's points table: open points in full first, finished ones short."""
    order = sorted(
        (p for p in points.values() if shown_to_decider(p)),
        key=lambda p: (p.state in DONE, not p.core, p.id),
    )
    shown = []
    for point in order:
        if point.state in DONE:
            shown.append(
                {
                    "id": point.id,
                    "state": point.state,
                    "label": point.label,
                    "quote": point.quote,
                    "message": point.message,
                    **({"why": point.reason} if point.reason else {}),
                }
            )
        else:
            shown.append(
                {
                    "id": point.id,
                    "core": point.core,
                    "state": point.state,
                    "label": point.label,
                    "who_could_know": list(point.who),
                    "asked": list(point.asked),
                    "asked_of": list(point.asked_of),
                    **({"quote": point.quote, "message": point.message} if point.quote else {}),
                }
            )
    return shown
