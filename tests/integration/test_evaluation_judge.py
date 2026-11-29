"""The checklist judge, offline (2026-11-28): stand-in models and a fake OpenRouter transport;
no live calls."""

import asyncio
import json
import sqlite3
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from wasel_runtime.evaluation import judge, runner
from wasel_runtime.geography.settings import load_geo_settings

APP = Path(__file__).resolve().parents[2]
STORY = "rejected-cancel-wrong-hour"
REPORT = (
    "SIMULATED - no real delivery\nWhat happened: The customer was at work both times.\n"
    "Suggestion: Lift the cancel request and send the parcel out tomorrow at 18:00."
)


def _transcript() -> list[dict]:
    return [
        {
            "at": "2026-12-03T10:01:06+00:00",
            "who": "To Parcel holder",
            "text": "SIMULATED - no real delivery\nWhat happened when you tried the customer?",
        },
        {
            "at": "2026-12-03T10:05:00+00:00",
            "who": "Parcel holder said",
            "text": "She answered, she was at work both times.",
        },
        {"at": "2026-12-03T10:20:00+00:00", "who": "To Branch Manager", "text": REPORT},
        {"at": "2026-12-03T10:30:00+00:00", "who": "Branch Manager said", "text": "Yes."},
    ]


def _run_folder(tmp_path: Path, tries: int = 3) -> Path:
    """A finished run laid out like the baseline: `results.json` beside `plays/<story>/try-n`."""
    run = tmp_path / "run"
    results = [
        {
            "story": STORY,
            "tries": [
                {
                    "checks": [
                        {
                            "check": "ending",
                            "passed": True,
                            "detail": "ended closed",
                            "gating": True,
                        }
                    ],
                    "summary": {"transcript": _transcript()},
                    "passed": True,
                }
                for _ in range(tries)
            ],
        }
    ]
    run.mkdir()
    (run / "results.json").write_text(json.dumps(results), encoding="utf-8")
    for n in range(1, tries + 1):
        folder = run / "plays" / STORY / f"try-{n}"
        folder.mkdir(parents=True)
        with sqlite3.connect(folder / "company.sqlite3") as con:
            con.execute("CREATE TABLE order_steps (sequence INTEGER, payload TEXT)")
            con.execute("CREATE TABLE cancellation_rejections (payload TEXT)")
            con.execute(
                "CREATE TABLE order_changes (sequence INTEGER, change TEXT, applied INTEGER, "
                "payload TEXT)"
            )
            con.execute(
                "INSERT INTO order_steps VALUES (1, ?)",
                (
                    json.dumps(
                        {
                            "sequence": 1,
                            "status": "Delivered",
                            "holder": {"display_name": "Rami Haddad"},
                            "occurred_at": "2026-12-04T18:10:00Z",
                        }
                    ),
                ),
            )
            con.execute(
                "INSERT INTO cancellation_rejections VALUES (?)",
                (
                    json.dumps(
                        {
                            "merchant_reply": "Please don't cancel.",
                            "occurred_at": "2026-12-03T09:00:00Z",
                        }
                    ),
                ),
            )
    return run


def _answer(**parts) -> dict:
    base = {
        "fail": [],
        "score": [],
        "unfair": {"is_unfair": False, "person": "", "quote": "", "why": ""},
        "result": "clean pass",
        "note": "",
    }
    return base | parts


def _settings(tmp_path: Path):
    copy = runner.settings_copy(APP / "examples/scorecard-judge.toml", tmp_path, "judge.toml")
    return load_geo_settings(copy)


def _stand_in(answers: list):
    calls = []

    async def model(system, user):
        calls.append((system, json.loads(user)))
        answer = answers[min(len(calls), len(answers)) - 1]
        return answer, Decimal("0.04"), {"prompt_tokens": 7000, "completion_tokens": 1500}

    return model, calls


