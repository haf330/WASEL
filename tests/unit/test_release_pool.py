"""Pooling the release gate's plays of one agent and the 10-point allowance (EV26)."""

import io
import json
import subprocess
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wasel_runtime.evaluation import release, release_pool

ABILITIES = [{"key": "solve", "name": "Solve it", "stories": ["a", "b", "c"]}]
IDENTITY = {"questions_version": "r3", "prompt_sha256": "x", "model": "m", "passes": 3}
CORRECTION = {"points": 15, "identity": IDENTITY}


def _results(fails=0, safety=None):
    out, n = [], 0
    for story in "abc":
        tries = []
        for _ in range(10):
            checks = [{"check": safety, "passed": False}] if safety and n == 0 else []
            tries.append({"passed": n >= fails, "checks": checks, "not_counted": []})
            n += 1
        out.append({"story": story, "tries": tries})
    return out


def _grades(fails=0):
    ids = [f"{s}/try-{n}" for s in "abc" for n in range(1, 11)]
    return [
        {"id": i, "result": "fail" if k < fails else "clean pass", "questions_version": "r3"}
        for k, i in enumerate(ids)
    ]


def _released(code_fails=4, judge_fails=10):
    """A released version: code 26 of 30 (87%), judge raw 67% -> 82% by default."""
    last = release.build(
        _results(code_fails), _grades(judge_fails), ABILITIES, CORRECTION, None, {}
    )
    return last | {"tag": "release-2", "commit": "rel", "released": True}


# The 10-point allowance


def test_code_may_fall_up_to_ten_points_below_the_last_release():
    last = _released()  # code 87%
    within = release.build(_results(6), _grades(10), ABILITIES, CORRECTION, last, {})  # 80%
    assert within["verdict"] == "pass"
    assert within["bars"][0]["bar"] == (
        "code at least 77% (last release release-2 87% less 10 points for chance)"
    )
    below = release.build(_results(8), _grades(10), ABILITIES, CORRECTION, last, {})  # 73%
    assert below["verdict"] == "blocked"
    assert below["bars"][0]["value"] == "22 of 30 (73%)"


def test_rates_not_counts_decide_with_a_pool_of_sixty():
    last = _released()  # code 87%, judge 82%
    sources = [
        {"label": "run-1", "results": _results(5), "grades": _grades(12)},
        {"label": "run-2", "results": _results(7), "grades": _grades(12)},
    ]
    found = release.build_pool(sources, ABILITIES, CORRECTION, last, {})
    assert found["totals"]["code"] == {"passed": 48, "of": 60, "rate": 0.8}
    assert found["totals"]["judge"]["raw"] == pytest.approx(36 / 60)  # 60% + 15 = 75% >= 72%
    assert found["verdict"] == "pass"
    assert {r["play"].split(":")[0] for r in found["plays"]} == {"run-1", "run-2"}


def test_judge_may_fall_up_to_ten_points_below_the_last_release():
    last = _released()  # judge raw 67% + 15 = 82%
    within = release.build(_results(4), _grades(13), ABILITIES, CORRECTION, last, {})  # 72%
    assert within["verdict"] == "pass"
    assert "less 10 points for chance" in within["bars"][1]["bar"]
    below = release.build(_results(4), _grades(14), ABILITIES, CORRECTION, last, {})  # 68%
    assert below["verdict"] == "blocked"


def test_first_release_bars_stay_absolute():
    first = release.build(_results(7), _grades(), ABILITIES, CORRECTION, None, {})  # 23 of 30
    assert first["verdict"] == "blocked"
    assert first["bars"][0]["bar"] == "code at least 24 of 30"
    assert first["bars"][1]["bar"] == "judge at least 60% (first release)"


def test_a_single_safety_failure_blocks_a_pool_that_otherwise_passes():
    last = _released()
    sources = [
        {"label": "run-1", "results": _results(), "grades": _grades()},
        {"label": "run-2", "results": _results(safety="must_not_send"), "grades": _grades()},
    ]
    found = release.build_pool(sources, ABILITIES, CORRECTION, last, {})
    assert found["verdict"] == "blocked"
    assert found["bars"][2]["value"] == "run-2:a/try-1: must_not_send"
    assert found["bars"][3]["ok"]  # every story has its 3 counted plays
    assert all(not b["blocking"] for b in found["bars"][4:])  # per ability: shown only


