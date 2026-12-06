"""Which release path a candidate needs: the cheapest that still covers every changed file."""

import subprocess
from types import SimpleNamespace

import pytest

from wasel_runtime.evaluation import release_path
from wasel_runtime.evaluation.release_path import choose, path_of


@pytest.mark.parametrize(
    ("file", "path"),
    [
        ("README.md", "offline"),
        ("docs/hosting.md", "offline"),
        ("tests/unit/test_x.py", "offline"),
        ("src/wasel_runtime/operations_page.py", "offline"),
        ("src/wasel_runtime/static/icons/a.svg", "offline"),
        ("src/wasel_core/intake/turn.py", "offline"),
        ("src/wasel_core/geography/tool_loop.py", "offline"),
        ("deploy/azure/compose.yml", "offline"),
        (".github/workflows/release.yml", "offline"),
        ("src/wasel_runtime/evaluation/stories/d5-x.json", "offline"),
        ("evaluation/replay/evaluation-2/results.json", "offline"),
        ("evaluation/traces/case-agent-x/spans.jsonl", "offline"),
        ("src/wasel_core/evaluation/checks.py", "rescore"),
        ("src/wasel_runtime/evaluation/judge_correction.json", "rescore"),
        ("src/wasel_runtime/evaluation/question_prompt.md", "regrade"),
        ("examples/scorecard-judge.toml", "regrade"),
        ("examples/judge-panel.toml", "regrade"),
        ("evaluation/hand_grades/03-x-try-1.md", "regrade"),
        ("evaluation/sealed_stories/fresh-duplicate-order.json", "full"),
        ("evaluation/sealed_stories/abilities.json", "full"),
        ("src/wasel_core/coordination/case_agent/instructions/charter.md", "full"),
        ("src/wasel_core/coordination/case_agent/reader.py", "full"),
        ("examples/coordination-decision.toml", "full"),
        ("deploy/coordination-decision.toml", "full"),
        ("deploy/playground.toml", "full"),
        ("src/wasel_runtime/settings.py", "full"),
        ("pyproject.toml", "full"),
        ("uv.lock", "full"),
        ("src/wasel_runtime/evaluation/people.py", "full"),
        ("src/new_place/anything.py", "full"),
        # A page-like name deeper down is not a web page.
        ("src/wasel_runtime/evaluation/sneaky_page.py", "full"),
        ("docs.md", "full"),
    ],
)
def test_each_file_maps_to_its_path(file, path):
    assert path_of(file) == path


def test_the_most_complete_path_wins():
    found = choose(["README.md", "src/wasel_core/evaluation/checks.py"])
    assert found["path"] == "rescore"
    found = choose(
        ["README.md", "examples/scorecard-judge.toml", "src/wasel_core/evaluation/checks.py"]
    )
    assert found["path"] == "regrade"
    found = choose(["README.md", "src/wasel_runtime/settings.py", "examples/scorecard-judge.toml"])
    assert found["path"] == "full"
    assert found["needs"]["offline"] == ["README.md"]


def test_an_owner_declared_file_needs_only_the_offline_path(monkeypatch):
    files = ["src/wasel_runtime/metrics.py", "docs/release.md"]
    assert release_path.choose(files)["path"] == "full"
    monkeypatch.setenv(release_path.NOT_AGENT, "src/wasel_runtime/metrics.py")
    assert release_path.choose(files)["path"] == "offline"
    agent = files + ["src/wasel_core/coordination/agent.py"]
    assert release_path.choose(agent)["path"] == "full"


def test_an_owner_declared_judge_file_skips_the_paid_regrade(monkeypatch):
    files = ["src/wasel_runtime/evaluation/judge.py", "README.md"]
    assert release_path.choose(files)["path"] == "regrade"
    monkeypatch.setenv(release_path.NOT_AGENT, "src/wasel_runtime/evaluation/judge.py")
    found = release_path.choose(files)
    assert found["path"] == "offline"
    assert any("owner: not an agent or grading change" in f for f in found["needs"]["offline"])


def test_nothing_changed_means_nothing_to_release():
    assert choose([])["path"] == "none"
    assert "nothing to release" in release_path.explain(choose([]))


def test_full_can_be_forced_and_changed_stories_force_it():
    assert choose(["README.md"], force_full=True)["path"] == "full"
    found = choose(["README.md"], stories_changed=True)
    assert found["path"] == "full"
    assert found["needs"]["full"] == ["the sealed stories changed"]


def test_stories_fingerprint_changes_with_content(tmp_path):
    (tmp_path / "a.json").write_text("{}")
    first = release_path.stories_fingerprint(tmp_path)
    (tmp_path / "a.json").write_text('{"x": 1}')
    assert release_path.stories_fingerprint(tmp_path) != first


def test_stories_fingerprint_ignores_crlf_line_endings(tmp_path):
    story = tmp_path / "a.json"
    story.write_bytes(b'{\n  "id": "a"\n}\n')
    lf_fp = release_path.stories_fingerprint(tmp_path)

    story.write_bytes(b'{\r\n  "id": "a"\r\n}\r\n')
    assert release_path.stories_fingerprint(tmp_path) == lf_fp


def test_main_reads_git_and_writes_github_output(tmp_path, capsys, monkeypatch):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "README.md").write_text("a")
    git("add", ".")
    git("commit", "-qm", "one")
    git("branch", "production")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "x.md").write_text("b")
    git("add", ".")
    git("commit", "-qm", "two")
    out = tmp_path / "github_output"
    monkeypatch.chdir(tmp_path)
    args = SimpleNamespace(base="production", head="HEAD", full=False, github_output=out)
    assert release_path.main(args) == 0
    assert out.read_text() == "path=offline\n"
    assert "Release path: offline" in capsys.readouterr().out
