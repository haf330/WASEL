"""Ratings (owner, 2026-11-22, rating plan T5): marks on agent messages and ticks on cases, by
people (a typed name) or by the grader (`grader:<rubric version>`). Each is kept unchanged; rating
again adds a record, and only each rater's latest one on a subject counts."""

import json
from uuid import uuid4

from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory


class SQLiteRatings:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def add(self, *, kind: str, subject: str, source: str, rater: str, at: str, payload: dict):
        record = {"rating_id": str(uuid4()), "kind": kind, "subject": subject, "source": source,
                  "rater": rater, "at": at} | payload  # fmt: skip
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO ratings (rating_id,kind,subject,source,rater,at,payload) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    record["rating_id"],
                    kind,
                    subject,
                    source,
                    rater,
                    at,
                    json.dumps(record, ensure_ascii=False, default=str),
                ),
            )
        return record

    def latest(self, kind: str, *, subject: str | None = None, source: str | None = None):
        """Each rater's latest rating per subject, oldest subject first."""
        query = (
            "SELECT payload FROM ratings r WHERE kind=? AND sequence=(SELECT MAX(sequence) FROM "
            "ratings x WHERE x.kind=r.kind AND x.subject=r.subject AND x.rater=r.rater)"
        )
        args: list = [kind]
        if subject is not None:
            query += " AND subject=?"
            args.append(subject)
        if source is not None:
            query += " AND source=?"
            args.append(source)
        with self.database.transaction() as con:
            rows = con.execute(query + " ORDER BY sequence", args).fetchall()
        return [self._load(row["payload"]) for row in rows]

    def rated_subjects(self, kind: str) -> set[str]:
        """Subjects with at least one rating by a person (not the grader)."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT DISTINCT subject FROM ratings WHERE kind=? AND rater NOT LIKE 'grader:%'",
                (kind,),
            ).fetchall()
        return {row["subject"] for row in rows}

    @staticmethod
    def _load(text: str) -> dict:
        try:
            return json.loads(text)
        except json.JSONDecodeError as error:
            raise InvalidMemory("stored rating is malformed") from error