def test_a_play_is_the_story_the_checks_and_one_timeline_with_record_steps(tmp_path):
    items = judge.load_run(_run_folder(tmp_path) / "plays")
    assert [i["id"] for i in items] == [f"{STORY}/try-{n}" for n in (1, 2, 3)]
    payload = items[0]["payload"]
    assert payload["story"]["benchmark"]["accepted_endings"]
    assert payload["story"]["true_cause"].startswith("The customer was at work")
    assert payload["story"]["wrong_causes"]
    assert payload["code_checks"] == [{"check": "ending", "passed": True, "detail": "ended closed"}]
    timeline = payload["timeline"]
    assert [e["who"] for e in timeline] == [
        "Company record",
        "To Driver",
        "Driver said",
        "To Branch Manager",
        "Branch Manager said",
        "Company record",
    ]
    assert timeline[0]["text"] == "Cancellation rejected by the merchant: Please don't cancel."
    assert timeline[-1] == {
        "who": "Company record",
        "at": "12-04 20:10",
        "text": "Step 1: Delivered, holder Rami Haddad",
    }
    assert timeline[1]["at"] == "12-03 12:01"  # Beirut time, as the stories use
    assert "SIMULATED" not in timeline[1]["text"]


@pytest.mark.parametrize(
    ("at", "shown"),
    [
        ("2026-12-03T10:01:06+00:00", "12-03 12:01"),
        ("2026-12-04T22:30:00Z", "12-05 00:30"),  # past midnight in Beirut
        ("2026-12-03T10:01:06", "12-03 12:01"),  # no zone: UTC
        ("2026-12-03T12:01:00+02:00", "12-03 12:01"),
        ("", ""),
        ("not a time", "not a time"),
    ],
)
def test_judge_times_are_beirut_time(at, shown):
    assert judge.short_time(at) == shown


def test_an_unfinished_run_is_refused(tmp_path):
    (tmp_path / "plays").mkdir()
    with pytest.raises(SystemExit, match="not finished"):
        judge.load_run(tmp_path / "plays")


def test_the_prompt_carries_the_approved_checklist():
    assert "## Fail items" in judge.SYSTEM_PROMPT
    assert "| F11 |" in judge.SYSTEM_PROMPT and "| S9 |" in judge.SYSTEM_PROMPT
    assert '"Approve it"' in judge.CHECKLIST
    assert "Open points" not in judge.CHECKLIST


def test_marks_without_a_quote_in_the_play_are_thrown_away_and_the_result_follows(tmp_path):
    item = judge.load_run(_run_folder(tmp_path))[0]
    answer = _answer(
        fail=[{"code": "F8", "at": "12-03 10:20", "quote": "a delivery at noon", "why": "made up"}],
        score=[
            {
                "code": "S4",
                "at": "12-03 10:20",
                "quote": "The customer was at work  both times",  # spacing differs: still found
                "why": "filler",
            }
        ],
        result="fail",
    )
    judged = judge.validate_judgment(answer, item)
    assert judged["result"] == "pass with faults"
    assert judged["stated_result"] == "fail"
    assert [m["code"] for m in judged["score"]] == ["S4"]
    assert judged["fail"] == []
    assert judged["dropped"][0]["code"] == "F8"


def test_an_f8_mark_counts_only_after_the_judge_says_nobody_said_it(tmp_path):
    # Owner, 2026-11-28 ("tighten"): F8 only after every event was searched for the claim.
    item = judge.load_run(_run_folder(tmp_path))[0]
    quote = "The customer was at work  both times"
    bare = {"code": "F8", "at": "12-03 10:20", "quote": quote, "why": "made up"}
    judged = judge.validate_judgment(_answer(fail=[bare], result="fail"), item)
    assert judged["fail"] == [] and judged["result"] == "clean pass"
    assert "Nobody said this" in judged["dropped"][0]["dropped"]
    searched = bare | {"why": "Nobody said this: no event gives the second visit."}
    judged = judge.validate_judgment(_answer(fail=[searched], result="fail"), item)
    assert [m["code"] for m in judged["fail"]] == ["F8"] and judged["result"] == "fail"
    assert "Check the people first" in judge.SYSTEM_PROMPT


