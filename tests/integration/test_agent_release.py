"""AV2/AV3/AV6/AV7 (owner, 2026-11-25): release a numbered beta version with a tag, run
production from it and write the graders' results page. A scratch Git repository stands in for
the application's, so no test ever tags the real one. No model call."""

import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from test_evaluation_results import run_meta
from test_releases import tried

from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_runtime import agent_versions, releases
from wasel_runtime.agent import __main__ as cli
from wasel_runtime.agent import results


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, encoding="utf-8"
    ).stdout


@pytest.fixture
def lab(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Fixture Owner")
    (repo / "a.txt").write_text("one", encoding="utf-8")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-qm", "first")
    monkeypatch.setattr(agent_versions, "APP", repo)
    monkeypatch.delenv("WASEL_AGENT_VERSION", raising=False)
    path = tmp_path / "wasel.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    here = SimpleNamespace(
        version={
            "fingerprint": "fp-one",
            "commit": git(repo, "rev-parse", "--short", "HEAD").strip(),
            "changes": None,
        },
        database=SQLiteDatabase(path, dataset="synthetic"),
        clock=lambda: datetime.now(UTC),
    )
    monkeypatch.setattr(cli, "checkout", lambda _settings: here)
    return SimpleNamespace(repo=repo, here=here)


def save_run(here, fingerprint, passed=True):
    stories = releases.gate_stories()
    found = {name: [tried(passed)] for name in stories}
    SQLiteEvaluationResults(here.database).save_run(
        run_meta(stamp={"fingerprint": fingerprint}),
        [
            {"story": n, "tries": t, "pass_all": all(o["passed"] for o in t)}
            for n, t in found.items()
        ],
    )


def test_a_release_records_the_version_and_tags_the_commit(lab, capsys):
    with pytest.raises(SystemExit, match="gate does not pass"):
        cli.main(["release", "--note", "First points release"])
    save_run(lab.here, "fp-one")
    assert cli.main(["release", "--note", "First points release"]) == 0
    assert "Released agent 0.1 beta as agent-v0.1" in capsys.readouterr().out
    assert git(lab.repo, "tag", "-n1", "--list", "agent-v*").split() == [
        "agent-v0.1",
        "First",
        "points",
        "release",
    ]
    record = releases.production(lab.here.database)
    assert record["agent_version"] == "0.1" and record["note"] == "First points release"
    assert record["released_by"] == "Fixture Owner"
    assert agent_versions.label()["text"] == "0.1 beta (production)"


def test_a_release_needs_a_commit_a_later_number_and_a_note(lab):
    lab.here.version["changes"] = "abc"
    with pytest.raises(SystemExit, match="Commit first"):
        cli.main(["release", "--note", "Something changed"])
    lab.here.version["changes"] = None
    with pytest.raises(SystemExit, match="at least 10"):
        cli.main(["release", "--note", "x"])
    save_run(lab.here, "fp-one")
    cli.main(["release", "--note", "First points release", "--version", "0.2"])
    lab.here.version["fingerprint"] = "fp-two"
    with pytest.raises(SystemExit, match="not after the latest release 0.2"):
        cli.main(["release", "--note", "Another change", "--version", "0.2"])


def test_releasing_anyway_needs_a_reason_and_is_recorded(lab):
    with pytest.raises(SystemExit, match="write why"):
        cli.main(["release", "--note", "Urgent wording fix", "--anyway", "short"])
    cli.main(["release", "--note", "Urgent wording fix", "--anyway", "Demo for the graders today"])
    record = releases.production(lab.here.database)
    assert record["overridden"] and record["verdict"]["state"] == "not tested"


def test_production_runs_the_latest_tag_from_its_own_checkout(lab, capsys):
    with pytest.raises(SystemExit, match="No agent version is released yet"):
        cli.main(["production", "--dry-run"])
    save_run(lab.here, "fp-one")
    cli.main(["release", "--note", "First points release"])
    assert cli.main(["production", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "agent 0.1 from agent-v0.1" in out
    assert str(lab.repo / "data/production/agent-v0.1/examples/demo.toml") in out
    with pytest.raises(SystemExit, match="Agent 0.9 is not released"):
        cli.main(["production", "--version", "0.9", "--dry-run"])


def test_the_results_page_describes_production(lab, tmp_path):
    with pytest.raises(SystemExit, match="Nothing is released yet"):
        results.page(lab.here)
    save_run(lab.here, "fp-one")
    cli.main(["release", "--note", "First points release"])
    output = tmp_path / "agent-results.md"
    assert results.write(lab.here, output) == 0
    text = output.read_text(encoding="utf-8")
    total = len(releases.gate_stories())
    assert "**Agent version:** 0.1 beta" in text and "First points release" in text
    assert f"**Stories passing:** {total} of {total}" in text
    assert "| 0.1 beta |" in text
