"""Saved scorecard runs in the app database (2026-11-21): save, read back, upgrade, backup."""

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from test_evaluation_scorecard import SIMULATOR, People, report_models, report_only_story

from wasel_core.memory.database import SCHEMA_VERSION, SQLiteDatabase
from wasel_core.memory.errors import MemoryConflict, MemoryNotFound
from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_runtime.backup import sqlite_backup
from wasel_runtime.evaluation import __main__ as command
from wasel_runtime.evaluation import grader as wording
from wasel_runtime.evaluation import runner
from wasel_runtime.geography.settings import load_geo_settings

APP = Path(__file__).resolve().parents[2]


def store_at(path: Path) -> SQLiteEvaluationResults:
    SQLiteDatabase.initialize(path, dataset="synthetic")
    return SQLiteEvaluationResults(SQLiteDatabase(path, dataset="synthetic"))


def played_run(tmp_path, *, graded: bool):
    """One offline try of a report story, optionally graded by a fake grader."""
    story = report_only_story()
    people = People({"Parcel holder": "It rang, nobody answered.", "Merchant": "Nights."})
    models = report_models()
    results = asyncio.run(
        runner.run(
            [story],
            1,
            tmp_path / "run",
            factory=models.factory,
            people_for=lambda folder: people,
            base_settings=SIMULATOR,
        )
    )
    if not graded:
        return story, results, None

    async def fake_model(system, user):
        grade = {m: {"reason": "No listed fault applies.", "fault": "none"} for m in wording.MARKS}
        if json.loads(user)["recipient"] == "Branch Manager":
            grade["clear_and_polite"] = {"reason": '"the manager" to the manager.', "fault": "C2"}
        return grade, Decimal("0.01"), {"prompt_tokens": 10, "completion_tokens": 5}

    settings = load_geo_settings(
        runner.settings_copy(APP / "examples/scorecard-grader.toml", tmp_path, "grader.toml")
    )
    summary = asyncio.run(
        runner.grade(results, [story], wording.WordingGrader(settings, model_fn=fake_model))
    )
    return story, results, summary


def run_meta(**changes):
    return {
        "run_id": str(uuid4()),
        "started_at": "2026-11-21T20:00:00+00:00",
        "finished_at": datetime.now(UTC).isoformat(),
        "story_set": "quick",
        "tries": 1,
        "stamp": {"commit": "abc1234", "prompt_version": "coordination-investigation:x"},
        "output": "data/evaluation/x",
    } | changes


def test_a_graded_run_is_saved_and_read_back_with_the_same_results(tmp_path):
    story, results, summary = played_run(tmp_path, graded=True)
    store = store_at(tmp_path / "wasel.sqlite3")
    run_id = store.save_run(run_meta(), results, summary)

    (line,) = store.runs()
    assert line["run_id"] == run_id and line["graded"] and line["stories_total"] == 1
    assert line["stamp"]["commit"] == "abc1234" and line["wording"]["model"]
    saved = store.run(run_id)
    (one,) = saved["stories"]
    # One definition of a story's result: the same numbers as the runner's report.
    for key in ("pass_all", "pass_any", "consistency", "failed_checks", "questions", "usd"):
        assert one[key] == results[0][key], key
    assert one["wording"] == results[0]["wording"]
    assert one["wording"]["faults"] == {"C2": 1}
    assert len(one["messages"]) == summary["messages_graded"]
    assert one["tries_detail"][0]["summary"]["transcript"]  # the run page can show the messages
    assert one["speed"] == results[0]["speed"]  # speed read back means the same as in the run
    total = sum(
        Decimal(t["summary"]["agent_usd"]) + Decimal(t["summary"]["people_usd"])
        for t in results[0]["tries"]
    ) + Decimal(summary["total_usd"])
    assert Decimal(line["total_usd"]) == total.quantize(Decimal("0.000001"))


