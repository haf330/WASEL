"""SQLite topic memory (CR-1): each person's current topic and which topic our messages belong
to, so a restart continues where it stopped."""

import json
from datetime import datetime
from uuid import UUID

from wasel_core.conversation.topics import (
    HeldMessage,
    Topic,
    TopicKind,
    TopicState,
    person_key,
)
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.messaging import MessageRecipient, TextMessage
from wasel_core.memory.database import MemoryConflict, SQLiteDatabase


def _topic(row) -> Topic:
    channel, reference = row["person"].split(":", 1)
    return Topic(
        topic_id=UUID(row["topic_id"]),
        person=MessageRecipient(channel=SourceChannel(channel), recipient_reference=reference),
        kind=TopicKind(row["kind"]),
        state=TopicState(row["state"]),
        started_at=datetime.fromisoformat(row["started_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


class SQLiteTopicMemory:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def claim_inbound(self, person: MessageRecipient, dedupe_key: str, at: datetime) -> bool:
        """False when this delivery was already handled."""
        try:
            with self.database.transaction(write=True) as con:
                con.execute(
                    "INSERT INTO topic_inbound (dedupe_key,person,recorded_at) VALUES (?,?,?)",
                    (dedupe_key, person_key(person), at.isoformat()),
                )
        except MemoryConflict:
            return False
        return True

    def release_inbound(self, dedupe_key: str) -> None:
        """Handling failed before anything was decided: let a redelivery try again."""
        with self.database.transaction(write=True) as con:
            con.execute("DELETE FROM topic_inbound WHERE dedupe_key=?", (dedupe_key,))

    def active(self, person: MessageRecipient) -> Topic | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT * FROM topics WHERE person=? AND state='active'", (person_key(person),)
            ).fetchone()
        return _topic(row) if row else None

    def start(self, topic: Topic) -> None:
        """Refused (MemoryConflict) if the person already has an active topic."""
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topics (topic_id,person,kind,state,started_at,updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (
                    str(topic.topic_id),
                    person_key(topic.person),
                    topic.kind.value,
                    topic.state.value,
                    topic.started_at.isoformat(),
                    topic.updated_at.isoformat(),
                ),
            )

    def set_state(self, topic_id: UUID, state: TopicState, at: datetime) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "UPDATE topics SET state=?, updated_at=? WHERE topic_id=?",
                (state.value, at.isoformat(), str(topic_id)),
            )
            if state == TopicState.CLOSED:
                con.execute("DELETE FROM topic_order_state WHERE topic_id=?", (str(topic_id),))
                con.execute(
                    "UPDATE topic_drafts SET payload=NULL WHERE topic_id=?", (str(topic_id),)
                )

    def topic(self, topic_id: UUID) -> Topic | None:
        with self.database.transaction() as con:
            row = con.execute("SELECT * FROM topics WHERE topic_id=?", (str(topic_id),)).fetchone()
        return _topic(row) if row else None

    def remember_message(self, provider_reference: str, topic_id: UUID, at: datetime) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT OR IGNORE INTO topic_messages (provider_reference,topic_id,recorded_at) "
                "VALUES (?,?,?)",
                (provider_reference, str(topic_id), at.isoformat()),
            )

    def has_messages(self, topic_id: UUID) -> bool:
        """NC7: whether anything was already sent for this topic (its label goes first only)."""
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT 1 FROM topic_messages WHERE topic_id=? LIMIT 1", (str(topic_id),)
            ).fetchone()
        return row is not None

    def topic_for_message(self, provider_reference: str) -> Topic | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT t.* FROM topic_messages m JOIN topics t ON t.topic_id=m.topic_id "
                "WHERE m.provider_reference=?",
                (provider_reference,),
            ).fetchone()
        return _topic(row) if row else None

    # OL1: the company result of a confirmed order, linked to its closed topic.

    def await_result(self, reference: str, topic_id: UUID) -> None:
        """Recorded before the order is queued, so the result always finds its topic."""
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT OR IGNORE INTO topic_results (reference,topic_id,state) "
                "VALUES (?,?,'pending')",
                (reference, str(topic_id)),
            )

    def awaited(self, reference: str) -> tuple[Topic, str] | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT t.*, r.state AS result FROM topic_results r "
                "JOIN topics t ON t.topic_id=r.topic_id WHERE r.reference=?",
                (reference,),
            ).fetchone()
        return (_topic(row), row["result"]) if row else None

    def set_result(self, reference: str, state: str) -> None:
        with self.database.transaction(write=True) as con:
            con.execute("UPDATE topic_results SET state=? WHERE reference=?", (state, reference))

    def result_state(self, topic_id: UUID) -> str | None:
        """The latest confirmed order of this topic: pending wins over a reported result."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT state FROM topic_results WHERE topic_id=?", (str(topic_id),)
            ).fetchall()
        states = {row["state"] for row in rows}
        return next(
            (s for s in ("pending", "created", "unknown", "not_created") if s in states), None
        )

    # MB1: messages held for a short wait and handled together.

    def hold_inbound(
        self,
        person,
        dedupe_key: str,
        text: str,
        reply_to,
        at: datetime,
        *,
        check_staff: bool = False,
    ) -> bool | str:
        """Claim the delivery and hold its text in one step.

        When `check_staff` is False (default), returns True when held or False for a duplicate.
        When `check_staff` is True, checks `staff_until` inside the same write transaction and
        returns `"staff_holding"` (stored directly in `staff_inbound`), `"expired"` (quiet
        period ended; caller must hand back under person_locks), `"held"`, or `"duplicate"`.
        """
        key = person_key(person)
        try:
            with self.database.transaction(write=True) as con:
                if check_staff:
                    row = con.execute(
                        "SELECT staff_until FROM topic_people WHERE person=?", (key,)
                    ).fetchone()
                    if row and row["staff_until"]:
                        until = datetime.fromisoformat(row["staff_until"])
                        if at >= until:
                            return "expired"
                        con.execute(
                            "INSERT INTO topic_inbound (dedupe_key,person,recorded_at) "
                            "VALUES (?,?,?)",
                            (dedupe_key, key, at.isoformat()),
                        )
                        con.execute(
                            "INSERT INTO staff_inbound (person,dedupe_key,text,reply_to,choice,"
                            "received_at) VALUES (?,?,?,?,?,?)",
                            (key, dedupe_key, text, reply_to, None, at.isoformat()),
                        )
                        return "staff_holding"
                con.execute(
                    "INSERT INTO topic_inbound (dedupe_key,person,recorded_at) VALUES (?,?,?)",
                    (dedupe_key, key, at.isoformat()),
                )
                con.execute(
                    "INSERT INTO topic_pending (person,dedupe_key,text,reply_to,received_at) "
                    "VALUES (?,?,?,?,?)",
                    (key, dedupe_key, text, reply_to, at.isoformat()),
                )
        except MemoryConflict:
            return "duplicate" if check_staff else False
        return "held" if check_staff else True

    def pending(self, person: MessageRecipient) -> tuple[HeldMessage, ...]:
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM topic_pending WHERE person=? ORDER BY sequence",
                (person_key(person),),
            ).fetchall()
        return tuple(
            HeldMessage(
                sequence=row["sequence"],
                dedupe_key=row["dedupe_key"],
                text=row["text"],
                reply_to=row["reply_to"],
                received_at=datetime.fromisoformat(row["received_at"]),
            )
            for row in rows
        )

    def pending_people(self):
        """(person, first held, last held) for everyone with a message not yet tried. A
        burst whose turn failed waits for the person's next message instead of looping."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT person, MIN(received_at) AS first, MAX(received_at) AS last "
                "FROM topic_pending GROUP BY person HAVING MIN(attempts)=0 ORDER BY first"
            ).fetchall()
        people = []
        for row in rows:
            channel, reference = row["person"].split(":", 1)
            person = MessageRecipient(channel=SourceChannel(channel), recipient_reference=reference)
            people.append(
                (
                    person,
                    datetime.fromisoformat(row["first"]),
                    datetime.fromisoformat(row["last"]),
                )
            )
        return tuple(people)

    def pending_after(self, person: MessageRecipient, sequence: int) -> bool:
        with self.database.transaction() as con:
            return (
                con.execute(
                    "SELECT 1 FROM topic_pending WHERE person=? AND sequence>? LIMIT 1",
                    (person_key(person), sequence),
                ).fetchone()
                is not None
            )

    def clear_pending(self, person: MessageRecipient, through: int) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "DELETE FROM topic_pending WHERE person=? AND sequence<=?",
                (person_key(person), through),
            )

    def mark_pending_tried(self, person: MessageRecipient, at: datetime | None = None) -> int:
        """Count one failed try of this person's waiting messages; returns the most tries."""
        with self.database.transaction(write=True) as con:
            con.execute(
                "UPDATE topic_pending SET attempts=attempts+1, tried_at=? WHERE person=?",
                (at.isoformat() if at else None, person_key(person)),
            )
            row = con.execute(
                "SELECT MAX(attempts) FROM topic_pending WHERE person=?", (person_key(person),)
            ).fetchone()
        return row[0] or 0

    # K3: automatic retries of failed turns.

    def retry_due(self, now: datetime, delays: tuple[float, ...]):
        """People whose failed messages are due for their next automatic try."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT person, MIN(attempts) AS tries, MAX(tried_at) AS tried "
                "FROM topic_pending GROUP BY person HAVING MIN(attempts) > 0"
            ).fetchall()
        due = []
        for row in rows:
            tries, tried = row["tries"], row["tried"]
            if tries > len(delays) or tried is None:
                continue  # retries used up: waiting for the team or the person
            if (now - datetime.fromisoformat(tried)).total_seconds() >= delays[tries - 1]:
                channel, reference = row["person"].split(":", 1)
                due.append(
                    MessageRecipient(channel=SourceChannel(channel), recipient_reference=reference)
                )
        return tuple(due)

    def record_turn_failure(self, person, attempt: int, reason: str, texts, at: datetime):
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO turn_failures (person,attempt,reason,messages,at) VALUES (?,?,?,?,?)",
                (
                    person_key(person),
                    attempt,
                    reason,
                    json.dumps(list(texts), ensure_ascii=False),
                    at.isoformat(),
                ),
            )

    def turn_failures(self, limit: int = 50):
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM turn_failures ORDER BY sequence DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {
                "person": row["person"],
                "attempt": row["attempt"],
                "reason": row["reason"],
                "messages": json.loads(row["messages"]),
                "at": row["at"],
            }
            for row in rows
        ]

    def set_team(self, person: MessageRecipient, since: datetime | None) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topic_people (person,team_since) VALUES (?,?) "
                "ON CONFLICT(person) DO UPDATE SET team_since=excluded.team_since",
                (person_key(person), since.isoformat() if since else None),
            )

    def team_people(self):
        """People whose failed messages wait for the team, with since when."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT person, team_since FROM topic_people WHERE team_since IS NOT NULL"
            ).fetchall()
        return tuple((row["person"], datetime.fromisoformat(row["team_since"])) for row in rows)

    def reset_tries(self, person: MessageRecipient) -> int:
        """Operations "retry now": the waiting messages are handled again on the next tick."""
        with self.database.transaction(write=True) as con:
            changed = con.execute(
                "UPDATE topic_pending SET attempts=0, tried_at=NULL WHERE person=?",
                (person_key(person),),
            ).rowcount
        return changed

    def skipped_reply(self, person: MessageRecipient) -> bool:
        row = self._person(person)
        return bool(row and row["skipped_reply"])

    def set_skipped_reply(self, person: MessageRecipient, skipped: bool) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topic_people (person,skipped_reply) VALUES (?,?) "
                "ON CONFLICT(person) DO UPDATE SET skipped_reply=excluded.skipped_reply",
                (person_key(person), int(skipped)),
            )

    # SN2: staff hold a person's conversation; the agent stays quiet for that person.

    def staff_until(self, person: MessageRecipient) -> datetime | None:
        row = self._person(person)
        return datetime.fromisoformat(row["staff_until"]) if row and row["staff_until"] else None

    def staff_holding(self, person: MessageRecipient, now: datetime) -> bool:
        until = self.staff_until(person)
        return until is not None and now < until

    def set_staff_until(self, person: MessageRecipient, until: datetime | None) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topic_people (person,staff_until) VALUES (?,?) "
                "ON CONFLICT(person) DO UPDATE SET staff_until=excluded.staff_until",
                (person_key(person), until.isoformat() if until else None),
            )

    def staff_holds(self) -> tuple[tuple[MessageRecipient, datetime], ...]:
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT person, staff_until FROM topic_people WHERE staff_until IS NOT NULL"
            ).fetchall()
        holds = []
        for row in rows:
            channel, reference = row["person"].split(":", 1)
            person = MessageRecipient(channel=SourceChannel(channel), recipient_reference=reference)
            holds.append((person, datetime.fromisoformat(row["staff_until"])))
        return tuple(holds)

    def record_staff_message(self, person, message_id: str, text: str, at: datetime) -> bool:
        """False when this staff message was already recorded."""
        try:
            with self.database.transaction(write=True) as con:
                con.execute(
                    "INSERT INTO staff_messages (person,message_id,text,sent_at) VALUES (?,?,?,?)",
                    (person_key(person), message_id, text, at.isoformat()),
                )
        except MemoryConflict:
            return False
        return True

    def keep_for_staff(self, person, dedupe_key, text, reply_to, choice, at: datetime) -> bool:
        """Claim a delivery and keep it uninterpreted for staff. False for a duplicate."""
        try:
            with self.database.transaction(write=True) as con:
                con.execute(
                    "INSERT INTO topic_inbound (dedupe_key,person,recorded_at) VALUES (?,?,?)",
                    (dedupe_key, person_key(person), at.isoformat()),
                )
                con.execute(
                    "INSERT INTO staff_inbound (person,dedupe_key,text,reply_to,choice,"
                    "received_at) VALUES (?,?,?,?,?,?)",
                    (person_key(person), dedupe_key, text, reply_to, choice, at.isoformat()),
                )
        except MemoryConflict:
            return False
        return True

    def hold_for_staff(self, person: MessageRecipient, until: datetime) -> int:
        """Atomically start/refresh staff hold and move any waiting burst text to staff."""
        key = person_key(person)
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topic_people (person,staff_until) VALUES (?,?) "
                "ON CONFLICT(person) DO UPDATE SET staff_until=excluded.staff_until",
                (key, until.isoformat()),
            )
            moved = con.execute(
                "INSERT INTO staff_inbound (person,dedupe_key,text,reply_to,received_at) "
                "SELECT person,dedupe_key,text,reply_to,received_at FROM topic_pending "
                "WHERE person=? ORDER BY sequence",
                (key,),
            ).rowcount
            con.execute("DELETE FROM topic_pending WHERE person=?", (key,))
        return moved

    def move_pending_to_staff(self, person: MessageRecipient) -> int:
        """Text still waiting for its burst when staff took over is kept, not interpreted."""
        with self.database.transaction(write=True) as con:
            moved = con.execute(
                "INSERT INTO staff_inbound (person,dedupe_key,text,reply_to,received_at) "
                "SELECT person,dedupe_key,text,reply_to,received_at FROM topic_pending "
                "WHERE person=? ORDER BY sequence",
                (person_key(person),),
            ).rowcount
            con.execute("DELETE FROM topic_pending WHERE person=?", (person_key(person),))
        return moved

    def kept_for_staff(self, person: MessageRecipient) -> tuple[str, ...]:
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT text FROM staff_inbound WHERE person=? ORDER BY sequence",
                (person_key(person),),
            ).fetchall()
        return tuple(row["text"] for row in rows)

    def staff_messages(self, person: MessageRecipient) -> tuple[str, ...]:
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT text FROM staff_messages WHERE person=? ORDER BY sequence",
                (person_key(person),),
            ).fetchall()
        return tuple(row["text"] for row in rows)

    def _person(self, person: MessageRecipient):
        with self.database.transaction() as con:
            return con.execute(
                "SELECT * FROM topic_people WHERE person=?", (person_key(person),)
            ).fetchone()

    def language(self, person: MessageRecipient) -> str | None:
        row = self._person(person)
        return row["language"] if row else None

    def set_language(self, person: MessageRecipient, language: str) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topic_people (person,language) VALUES (?,?) "
                "ON CONFLICT(person) DO UPDATE SET language=excluded.language",
                (person_key(person), language),
            )

    def pending_menu(self, person: MessageRecipient) -> TopicKind | None:
        row = self._person(person)
        return TopicKind(row["pending_menu"]) if row and row["pending_menu"] else None

    def set_pending_menu(self, person: MessageRecipient, kind: TopicKind | None) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topic_people (person,pending_menu) VALUES (?,?) "
                "ON CONFLICT(person) DO UPDATE SET pending_menu=excluded.pending_menu",
                (person_key(person), kind.value if kind else None),
            )

    # CR-2: the merchant outbox.

    def notice(self, person: MessageRecipient) -> str | None:
        """None, "sent" (Answer now / After this order offered) or "after" (they chose to wait)."""
        row = self._person(person)
        return row["notice"] if row else None

    def set_notice(self, person: MessageRecipient, notice: str | None) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topic_people (person,notice) VALUES (?,?) "
                "ON CONFLICT(person) DO UPDATE SET notice=excluded.notice",
                (person_key(person), notice),
            )

    def hold(self, held_reference: str, request: TextMessage, at: datetime) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO topic_held (held_reference,person,request,held_at) VALUES (?,?,?,?)",
                (
                    held_reference,
                    person_key(request.recipient),
                    request.model_dump_json(),
                    at.isoformat(),
                ),
            )

    def held(self, person: MessageRecipient) -> tuple[tuple[str, TextMessage], ...]:
        """Messages still waiting for this person, oldest first."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT held_reference,request FROM topic_held WHERE person=? "
                "AND released_reference IS NULL ORDER BY held_at, rowid",
                (person_key(person),),
            ).fetchall()
        return tuple(
            (row["held_reference"], TextMessage.model_validate_json(row["request"])) for row in rows
        )

    def all_held(self) -> tuple[tuple[str, datetime, str], ...]:
        """SV5: every coordination message still waiting, as (person, held at, text)."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT person,held_at,request FROM topic_held "
                "WHERE released_reference IS NULL ORDER BY held_at, rowid"
            ).fetchall()
        return tuple(
            (
                row["person"],
                datetime.fromisoformat(row["held_at"]),
                TextMessage.model_validate_json(row["request"]).text,
            )
            for row in rows
        )

    def mark_released(self, held_references, released_reference: str, at: datetime) -> None:
        with self.database.transaction(write=True) as con:
            con.executemany(
                "UPDATE topic_held SET released_reference=?, released_at=? "
                "WHERE held_reference=? AND released_reference IS NULL",
                [(released_reference, at.isoformat(), ref) for ref in held_references],
            )

    def held_in_release(self, released_reference: str) -> tuple[str, ...]:
        """The held messages one released message carried (to follow a reply to it)."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT held_reference FROM topic_held WHERE released_reference=? "
                "ORDER BY held_at, rowid",
                (released_reference,),
            ).fetchall()
        return tuple(row["held_reference"] for row in rows)

    def latest_saved(self, person: MessageRecipient) -> Topic | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT * FROM topics WHERE person=? AND state='saved' "
                "ORDER BY updated_at DESC LIMIT 1",
                (person_key(person),),
            ).fetchone()
        return _topic(row) if row else None

    # CR-3: drafts.

    def touch(self, topic_id: UUID, at: datetime) -> None:
        """The person did something on this topic: its idle and draft clocks restart."""
        with self.database.transaction(write=True) as con:
            con.execute(
                "UPDATE topics SET updated_at=? WHERE topic_id=?", (at.isoformat(), str(topic_id))
            )
            con.execute(
                "UPDATE topic_drafts SET last_change_at=?, reminded_at=NULL "
                "WHERE topic_id=? AND deleted_at IS NULL",
                (at.isoformat(), str(topic_id)),
            )

    def save_draft(self, topic_id: UUID, payload: str, at: datetime) -> None:
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT updated_at FROM topics WHERE topic_id=?", (str(topic_id),)
            ).fetchone()
            if row is None:
                raise MemoryConflict("draft topic is missing")
            changed_at = row["updated_at"]
            con.execute(
                "UPDATE topics SET state='saved', updated_at=? WHERE topic_id=?",
                (at.isoformat(), str(topic_id)),
            )
            con.execute(
                "INSERT INTO topic_drafts (topic_id,payload,saved_at,last_change_at) "
                "VALUES (?,?,?,?) ON CONFLICT(topic_id) DO UPDATE SET payload=excluded.payload, "
                "saved_at=excluded.saved_at, reminded_at=NULL",
                (str(topic_id), payload, at.isoformat(), changed_at),
            )
            con.execute("DELETE FROM topic_order_state WHERE topic_id=?", (str(topic_id),))

    def draft(self, topic_id: UUID):
        with self.database.transaction() as con:
            return con.execute(
                "SELECT * FROM topic_drafts WHERE topic_id=?", (str(topic_id),)
            ).fetchone()

    def saved_drafts(self, person: MessageRecipient) -> tuple[Topic, ...]:
        """Saved drafts still holding their data, newest change first."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT t.* FROM topics t JOIN topic_drafts d ON d.topic_id=t.topic_id "
                "WHERE t.person=? AND t.state='saved' AND d.deleted_at IS NULL "
                "ORDER BY d.last_change_at DESC",
                (person_key(person),),
            ).fetchall()
        return tuple(_topic(row) for row in rows)

    def reopen(self, topic_id: UUID, at: datetime) -> None:
        """Refused (MemoryConflict) if the person already has an active topic."""
        with self.database.transaction(write=True) as con:
            con.execute(
                "UPDATE topics SET state='active', updated_at=? WHERE topic_id=? AND state='saved'",
                (at.isoformat(), str(topic_id)),
            )

    def delete_draft(self, topic_id: UUID, at: datetime) -> None:
        """Remove the draft's data; only that a draft existed, and when, stays (CR7)."""
        with self.database.transaction(write=True) as con:
            con.execute(
                "UPDATE topic_drafts SET payload=NULL, deleted_at=? WHERE topic_id=?",
                (at.isoformat(), str(topic_id)),
            )
            con.execute(
                "UPDATE topics SET state='closed', updated_at=? WHERE topic_id=?",
                (at.isoformat(), str(topic_id)),
            )
            con.execute("DELETE FROM topic_order_state WHERE topic_id=?", (str(topic_id),))

    def save_order_state(self, topic_id: UUID, payload: str) -> None:
        """Checkpoint an active task without changing its label or retention clock. The
        table keeps its first name; since SV3 it holds any task's state (orders and pickups)."""
        with self.database.transaction(write=True) as con:
            row = con.execute(
                "SELECT state FROM topics WHERE topic_id=?", (str(topic_id),)
            ).fetchone()
            if row is None or row["state"] != "active":
                raise MemoryConflict("only an active task can be checkpointed")
            con.execute(
                "INSERT INTO topic_order_state (topic_id,payload) VALUES (?,?) "
                "ON CONFLICT(topic_id) DO UPDATE SET payload=excluded.payload",
                (str(topic_id), payload),
            )

    def order_state(self, topic_id: UUID) -> str | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT payload FROM topic_order_state WHERE topic_id=?", (str(topic_id),)
            ).fetchone()
        return row["payload"] if row else None

    def mark_reminded(self, topic_id: UUID, at: datetime) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "UPDATE topic_drafts SET reminded_at=? WHERE topic_id=?",
                (at.isoformat(), str(topic_id)),
            )

    def idle_active(self, before: datetime) -> tuple[Topic, ...]:
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM topics WHERE state='active' AND updated_at<?",
                (before.isoformat(),),
            ).fetchall()
        return tuple(_topic(row) for row in rows)

    def drafts_changed_before(self, before: datetime):
        """(topic, draft row) for live drafts last changed before `before`."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT t.*, d.reminded_at AS reminded_at FROM topics t "
                "JOIN topic_drafts d ON d.topic_id=t.topic_id "
                "WHERE t.state='saved' AND d.deleted_at IS NULL AND d.last_change_at<?",
                (before.isoformat(),),
            ).fetchall()
        return tuple((_topic(row), row["reminded_at"]) for row in rows)
