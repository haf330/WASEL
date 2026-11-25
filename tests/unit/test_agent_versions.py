"""AV2/AV3 (owner, 2026-11-25): numbered beta agent versions from `agent-v*` Git tags."""

import subprocess

import pytest

from wasel_runtime import agent_versions


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("WASEL_AGENT_VERSION", raising=False)
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "a.txt").write_text("one", encoding="utf-8")
    git(tmp_path, "add", "a.txt")
    git(tmp_path, "commit", "-qm", "first")
    return tmp_path


def commit(repo, text):
    (repo / "a.txt").write_text(text, encoding="utf-8")
    git(repo, "commit", "-qam", text)


def test_versions_count_up_and_stay_beta_below_one():
    assert agent_versions.next_version([]) == "0.1"
    assert agent_versions.next_version([{"version": "0.9"}]) == "0.10"
    assert agent_versions.stage("0.10") == "beta" and agent_versions.stage("1.0") == ""
    assert agent_versions.parse("0.10") > agent_versions.parse("0.9")
    with pytest.raises(ValueError):
        agent_versions.parse("v0.3")


def test_nothing_released_is_the_first_version_in_development(repo):
    found = agent_versions.label(cwd=repo)
    assert found == {
        "version": "0.1",
        "stage": "beta",
        "state": "development",
        "based_on": None,
        "text": "0.1 beta in development",
    }


def test_a_tagged_clean_commit_is_production_and_later_work_is_the_next_version(repo):
    git(repo, "tag", "-a", "agent-v0.1", "-m", "First points release")
    assert agent_versions.label(cwd=repo)["text"] == "0.1 beta (production)"
    assert agent_versions.label(changes="abc", cwd=repo)["state"] == "development"

    commit(repo, "two")
    git(repo, "tag", "-a", "agent-v0.2", "-m", "Fewer repeated questions")
    commit(repo, "three")
    found = agent_versions.label(cwd=repo)
    assert found["text"] == "0.3 beta in development (from 0.2)"
    released = agent_versions.releases(cwd=repo)
    assert [(r["version"], r["note"]) for r in released] == [
        ("0.1", "First points release"),
        ("0.2", "Fewer repeated questions"),
    ]
    assert all(len(r["commit"]) >= 7 for r in released)


def test_a_host_without_git_names_its_version(repo, monkeypatch):
    monkeypatch.setenv("WASEL_AGENT_VERSION", "0.4")
    assert agent_versions.label(cwd=repo)["text"] == "0.4 beta (production)"
