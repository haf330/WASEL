"""The course final run: designs compared on the same stories (owner, 2026-11-30)."""

import json

import pytest

from wasel_runtime.evaluation import __main__ as command
from wasel_runtime.evaluation import compare, runner


def result(story, passed, counted=1, usd="0.01", checks=()):
    tries = [
        {"summary": {"agent_usd": usd, "people_usd": "0.001"}, "checks": [], "passed": i < passed}
        for i in range(counted)
    ]
    return {
        "story": story,
        "tries": tries,
        "tries_counted": counted,
        "tries_passed": passed,
        "pass_all": passed == counted,
        "pass_any": passed > 0,
        "not_counted": [],
        "failed_checks": list(checks),
    }


def test_the_wilson_range_matches_known_values():
    assert compare.wilson(0, 0) == (0.0, 0.0)
    low, high = compare.wilson(5, 10)
    assert round(low, 3) == 0.237 and round(high, 3) == 0.763
    low, high = compare.wilson(10, 10)
    assert round(low, 3) == 0.722 and round(high, 6) == 1.0


def test_cost_counts_every_try_and_is_shared_by_the_successes():
    summary = compare.summarise([result("a", 1, 2), result("b", 0, 2, checks=["ending"])])
    assert summary["passed"] == 1 and summary["counted"] == 4
    assert summary["usd"] == "0.044"  # four tries of 0.011, the failed ones included
    assert summary["usd_per_success"] == "0.0440"
    assert summary["failed_checks"] == {"ending": 1}


def test_designs_must_play_the_same_stories_the_same_number_of_times():
    with pytest.raises(ValueError):
        compare.compare({"x": [result("a", 1)], "y": [result("b", 1)]})
    with pytest.raises(ValueError):
        compare.compare({"x": [result("a", 1)], "y": [result("a", 1, 2)]})


def test_the_table_shows_rate_range_cost_and_each_story():
    text = compare.render(
        compare.compare(
            {"agent": [result("a", 1)], "baseline": [result("a", 0, checks=["ending"])]}
        ),
        {"ending": "Wrong ending"},
    )
    assert "| Tries passed | 1 of 1 | 0 of 1 |" in text
    assert "Wrong ending" in text and "| a | 1/1 | 0/1 |" in text
    assert "1 try each" in text


def test_held_out_and_tuning_split_the_approved_stories():
    held = {s["story"] for s in runner.load_stories("held-out")}
    tuning = {s["story"] for s in runner.load_stories("tuning")}
    every = {s["story"] for s in runner.load_stories("all")}
    assert held == set(runner.held_out()) and len(held) == 18
    assert not held & tuning and held | tuning == every


def test_final_plays_each_design_with_its_switches_then_compares(tmp_path, monkeypatch):
    played = []

    def fake_run(stories, args):
        played.append((args.case_agent, args.baseline, args.output.name))
        args.output.mkdir(parents=True)
        (args.output / "results.json").write_text(json.dumps([result("a", 1)]), encoding="utf-8")
        return 0

    monkeypatch.setattr(command, "_run", fake_run)
    out = tmp_path / "final"
    assert (
        command.main(["final", "--live", "--stories", "address-vague", "--output", str(out)]) == 0
    )
    assert played == [
        (True, None, "case-agent"),
        (False, "manager-first", "manager-first"),
        (False, "simple", "simple"),
    ]
    assert "| Tries passed | 1 of 1 | 1 of 1 | 1 of 1 |" in (out / "comparison.md").read_text(
        encoding="utf-8"
    )


def test_final_refuses_without_live_or_with_an_unknown_design(tmp_path):
    with pytest.raises(SystemExit):
        command.main(["final", "--stories", "address-vague", "--output", str(tmp_path / "f")])
    with pytest.raises(SystemExit):
        command.main(["final", "--live", "--designs", "nope", "--output", str(tmp_path / "g")])
