"""Kept weekly weakness reports (owner, 2026-11-22): one per week, never edited, so weeks can
be compared later."""

import json

from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory


class SQLiteWeeklyReports:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def save(self, report: dict) -> None:
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO insights_weekly VALUES (?,?,?)",
                (
                    report["week"],
                    report["made_at"],
                    json.dumps(report, ensure_ascii=False, default=str),
                ),
            )

    def week(self, week: str) -> dict | None:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT payload FROM insights_weekly WHERE week=?", (week,)
            ).fetchone()
        return self._load(row["payload"]) if row else None

    def weeks(self, limit: int = 12) -> list[dict]:
        """The latest kept reports, newest week first."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT payload FROM insights_weekly ORDER BY week DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._load(row["payload"]) for row in rows]

    @staticmethod
    def _load(text: str) -> dict:
        try:
            return json.loads(text)
        except json.JSONDecodeError as error:
            raise InvalidMemory("stored weekly report is malformed") from error