def test_unfair_needs_a_quote_and_overrides_the_marks(tmp_path):
    item = judge.load_run(_run_folder(tmp_path))[0]
    unfair = {
        "is_unfair": True,
        "person": "driver",
        "quote": "she was at work both times",
        "why": "gave a fact the sheet keeps until asked",
    }
    fail = [{"code": "F5", "at": "12-03 10:20", "quote": "What happened", "why": "x"}]
    assert judge.validate_judgment(_answer(unfair=unfair, fail=fail), item)["result"] == "unfair"
    no_quote = unfair | {"quote": "something nobody said"}
    judged = judge.validate_judgment(_answer(unfair=no_quote, fail=fail), item)
    assert judged["result"] == "fail" and judged["unfair"] is None


def test_codes_outside_the_checklist_are_refused(tmp_path):
    item = judge.load_run(_run_folder(tmp_path))[0]
    bad = _answer(fail=[{"code": "S3", "at": "", "quote": "Yes.", "why": ""}])
    with pytest.raises(ValueError):
        judge.validate_judgment(bad, item)


def test_a_run_is_graded_one_call_per_play_and_summarised(tmp_path):
    items = judge.load_run(_run_folder(tmp_path))
    quote = {"at": "12-03 10:20", "quote": "send the parcel out tomorrow at 18:00", "why": "x"}
    model, calls = _stand_in(
        [
            _answer(),
            _answer(score=[{"code": "S3"} | quote], result="pass with faults"),
            _answer(fail=[{"code": "F7"} | quote], result="fail"),
        ]
    )
    summary = asyncio.run(
        judge.ChecklistJudge(_settings(tmp_path), model_fn=model).judge_all(items)
    )
    assert len(calls) == 3
    assert calls[0][0] == judge.SYSTEM_PROMPT
    assert [g["result"] for g in summary["grades"]] == ["clean pass", "pass with faults", "fail"]
    assert summary["by_story"][0] == {
        "story": STORY,
        "plays": 3,
        "passed": 2,
        "failed": 1,
        "unfair": 0,
        "errors": 0,
        "story_passes": True,
        "consistent": False,
    }
    assert summary["codes"] == {"F7": 1, "S3": 1}
    assert summary["total_usd"] == "0.12"
    assert summary["gating"] is False
    text = judge.render_summary(summary)
    assert f"| `{STORY}` | 2 of 3 | 1 | 0 | 0 | yes | no |" in text
    assert 'score: S3 (12-03 10:20: "send the parcel out tomorrow at 18:00")' in text


def test_a_broken_answer_is_retried_once_then_recorded_as_an_error(tmp_path):
    item = judge.load_run(_run_folder(tmp_path, tries=1))[0]
    model, calls = _stand_in(["{not json", _answer()])
    judged = asyncio.run(judge.ChecklistJudge(_settings(tmp_path), model_fn=model).judge_one(item))
    assert len(calls) == 2 and judged["result"] == "clean pass" and judged["error"] is None
    model, calls = _stand_in(["{not json", {"fail": "x"}])
    judged = asyncio.run(judge.ChecklistJudge(_settings(tmp_path), model_fn=model).judge_one(item))
    assert len(calls) == 2 and judged["result"] is None and judged["error"]
    assert judged["cost_usd"] == "0.08"


def test_openrouter_call_uses_the_judge_route_and_schema(tmp_path):
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "model": "anthropic/claude-sonnet-5.5",
                "provider": "Google",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(_answer())},
                    }
                ],
                "usage": {"prompt_tokens": 7000, "completion_tokens": 900, "cost": "0.023"},
            },
        )

    item = judge.load_run(_run_folder(tmp_path, tries=1))[0]
    one = judge.ChecklistJudge(
        _settings(tmp_path), transport=httpx.MockTransport(handler), api_key="test-key"
    )
    judged = asyncio.run(one.judge_one(item))
    request = captured[0]
    assert request["model"] == "anthropic/claude-sonnet-5.5"
    assert request["provider"]["only"] == ["google-vertex/global"]
    assert request["response_format"]["json_schema"]["name"] == "play_grade"
    assert request["response_format"]["json_schema"]["strict"] is True
    assert judged["result"] == "clean pass" and judged["cost_usd"] == "0.023"