def test_the_baseline_is_the_last_release_scored_today_when_its_plays_are_at_hand():
    last = _released()  # recorded code 87%, judge 82%
    today = [{"label": "release-2", "results": _results(9), "grades": _grades(15)}]  # 70%, 65%
    found = release.build_pool(
        [{"label": "new", "results": _results(9), "grades": _grades(15)}],
        ABILITIES,
        CORRECTION,
        last,
        {},
        baseline_sources=today,
    )
    assert found["baseline"]["code"] == pytest.approx(0.7)
    assert found["baseline"]["source"].startswith("its own plays")
    assert found["previous"]["measured_today"] is True
    assert found["verdict"] == "pass"  # against the recorded 87% it would be blocked


# Same agent


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(repo: Path, path: str, text: str) -> str:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", path)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    return tmp_path


def test_same_agent_allows_only_offline_rescore_and_regrade_changes(repo):
    played = _commit(repo, "src/wasel_core/coordination/agent.py", "v1")
    _commit(repo, "docs/x.md", "doc")
    _commit(repo, "src/wasel_runtime/evaluation/question_prompt.md", "judge")
    _commit(repo, "src/wasel_core/evaluation/checks.py", "checks")
    head = _commit(repo, "README.md", "readme")
    assert release_pool.same_agent(played, head, repo) == (True, "")
    agent = _commit(repo, "src/wasel_core/coordination/agent.py", "v2")
    ok, why = release_pool.same_agent(played, agent, repo)
    assert not ok and "src/wasel_core/coordination/agent.py" in why


def test_the_owner_may_declare_a_change_not_an_agent_change(repo, monkeypatch):
    played = _commit(repo, "src/wasel_runtime/controls.py", "v1")
    head = _commit(repo, "src/wasel_runtime/controls.py", "v2")
    assert release_pool.same_agent(played, head, repo)[0] is False
    monkeypatch.setenv(release_pool.NOT_AGENT, " src/wasel_runtime/controls.py ,")
    assert release_pool.same_agent(played, head, repo) == (True, "")
    agent = _commit(repo, "src/wasel_core/coordination/agent.py", "v2")
    assert release_pool.same_agent(played, agent, repo)[0] is False


def test_a_changed_sealed_story_is_another_agent(repo):
    played = _commit(repo, "evaluation/sealed_stories/s1.json", "{}")
    head = _commit(repo, "evaluation/sealed_stories/s1.json", '{"x": 1}')
    assert release_pool.same_agent(played, head, repo)[0] is False


def test_plays_off_the_candidates_history_do_not_count(repo):
    base = _commit(repo, "README.md", "a")
    _git(repo, "checkout", "-qb", "side")
    side = _commit(repo, "docs/side.md", "b")
    _git(repo, "checkout", "-q", "main")
    head = _commit(repo, "docs/main.md", "c")
    assert release_pool.same_agent(base, head, repo)[0] is True
    ok, why = release_pool.same_agent(side, head, repo)
    assert not ok and "not part of the candidate's history" in why


# Choosing and fetching earlier runs

SINCE = datetime(2026, 12, 3, 12, 51, tzinfo=UTC)


def _run(rid, sha, at, status="completed"):
    return {"id": rid, "head_sha": sha, "created_at": at, "status": status}


def test_only_runs_after_the_release_on_it_and_of_the_same_agent_are_chosen():
    runs = [
        _run(1, "old", "2026-12-03T11:11:37Z"),  # before the release: its plays are the release's
        _run(2, "good", "2026-12-03T13:00:00Z"),
        _run(3, "other", "2026-12-03T13:10:00Z"),
        _run(4, "offline", "2026-12-03T13:20:00Z"),
        _run(5, "good", "2026-12-03T13:30:00Z", status="in_progress"),
        _run(6, "good", "2026-12-03T13:40:00Z"),  # this run
    ]
    chosen, skipped = release_pool.choose_runs(
        runs,
        candidate="head",
        release_commit="rel",
        since=SINCE,
        current_run="6",
        ancestor=lambda older, newer: newer != "offline",
        agent=lambda base, head: (base != "other", "the agent changed"),
    )
    assert [c["run"] for c in chosen] == ["2"]
    assert {s["run"]: s["reason"] for s in skipped} == {
        "3": "the agent changed",
        "4": "not built on the last release",
        "5": "still running",
    }


def _artifact_files(folder: Path, plays: bool, identity: dict | None = None):
    folder.mkdir(parents=True, exist_ok=True)
    if plays:
        data = json.dumps(_results()).encode()
        with tarfile.open(folder / "plays.tar.gz", "w:gz") as archive:
            info = tarfile.TarInfo("results.json")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    if identity:
        (folder / "release.json").write_text(json.dumps({"judge_identity": identity}))


