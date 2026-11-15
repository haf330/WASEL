"""SQLite topic memory (CR-1): each person's current topic and which topic our messages belong
to, so a restart continues where it stopped."""

from datetime import datetime
from uuid import UUID

from wasel_core.conversation.topics import Topic, TopicKind, TopicState, person_key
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

    def topic_for_message(self, provider_reference: str) -> Topic | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT t.* FROM topic_messages m JOIN topics t ON t.topic_id=m.topic_id "
                "WHERE m.provider_reference=?",
                (provider_reference,),
            ).fetchone()
        return _topic(row) if row else None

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