def test_an_ungraded_run_has_no_wording_and_saved_runs_are_never_edited(tmp_path):
    _, results, _ = played_run(tmp_path, graded=False)
    store = store_at(tmp_path / "wasel.sqlite3")
    run_id = store.save_run(run_meta(), results)
    assert store.run(run_id)["stories"][0]["wording"] is None
    with pytest.raises(MemoryConflict), store.database.transaction(write=True) as con:
        con.execute("UPDATE evaluation_runs SET story_set='all' WHERE run_id=?", (run_id,))
    with pytest.raises(MemoryConflict):
        store.save_run(run_meta(run_id=run_id), results)  # one save per run
    with pytest.raises(MemoryNotFound):
        store.run(str(uuid4()))
    later = store.save_run(run_meta(finished_at="2099-01-01T00:00:00+00:00"), results)
    assert [r["run_id"] for r in store.runs()] == [later, run_id]  # newest first


def test_a_graded_message_must_belong_to_a_saved_try(tmp_path):
    _, results, summary = played_run(tmp_path, graded=True)
    summary["results"][0]["try"] = 7
    store = store_at(tmp_path / "wasel.sqlite3")
    with pytest.raises(ValueError, match="matches no saved try"):
        store.save_run(run_meta(), results, summary)
    assert store.runs() == []  # nothing half-saved


def test_upgrade_adds_the_tables_without_touching_other_data(tmp_path):
    path = tmp_path / "old.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=29)
    con = sqlite3.connect(path)
    con.execute("INSERT INTO seen_messages VALUES ('kept', '2026-11-21T00:00:00+00:00')")
    con.commit()
    con.close()
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    con = sqlite3.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert con.execute("SELECT identity FROM seen_messages").fetchall() == [("kept",)]
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert {"evaluation_runs", "evaluation_tries", "evaluation_messages"} <= tables
    _, results, _ = played_run(tmp_path, graded=False)
    store = SQLiteEvaluationResults(SQLiteDatabase(path, dataset="synthetic"))
    assert store.runs() == [] and store.save_run(run_meta(), results)


def test_a_backup_keeps_saved_runs(tmp_path):
    _, results, _ = played_run(tmp_path, graded=False)
    store = store_at(tmp_path / "wasel.sqlite3")
    run_id = store.save_run(run_meta(), results)
    sqlite_backup(tmp_path / "wasel.sqlite3", tmp_path / "backup.sqlite3")
    copy = SQLiteEvaluationResults(SQLiteDatabase(tmp_path / "backup.sqlite3", dataset="synthetic"))
    assert copy.run(run_id)["stories"][0]["pass_all"] == results[0]["pass_all"]


def test_a_run_stops_before_any_paid_call_when_results_cannot_be_saved(tmp_path, monkeypatch):
    import shutil

    shutil.copytree(APP / "examples", tmp_path / "examples")  # data goes to tmp_path/data
    settings = tmp_path / "examples/demo.toml"  # the default for both (AV1)
    monkeypatch.setattr(
        command, "_credentials", lambda *_: pytest.fail("credentials loaded before the check")
    )
    with pytest.raises(SystemExit, match="Cannot save results.*does not exist|Cannot save results"):
        command.main(
            ["run", "--stories", "quick", "--live"]
            + ["--settings", str(settings), "--simulator-settings", str(settings)]
        )
    assert not (tmp_path / "data/demo/wasel.sqlite3").exists()  # never created by the check


def test_a_run_records_what_produced_it():
    found = command.stamp(
        APP / "examples/coordination-decision.toml", APP / "examples/scorecard-grader.toml"
    )
    assert found["prompt_version"].startswith("coordination-investigation:")
    assert found["agent_model"]["model"] and found["grader_model"]["model"]
    assert command.stamp(APP / "examples/coordination-decision.toml", None)["grader_model"] is None


def test_a_run_records_the_coordination_design_it_played(tmp_path):
    """Owner, 2026-11-22: the stamp says whether the stories played "notes" or "points"."""
    import shutil

    shutil.copytree(APP / "examples", tmp_path / "examples")
    base = (tmp_path / "examples/simulator.toml").read_text(encoding="utf-8")
    for memory in ("notes", "points"):
        settings = tmp_path / f"examples/{memory}.toml"
        settings.write_text(f'coordination_memory = "{memory}"\n' + base, encoding="utf-8")
        found = command.stamp(APP / "examples/coordination-decision.toml", None, settings)
        assert found["coordination_memory"] == memory and found["fingerprint"]
