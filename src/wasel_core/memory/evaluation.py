"""Saved scorecard runs (owner, 2026-11-21): test runs on invented stories, never real cases.

A run is saved once, when it ends, and never edited. Story results are not stored: they are
worked out from the saved tries with `wasel_core.evaluation.scoring`, the same definition the
runner uses, so the dashboard and the run report cannot disagree.
"""

import json
import re
from uuid import UUID

from wasel_core.evaluation import scoring
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory, MemoryNotFound

MESSAGE_NUMBER = re.compile(r"/m(\d+)$")


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise InvalidMemory("stored evaluation record is malformed") from error


class SQLiteEvaluationResults:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def save_run(self, run: dict, results: list[dict], wording: dict | None = None) -> str:
        """Save a finished run: `run` holds `run_id`, `started_at`, `finished_at`, `story_set`,
        `tries` and the version `stamp`; `results` are the runner's story results with their
        tries; `wording` the grader's summary when the run was graded."""
        run_id = str(UUID(str(run["run_id"])))
        if run["tries"] < 1:
            raise ValueError("a run has at least one try per story")
        tries = [
            (result["story"], number, one)
            for result in results
            for number, one in enumerate(result["tries"], start=1)
        ]
        known = {(story, number) for story, number, _ in tries}
        messages = []
        for graded in (wording or {}).get("results", []):
            found = MESSAGE_NUMBER.search(str(graded.get("id", "")))
            key = (graded.get("story"), graded.get("try"))
            if found is None or key not in known:
                raise ValueError(f"graded message {graded.get('id')!r} matches no saved try")
            messages.append((*key, int(found.group(1)), graded))
        total = sum(
            float(one["summary"]["agent_usd"]) + float(one["summary"]["people_usd"])
            for _, _, one in tries
        ) + float((wording or {}).get("total_usd", 0))
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO evaluation_runs VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    run["finished_at"],
                    run["story_set"],
                    run["tries"],
                    len(results),
                    sum(bool(r["pass_all"]) for r in results),
                    int(wording is not None),
                    f"{total:.6f}",
                    _dumps(
                        {
                            "started_at": run.get("started_at"),
                            "stamp": run.get("stamp", {}),
                            "output": run.get("output"),
                            "wording": {
                                key: wording[key]
                                for key in (
                                    "rubric_version",
                                    "model",
                                    "messages_graded",
                                    "all_four_passed",
                                    "errors",
                                    "total_usd",
                                )
                            }
                            if wording
                            else None,
                        }
                    ),
                ),
            )
            con.executemany(
                "INSERT INTO evaluation_tries VALUES (?,?,?,?,?)",
                [
                    (
                        run_id,
                        story,
                        number,
                        int(bool(one["passed"])),
                        _dumps({"checks": one["checks"], "summary": one["summary"]}),
                    )
                    for story, number, one in tries
                ],
            )
            con.executemany(
                "INSERT INTO evaluation_messages VALUES (?,?,?,?,?,?)",
                [
                    (
                        run_id,
                        story,
                        number,
                        message_number,
                        None if graded.get("marks") is None else int(bool(graded["all_passed"])),
                        _dumps(graded),
                    )
                    for story, number, message_number, graded in messages
                ],
            )
        return run_id

    def runs(self, limit: int = 10) -> list[dict]:
        """The latest saved runs, newest first, one line each."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM evaluation_runs ORDER BY finished_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._run_row(row) for row in rows]

    def runs_of(self, fingerprint: str) -> list[dict]:
        """Every saved run of one version (its stamp's fingerprint), newest first, however many
        runs of other versions were saved since."""
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM evaluation_runs WHERE "
                "json_extract(payload,'$.stamp.fingerprint')=? ORDER BY finished_at DESC",
                (fingerprint,),
            ).fetchall()
        return [self._run_row(row) for row in rows]

    def run(self, run_id: str) -> dict:
        """One run with each story's result, tries and graded messages."""
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT * FROM evaluation_runs WHERE run_id=?", (str(run_id),)
            ).fetchone()
            if row is None:
                raise MemoryNotFound("no such evaluation run")
            tries = con.execute(
                "SELECT * FROM evaluation_tries WHERE run_id=? ORDER BY rowid", (str(run_id),)
            ).fetchall()
            messages = con.execute(
                "SELECT * FROM evaluation_messages WHERE run_id=? "
                "ORDER BY story, try_number, message_number",
                (str(run_id),),
            ).fetchall()
        stories: dict[str, dict] = {}
        for one in tries:
            payload = _loads(one["payload"])
            story = stories.setdefault(one["story"], {"tries": [], "messages": []})
            story["tries"].append(
                {"number": one["try_number"], "passed": bool(one["passed"])} | payload
            )
        for message in messages:
            stories[message["story"]]["messages"].append(
                {"try": message["try_number"], "number": message["message_number"]}
                | _loads(message["payload"])
            )
        graded = bool(row["graded"])
        return self._run_row(row) | {
            "stories": [
                scoring.story_result(name, story["tries"])
                | {
                    "tries_detail": story["tries"],
                    "messages": story["messages"],
                    "wording": scoring.wording_result(story["messages"]) if graded else None,
                }
                for name, story in stories.items()
            ]
        }

    @staticmethod
    def _run_row(row) -> dict:
        payload = _loads(row["payload"])
        return {
            "run_id": row["run_id"],
            "finished_at": row["finished_at"],
            "story_set": row["story_set"],
            "tries": row["tries"],
            "stories_total": row["stories"],
            "passed_every_try": row["passed_every_try"],
            "graded": bool(row["graded"]),
            "total_usd": row["total_usd"],
        } | payload
