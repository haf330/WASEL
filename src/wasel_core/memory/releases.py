"""Releases (owner, 2026-11-22, release plan R3): each version let through the release gate,
kept unchanged with its gate verdict, who released it, when, any written reason, and the
version it replaced."""

import json
from uuid import uuid4

from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory


class SQLiteReleases:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def add(self, record: dict) -> dict:
        """Save one release: `fingerprint`, `released_at`, `released_by`, `overridden` and any
        other details (verdict, reason, the version replaced, commit, image)."""
        record = {"release_id": str(uuid4())} | record
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO releases (release_id,fingerprint,released_at,released_by,overridden,"
                "payload) VALUES (?,?,?,?,?,?)",
                (
                    record["release_id"],
                    record["fingerprint"],
                    record["released_at"],
                    record["released_by"],
                    int(bool(record["overridden"])),
                    json.dumps(record, ensure_ascii=False, default=str),
                ),
            )
        return record

    def latest(self, limit: int = 10) -> list[dict]:
        """The latest releases, newest first."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT payload FROM releases ORDER BY sequence DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._load(row["payload"]) for row in rows]

    def of(self, fingerprint: str) -> dict | None:
        """The latest release of this version, if it was ever released."""
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT payload FROM releases WHERE fingerprint=? ORDER BY sequence DESC LIMIT 1",
                (fingerprint,),
            ).fetchone()
        return self._load(row["payload"]) if row else None

    @staticmethod
    def _load(text: str) -> dict:
        try:
            return json.loads(text)
        except json.JSONDecodeError as error:
            raise InvalidMemory("stored release is malformed") from error
