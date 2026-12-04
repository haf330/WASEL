"""Pooling the release gate's plays of one agent (owner, 2026-12-03; EV26 in the workspace's
`latest/evaluation_framework_2026-11-25.md`).

The same agent scored code 23 to 26 of 30 and judge 62% to 82% over three release runs: one run of
30 plays is too noisy to decide a release. So a release pools the plays of every gate run of the
candidate agent since the last release, scores them all with today's checks and judge, and blocks
only when the pooled result is clearly (more than 10 points) worse than the last release.

**Same agent.** Plays count for a candidate only when nothing that changes how the agent plays
changed between the commit they were played on and the candidate: every changed file must be on
the offline, rescore or regrade allowlist of `release_path` (so the sealed stories, which are on
no list, must be the same too), and the plays' commit must be an ancestor of the candidate.
The owner may name files whose change does not touch the agent although no allowlist covers them
(the Release workflow's "Not agent changes" input, `WASEL_RELEASE_NOT_AGENT`, comma-separated
paths; owner, 2026-12-04); the report names them.

**Which runs.** The Release workflow runs started after the last release was tagged, whose commit
contains the release and is the same agent; their `release-gate` artifact holds `plays.tar.gz`.
Artifacts expire after about 30 days: an expired one is skipped and named in the report. The
last release's own plays count only when the candidate is the same agent as the release.

**Grading.** The judge grades no more than the agent's latest run and, when the judge changed,
the last release's plays; earlier runs graded by an older judge are left out (owner, 2026-12-03).

**Saved plays.** `plays.tar.gz` is either one run folder (`results.json` at its top, before
2026-12-03 pooling) or a pool: `pool.json` listing `runs/<label>/` folders, each with the commit
it was played on and the judge that graded it. A label names where the plays were made (the
workflow run's id, or a release tag), so the same plays met twice count once.

    python -m wasel_runtime.evaluation.release pool-find --candidate SHA --release-tag TAG \\
        --release-commit SHA --repo OWNER/NAME --output DIR [--current-run ID]

`pool-find` uses `gh` (GitHub's command line) to list runs and download artifacts; no model calls.
"""

import json
import os
import shutil
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path

from wasel_runtime.evaluation import release_path

POOL_FILE = "pool.json"
MANIFEST_FILE = "manifest.json"
ARTIFACT = "release-gate"
WORKFLOW = "release.yml"


def _git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=cwd)


def is_ancestor(older: str, newer: str, cwd: Path | None = None) -> bool:
    return _git("merge-base", "--is-ancestor", older, newer, cwd=cwd).returncode == 0


NOT_AGENT = "WASEL_RELEASE_NOT_AGENT"


def owner_not_agent() -> set[str]:
    """Files the owner declared, for this release, as not changing how the agent plays."""
    return {path.strip() for path in os.environ.get(NOT_AGENT, "").split(",") if path.strip()}


def agent_changes(base: str, head: str, cwd: Path | None = None) -> list[str] | None:
    """Files between `base` and `head` that change how the agent plays (the full path's files,
    less any the owner declared not to); None when `base` is not an ancestor of `head`."""
    if not is_ancestor(base, head, cwd):
        return None
    declared = owner_not_agent()
    return [
        f
        for f in release_path.changed_files(base, head, cwd)
        if release_path.path_of(f) == "full" and f not in declared
    ]


def same_agent(base: str, head: str, cwd: Path | None = None) -> tuple[bool, str]:
    """Whether plays made on `base` are plays of `head`'s agent, and why not."""
    changed = agent_changes(base, head, cwd)
    if changed is None:
        return False, f"{base[:7]} is not part of the candidate's history"
    if changed:
        more = f" and {len(changed) - 3} more" if len(changed) > 3 else ""
        shown = ", ".join(changed[:3]) + more
        return False, f"the agent changed since {base[:7]} ({shown})"
    return True, ""


def tag_time(tag: str, cwd: Path | None = None) -> datetime:
    """When the release tag was made (the tagger's date of an annotated tag)."""
    found = _git("for-each-ref", f"refs/tags/{tag}", "--format=%(creatordate:iso-strict)", cwd=cwd)
    text = found.stdout.strip()
    if not text:
        raise ValueError(f"No tag {tag}")
    return datetime.fromisoformat(text)


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def choose_runs(
    runs: list[dict],
    *,
    candidate: str,
    release_commit: str,
    since: datetime,
    current_run: str | None = None,
    ancestor=is_ancestor,
    agent=same_agent,
) -> tuple[list[dict], list[dict]]:
    """The earlier gate runs whose plays may be pooled for `candidate`, and the skipped ones with
    the reason. `runs` are GitHub workflow runs (`id`, `head_sha`, `created_at`, `status`)."""
    chosen, skipped = [], []
    for run in sorted(runs, key=lambda r: r["created_at"]):
        rid, sha = str(run["id"]), run["head_sha"]
        if rid == str(current_run) or _when(run["created_at"]) <= since:
            continue  # this run, or one before the last release (its plays are the release's)
        reason = None
        if run.get("status") != "completed":
            reason = "still running"
        elif not ancestor(release_commit, sha):
            reason = "not built on the last release"
        else:
            ok, why = agent(sha, candidate)
            reason = None if ok else why
        entry = {"run": rid, "commit": sha, "created_at": run["created_at"]}
        if reason:
            skipped.append(entry | {"reason": reason})
        else:
            chosen.append(entry)
    return chosen, skipped