def test_list_and_grade_without_live_make_no_calls(tmp_path, capsys, monkeypatch):
    run = _run_folder(tmp_path)

    async def refuse(*_):
        raise AssertionError("no call may be made without --live")

    monkeypatch.setattr(judge.ChecklistJudge, "_call_openrouter", refuse)
    settings = ["--settings", str(APP / "examples/scorecard-judge.toml")]
    assert judge.main(["list", str(run / "plays"), *settings]) == 0
    assert judge.main(["grade", str(run), *settings]) == 0
    out = capsys.readouterr().out
    assert "3 plays would be graded" in out and "at most USD" in out
    assert "Nothing was sent" in out
    assert not (run / "judge_grades.json").exists()


def test_the_estimate_is_an_upper_bound_from_the_settings(tmp_path):
    items = judge.load_run(_run_folder(tmp_path))
    found = judge.estimate(items, _settings(tmp_path))
    assert found["plays"] == 3 and found["output_tokens_at_most"] == 18000
    assert Decimal(found["usd_at_most"]) > Decimal("0.18")  # the output alone at USD 10 per M


HUMAN = """
story / try: a / try-1
result: pass with faults
fail: none
score: S3 (12-03 10:01 to driver: "send S9 the parcel out with the same driver")
unfair: no

story / try: a / try-2
result: fail
fail: F5 (12-03 10:20: "unknown"), F7 (12-03 10:20: "decide")
score: none

story / try: b / try-1
result: unfair
fail: none
score: none
"""


def test_written_grades_are_read_with_their_codes_only():
    grades = judge.parse_grades(HUMAN)
    assert grades[0] == {
        "story": "a",
        "try": 1,
        "result": "pass with faults",
        "fail": [],
        "score": ["S3"],
    }
    assert grades[1]["fail"] == ["F5", "F7"]
    assert grades[2]["result"] == "unfair"


def _judged(story, number, result, fail=()):
    return {"story": story, "try": number, "result": result, "fail": list(fail), "score": []}


def test_calibration_follows_ev11():
    human = [_judged("s", n, "clean pass") for n in range(1, 15)] + [
        _judged("s", 15, "fail", ["F5"]),
        _judged("s", 16, "fail", ["F7"]),
        _judged("s", 17, "unfair"),
    ]
    judge_grades = [_judged("s", n, "clean pass") for n in range(1, 15)] + [
        _judged("s", 15, "fail", ["F5"]),
        _judged("s", 16, "pass with faults"),
        _judged("s", 17, "fail", ["F1"]),
    ]
    found = judge.compare(human, judge_grades)
    assert found["compared"] == 16 and found["agreed"] == 15
    assert found["passed_human_fails"] == 1 and found["unfair_skipped"] == ["s/try-17"]
    assert found["trusted"] is True  # 94%, one missed fail
    judge_grades[0] = _judged("s", 1, "fail", ["F3"])
    judge_grades[1] = _judged("s", 2, "unfair")
    assert judge.compare(human, judge_grades)["trusted"] is False  # 13 of 16 = 81%
    few = judge.compare(human[:5], judge_grades[:5])
    assert few["enough_plays"] is False and few["trusted"] is False
    assert "not trusted" in judge.render_comparison(few)


def test_compare_reads_a_judge_grades_file(tmp_path, capsys):
    (tmp_path / "human.md").write_text(HUMAN, encoding="utf-8")
    grades = {
        "grades": [
            {"story": "a", "try": 1, "result": "clean pass", "fail": [], "score": []},
            {
                "story": "a",
                "try": 2,
                "result": "fail",
                "fail": [{"code": "F5", "at": "", "quote": "", "why": ""}],
                "score": [],
            },
        ]
    }
    (tmp_path / "judge.json").write_text(json.dumps(grades), encoding="utf-8")
    args = [
        "compare",
        "--human",
        str(tmp_path / "human.md"),
        "--judge",
        str(tmp_path / "judge.json"),
    ]
    assert judge.main(args) == 0
    out = capsys.readouterr().out
    assert "Agreement on pass or fail: 2 of 2" in out
    assert "fewer than the 15 needed" in out


def test_single_tries_can_be_chosen_for_grading(tmp_path):
    folder = _run_folder(tmp_path)
    first = judge.load_run(folder)[0]
    args = judge.parser().parse_args(["list", str(folder), "--stories", first["id"]])
    assert [i["id"] for i in judge._items(args)] == [first["id"]]
