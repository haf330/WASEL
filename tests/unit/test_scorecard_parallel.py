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