# Saved plays: one run folder or a pool of them


def sources(folder: Path, *, label: str, commit: str | None, identity: dict | None) -> list[dict]:
    """The run folders inside saved plays, each with its label, commit and judge identity."""
    folder = Path(folder)
    pool = folder / POOL_FILE
    if pool.is_file():
        listed = json.loads(pool.read_text(encoding="utf-8"))["sources"]
        return [
            {
                "label": s["label"],
                "commit": s.get("commit"),
                "folder": folder / s["path"],
                "judge_identity": s.get("judge_identity"),
            }
            for s in listed
        ]
    if (folder / "results.json").is_file():
        return [{"label": label, "commit": commit, "folder": folder, "judge_identity": identity}]
    return []


def pack(chosen: list[dict], output: Path) -> None:
    """Copy the pooled run folders to `output/runs/<label>/` and list them in `pool.json`."""
    output = Path(output)
    listed = []
    for source in chosen:
        target = output / "runs" / source["label"]
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source["folder"], target)
        listed.append(
            {
                "label": source["label"],
                "commit": source["commit"],
                "path": f"runs/{source['label']}",
                "judge_identity": source.get("judge_identity"),
            }
        )
    output.mkdir(parents=True, exist_ok=True)
    (output / POOL_FILE).write_text(
        json.dumps({"sources": listed}, indent=1) + "\n", encoding="utf-8"
    )


# Finding and downloading earlier runs (GitHub)


def _gh_json(*args: str) -> dict:
    out = subprocess.run(["gh", "api", *args], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def list_runs(repo: str) -> list[dict]:
    found = _gh_json(f"repos/{repo}/actions/workflows/{WORKFLOW}/runs?per_page=100")
    return found.get("workflow_runs", [])


def gate_artifact(repo: str, run: str) -> dict | None:
    found = _gh_json(f"repos/{repo}/actions/runs/{run}/artifacts?per_page=100")
    named = [a for a in found.get("artifacts", []) if a["name"] == ARTIFACT]
    return named[0] if named else None


def download(repo: str, run: str, folder: Path) -> None:
    subprocess.run(
        ["gh", "run", "download", run, "-R", repo, "-n", ARTIFACT, "-D", str(folder)],
        capture_output=True,
        text=True,
        check=True,
    )


def fetch(
    chosen: list[dict],
    output: Path,
    *,
    repo: str,
    artifact=gate_artifact,
    get=download,
) -> tuple[list[dict], list[dict]]:
    """Download each chosen run's gate artifact and unpack its plays to `<output>/<run>/plays`;
    returns the runs with plays and the skipped ones (expired, none saved)."""
    got, skipped = [], []
    for run in chosen:
        found = artifact(repo, run["run"])
        if found is None:
            skipped.append(run | {"reason": "no release-gate artifact"})
            continue
        if found.get("expired"):
            skipped.append(run | {"reason": "its artifact expired (kept about 30 days)"})
            continue
        folder = Path(output) / run["run"]
        get(repo, run["run"], folder)
        packed = folder / "plays.tar.gz"
        if not packed.is_file():
            skipped.append(run | {"reason": "no saved plays (it stopped before playing)"})
            continue
        plays = folder / "plays"
        plays.mkdir(exist_ok=True)
        with tarfile.open(packed) as archive:
            archive.extractall(plays, filter="data")
        scored = folder / "release.json"
        identity = (
            json.loads(scored.read_text(encoding="utf-8")).get("judge_identity")
            if scored.is_file()
            else None
        )
        got.append(run | {"folder": str(plays), "judge_identity": identity})
    return got, skipped


def find(args) -> int:
    """`release pool-find`: choose, download and list earlier gate runs of the candidate's
    agent since the last release; writes `<output>/manifest.json`."""
    since = tag_time(args.release_tag)
    chosen, skipped = choose_runs(
        list_runs(args.repo),
        candidate=args.candidate,
        release_commit=args.release_commit,
        since=since,
        current_run=args.current_run,
    )
    got, gone = fetch(chosen, args.output, repo=args.repo)
    manifest = {"release_tag": args.release_tag, "included": got, "skipped": skipped + gone}
    Path(args.output).mkdir(parents=True, exist_ok=True)
    (Path(args.output) / MANIFEST_FILE).write_text(
        json.dumps(manifest, indent=1) + "\n", encoding="utf-8"
    )
    print(f"Earlier gate runs of this agent since {args.release_tag}: {len(got)}")
    if owner_not_agent():
        print("  owner: not agent changes: " + ", ".join(sorted(owner_not_agent())))
    for run in got:
        print(f"  pooled {run['run']} ({run['commit'][:7]})")
    for run in manifest["skipped"]:
        print(f"  skipped {run['run']} ({run['commit'][:7]}): {run['reason']}")
    if args.github_output:
        with Path(args.github_output).open("a", encoding="utf-8") as handle:
            handle.write(f"earlier={len(got)}\n")
    return 0
