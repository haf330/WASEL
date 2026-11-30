"""AV4/AV5 (owner, 2026-11-25): tries run in their own processes; people have their own file."""

import pickle
from pathlib import Path

from wasel_runtime.evaluation import play
from wasel_runtime.evaluation.__main__ import parser, stamp

APP = Path(__file__).resolve().parents[2]


def test_a_try_is_plain_data_a_fresh_process_can_take(tmp_path):
    args = parser().parse_args(["run", "--live"])
    work = play.job({"story": "twin", "sheet": {}}, 2, tmp_path, args)
    assert pickle.loads(pickle.dumps(work)) == work
    assert pickle.loads(pickle.dumps(play.one)) is play.one  # importable by name
    assert Path(work["folder"]).as_posix().endswith("twin/try-2")
    assert Path(work["people_settings"]).as_posix().endswith("examples/scorecard-people.toml")
    assert args.parallel == 4


def test_results_come_back_in_story_and_try_order(monkeypatch):
    monkeypatch.setattr(play.runner, "score", lambda story, tries: (story["story"], tries))
    stories = [{"story": "a"}, {"story": "b"}]
    done = {("b", 2): "b2", ("a", 2): "a2", ("b", 1): "b1", ("a", 1): "a1"}
    assert play.results(stories, 2, done) == [("a", ["a1", "a2"]), ("b", ["b1", "b2"])]


def test_the_people_play_on_their_own_file_with_the_agents_routes():
    found = stamp(
        APP / "examples/coordination-decision.toml",
        None,
        people_settings=APP / "examples/scorecard-people.toml",
    )
    assert found["people_model"] == {"model": "openai/gpt-6-luna", "provider": "openai"}


def test_a_try_that_stops_on_an_error_ends_only_itself_and_is_not_counted(tmp_path):
    """Run of 2026-12-01: one provider error ended all 37 stories and saved no result."""
    from wasel_core.evaluation import checks

    work = {"story": {"story": "twin"}, "number": 1, "folder": str(tmp_path / "twin" / "try-1")}

    def broken(_):
        raise RuntimeError("temporarily_unavailable")

    summary = play.saved_one(work, play=broken)
    assert "temporarily_unavailable" in summary["crashed"]
    assert (tmp_path / "twin" / "try-1" / play.CRASH).is_file()
    assert not (tmp_path / "twin" / "try-1" / play.SUMMARY).exists()
    expected = {"ending": "decision_then_close", "first_asked": "driver"}
    reasons = checks.not_counted(summary, checks.check_try(expected, summary))
    assert any("stopped on an error" in reason for reason in reasons)


def test_resume_reads_saved_tries_back_and_plays_crashed_ones_again(tmp_path):
    work = {"story": {"story": "twin"}, "number": 1, "folder": str(tmp_path / "twin" / "try-1")}
    played = []

    def ok(work):
        played.append(work["number"])
        Path(work["folder"]).mkdir(parents=True, exist_ok=True)
        return {"phase": "closed", "closed": True}

    def broken(_):
        raise RuntimeError("down")

    play.saved_one(work, play=broken)
    assert play.saved_one(work, play=ok) == {"phase": "closed", "closed": True}
    assert not (tmp_path / "twin" / "try-1" / play.CRASH).exists()  # the crash was replayed
    assert play.saved_one(work, play=ok) == {"phase": "closed", "closed": True}
    assert played == [1]  # the saved try was read back, not played again
    assert parser().parse_args(["run", "--live", "--resume"]).resume
