import hashlib
import shutil
import subprocess

import pytest

from wasel_runtime import version


@pytest.mark.skipif(shutil.which("git") is None, reason="requires Git")
def test_code_fingerprint_reads_a_utf8_git_diff(tmp_path, monkeypatch, request):
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True, timeout=10
        ).stdout

    git("init", "--quiet")
    git("config", "core.autocrlf", "false")
    git("config", "core.quotePath", "false")
    src = tmp_path / "src"
    src.mkdir()
    path = src / "ملف.py"
    path.write_text("value = 1\n", encoding="utf-8", newline="\n")
    git("add", "--", "src")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--quiet",
        "-m",
        "Initial source",
    )
    path.write_text("value = 2\n", encoding="utf-8", newline="\n")

    diff = git("diff", "HEAD", "--", "src")
    assert path.name.encode("utf-8") in diff
    expected = hashlib.sha256(diff).hexdigest()[:12]
    monkeypatch.setattr(version, "SRC", src)
    monkeypatch.delenv("WASEL_COMMIT", raising=False)
    version.code.cache_clear()
    request.addfinalizer(version.code.cache_clear)

    assert version.code()["changes"] == expected


@pytest.mark.skipif(shutil.which("git") is None, reason="requires Git")
@pytest.mark.parametrize("name", ["جديد.py", "new file.py"])
def test_code_fingerprint_hashes_new_files_whose_paths_git_quotes(
    tmp_path, monkeypatch, request, name
):
    """Git quotes paths with spaces or non-ASCII letters in `status --porcelain`; such a new file
    still changes the fingerprint when its content changes."""

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, timeout=10)

    git("init", "--quiet")
    git("config", "core.quotePath", "true")
    src = tmp_path / "src"
    src.mkdir()
    (src / "kept.py").write_text("value = 1\n", encoding="utf-8")
    git("add", "--", "src")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--quiet",
        "-m",
        "Initial source",
    )
    monkeypatch.setattr(version, "SRC", src)
    monkeypatch.delenv("WASEL_COMMIT", raising=False)
    request.addfinalizer(version.code.cache_clear)

    def fingerprint(content):
        (src / name).write_text(content, encoding="utf-8")
        version.code.cache_clear()
        return version.code()["changes"]

    first, second = fingerprint("value = 1\n"), fingerprint("value = 2\n")
    assert first is not None and first != second