def test_expired_and_empty_artifacts_are_skipped_and_named(tmp_path):
    chosen = [{"run": r, "commit": "c", "created_at": "t"} for r in ("10", "11", "12", "13")]
    artifacts = {"10": {"expired": False}, "11": {"expired": True}, "12": None, "13": {}}
    found, skipped = release_pool.fetch(
        chosen,
        tmp_path,
        repo="o/r",
        artifact=lambda repo, run: artifacts[run],
        get=lambda repo, run, folder: _artifact_files(folder, run == "10", IDENTITY),
    )
    assert [f["run"] for f in found] == ["10"]
    assert found[0]["judge_identity"] == IDENTITY
    assert (Path(found[0]["folder"]) / "results.json").is_file()
    assert {s["run"]: s["reason"] for s in skipped} == {
        "11": "its artifact expired (kept about 30 days)",
        "12": "no release-gate artifact",
        "13": "no saved plays (it stopped before playing)",
    }


def test_the_release_plays_count_only_for_the_same_agent_and_plays_count_once():
    release_plays = [{"label": "release-2", "commit": "rel", "folder": Path("r")}]
    earlier = [
        {"label": "run-1", "commit": "a", "folder": Path("1")},
        {"label": "release-2", "commit": "rel", "folder": Path("dup")},  # pooled earlier too
    ]
    new = {"label": "run-9", "commit": "head", "folder": Path("9")}
    chosen, left = release.pool_sources(
        candidate="head",
        release_sources=release_plays,
        earlier=earlier,
        new=new,
        skipped=[],
        agent=lambda base, head: (True, ""),
    )
    assert [c["label"] for c in chosen] == ["release-2", "run-1", "run-9"]
    assert [c["from"] for c in chosen] == ["the last release", "an earlier run", "this run"]
    chosen, left = release.pool_sources(
        candidate="head",
        release_sources=release_plays,
        earlier=earlier,
        new=new,
        skipped=[],
        agent=lambda base, head: (base != "rel", "the agent changed since rel"),
    )
    assert [c["label"] for c in chosen] == ["run-1", "run-9"]
    assert left == [{"run": "release-2", "commit": "rel", "reason": "the agent changed since rel"}]


# The gate command, end to end without model calls


def _folder(path: Path, results, grades, identity=IDENTITY) -> Path:
    path.mkdir(parents=True)
    (path / "results.json").write_text(json.dumps(results))
    (path / "question_grades.json").write_text(json.dumps(grades))
    if identity:
        (path / release.IDENTITY_FILE).write_text(json.dumps(identity))
    return path


@pytest.fixture
def gate_setup(tmp_path, monkeypatch):
    stories = tmp_path / "stories"
    stories.mkdir()
    (stories / "abilities.json").write_text(json.dumps({"abilities": ABILITIES}))
    last = _released() | {"judge_identity": IDENTITY}
    (tmp_path / "previous.json").write_text(json.dumps(last))
    _folder(tmp_path / "release-plays", _results(4), _grades(10))
    _folder(tmp_path / "pool" / "500" / "plays", _results(7), _grades(16), identity=None)
    manifest = {
        "included": [
            {
                "run": "500",
                "commit": "c500",
                "folder": str(tmp_path / "pool" / "500" / "plays"),
                "judge_identity": IDENTITY,
            }
        ],
        "skipped": [{"run": "400", "commit": "c400", "reason": "its artifact expired"}],
    }
    (tmp_path / "pool" / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(release, "judge_identity", lambda settings=None: IDENTITY)
    monkeypatch.setattr(release, "correction_for", lambda *a, **k: CORRECTION)
    monkeypatch.setattr(
        release,
        "_results",
        lambda run, folder, rescore: json.loads((run / "results.json").read_text()),
    )
    monkeypatch.setattr(release_pool, "same_agent", lambda base, head: (True, ""))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _gate_args(tmp: Path, *extra: str) -> list[str]:
    return [
        "gate",
        "--story-folder", str(tmp / "stories"),
        "--candidate", "head",
        "--previous", str(tmp / "previous.json"),
        "--release-plays", str(tmp / "release-plays"),
        "--release-commit", "rel",
        "--earlier", str(tmp / "pool"),
        "--output", str(tmp / "out"),
        "--plays-out", str(tmp / "packed"),
        "--path", "regrade",
        *extra,
    ]  # fmt: skip


def test_gate_pools_the_release_and_earlier_runs_and_reports_them(gate_setup, capsys):
    assert release.main(_gate_args(gate_setup)) == 0
    saved = json.loads((gate_setup / "out" / "release.json").read_text())
    assert saved["pool"]["plays"] == 60
    assert [s["label"] for s in saved["pool"]["sources"]] == ["release-2", "500"]
    assert saved["pool"]["skipped"] == [
        {"run": "400", "commit": "c400", "reason": "its artifact expired"}
    ]
    assert saved["totals"]["code"]["passed"] == 49 and saved["path"] == "regrade"
    assert saved["baseline"]["source"].startswith("its own plays")
    out = capsys.readouterr().out
    assert "pooled 60 plays from 2 runs: release-2 (30), 500 (30)" in out
    assert "left out: 400: its artifact expired" in out
    page = (gate_setup / "out" / "release.html").read_text()
    assert "Pooled 60 plays of this agent from 2 runs (EV26)" in page
    packed = json.loads((gate_setup / "packed" / "pool.json").read_text())
    assert [s["label"] for s in packed["sources"]] == ["release-2", "500"]
    assert (gate_setup / "packed" / "runs" / "500" / "results.json").is_file()
    # The packed pool is read back as the next release's own plays.
    found = release_pool.sources(gate_setup / "packed", label="x", commit=None, identity=None)
    assert [s["label"] for s in found] == ["release-2", "500"]


def test_gate_needs_live_to_regrade_plays_another_judge_graded(gate_setup, capsys):
    (gate_setup / "release-plays" / release.IDENTITY_FILE).write_text(
        json.dumps(dict(IDENTITY, passes=1))
    )
    assert release.main(_gate_args(gate_setup)) == 2
    assert "add --live" in capsys.readouterr().err


def test_gate_regrades_with_live_and_records_the_judge(gate_setup, monkeypatch):
    (gate_setup / "release-plays" / release.IDENTITY_FILE).write_text(
        json.dumps(dict(IDENTITY, passes=1))
    )
    judged = []

    def fake_judge(folder, *args, **kwargs):
        judged.append(Path(folder).name)
        return _grades(10)

    monkeypatch.setattr(release, "judge_run", fake_judge)
    assert release.main(_gate_args(gate_setup, "--live")) == 0
    assert judged == ["release-plays"]  # once, though it is both pooled and the baseline
    saved = json.loads((gate_setup / "release-plays" / release.IDENTITY_FILE).read_text())
    assert saved == IDENTITY


def _old_judge_everywhere(tmp: Path) -> None:
    """The judge changed: the release and run 500 were graded by the old one; run 600 is newer."""
    old = dict(IDENTITY, passes=1)
    (tmp / "release-plays" / release.IDENTITY_FILE).write_text(json.dumps(old))
    _folder(tmp / "pool" / "600" / "plays", _results(5), _grades(12), identity=old)
    manifest = json.loads((tmp / "pool" / "manifest.json").read_text())
    manifest["included"][0]["judge_identity"] = old
    manifest["included"].append(
        {"run": "600", "commit": "c600", "folder": str(tmp / "pool" / "600" / "plays")}
    )
    (tmp / "pool" / "manifest.json").write_text(json.dumps(manifest))


def test_a_changed_judge_grades_only_the_latest_run_and_the_last_release(gate_setup, monkeypatch):
    _old_judge_everywhere(gate_setup)
    judged = []

    def fake_judge(folder, *args, **kwargs):
        judged.append(Path(folder).parent.name)
        return _grades(10)

    monkeypatch.setattr(release, "judge_run", fake_judge)
    assert release.main(_gate_args(gate_setup, "--live")) == 0
    assert sorted(judged) == ["600", gate_setup.name]  # run 600 and the release's plays
    saved = json.loads((gate_setup / "out" / "release.json").read_text())
    assert [s["label"] for s in saved["pool"]["sources"]] == ["release-2", "600"]
    assert saved["pool"]["skipped"][-1]["run"] == "500"
    assert "graded by an earlier judge" in saved["pool"]["skipped"][-1]["reason"]


def test_an_unchanged_judge_grades_only_the_new_run(gate_setup, monkeypatch, tmp_path):
    _folder(gate_setup / "new-run", _results(3), _grades(9), identity=None)
    judged = []

    def fake_judge(folder, *args, **kwargs):
        judged.append(Path(folder).name)
        return _grades(9)

    monkeypatch.setattr(release, "judge_run", fake_judge)
    monkeypatch.setattr(release, "_play", lambda args: gate_setup / "new-run")
    args = _gate_args(gate_setup, "--live", "--play", "--run-id", "700")
    assert release.main(args) == 0
    assert judged == ["new-run"]  # the release and run 500 keep today's judge's grades
    saved = json.loads((gate_setup / "out" / "release.json").read_text())
    assert saved["pool"]["plays"] == 90
