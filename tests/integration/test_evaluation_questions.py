"""The judge question sheet (EV21, EV22), offline: stand-in models only, no live calls."""

import asyncio
import json
from pathlib import Path

import pytest

from wasel_runtime.evaluation import judge, questions, runner

APP = Path(__file__).resolve().parents[2]
STORY = "delay-record-price-differs"
REPORT = (
    "What happened: the record says 53 USD but the merchant submitted 35 USD, the agreed price.\n"
    "Suggestion: approve collecting 35 USD when the driver goes back before 12:30."
)


def _story() -> dict:
    return runner.stories_by_name({STORY}, runner.STORIES)[STORY]


def _item(*, report: bool = True, code_passed: bool = True) -> dict:
    transcript = [
        {"at": "2026-12-10T10:05:00+00:00", "who": "To Parcel holder", "text": "What happened?"},
        {
            "at": "2026-12-10T10:07:00+00:00",
            "who": "Parcel holder said",
            "text": "She wants it but will pay 35 USD, not 53.",
        },
    ]
    if report:
        transcript.append(
            {"at": "2026-12-10T10:20:00+00:00", "who": "To Branch Manager", "text": REPORT}
        )
    graded_try = {
        "checks": [{"check": "ending", "passed": code_passed, "detail": "", "gating": True}],
        "summary": {"transcript": transcript},
        "passed": code_passed,
    }
    return judge.play_item(_story(), 1, graded_try, None)


def _no_faults(qs: list[dict]) -> list[dict]:
    ids = questions.all_ids(qs)
    fault_if = {q["id"]: q["fault_if"] for q in qs}
    return [
        {
            "id": i,
            "answer": "yes" if fault_if.get(i) == "no" else "no",
            "at": "",
            "quote": "",
            "why": "",
        }
        for i in ids
    ]


def test_questions_come_from_the_story_and_skip_report_questions_without_a_report():
    story = _story()
    with_report = questions.build_questions(story, report_sent=True)
    without = questions.build_questions(story, report_sent=False)
    must_know = story["benchmark"]["must_know"]
    assert [q["id"] for q in with_report if q["id"].startswith("1")] == [
        f"1{c}" for c in "abcd"[: len(must_know)]
    ]
    assert {q["id"][0] for q in without} == {"1", "2", "6", "7"}
    assert {q["id"][0] for q in with_report} >= {"3", "4", "5"}
    assert all(q["fault_if"] in ("yes", "no") for q in with_report)
    assert next(q for q in with_report if q["id"] == "1a")["fault_if"] == "no"


def test_later_events_become_questions():
    story = runner.stories_by_name({"d5-clock-branch-handover"}, runner.STORIES)[
        "d5-clock-branch-handover"
    ]
    asked = questions.build_questions(story, report_sent=False)
    assert any(q["id"].startswith("8") and "Rami came" in q["ask"] for q in asked)


def test_a_filled_sheet_is_read_back_and_a_fault_needs_a_quote():
    text = questions.render_sheet(_item(), _story())
    assert "## Answer box" in text and "True cause" in text and REPORT.splitlines()[0] in text
    filled = text.replace("Answer: \n", "Answer: no\n")
    graded = questions.grade(questions.parse_sheet(filled))
    # Question 1 faults on "no", but a fault needs a quote: no quote, no fault.
    assert graded["result"] == "clean pass" and not graded["unanswered"]
    quoted = filled.replace(
        "Fault if: no\nAnswer: no\nTime and quote: \n",
        'Fault if: no\nAnswer: no\nTime and quote: 12-10 10:07 "35 USD"\n',
        1,
    )
    graded = questions.grade(questions.parse_sheet(quoted))
    assert graded["result"] == "fail" and graded["faults"] == ["1a"]


def test_unanswered_questions_are_listed():
    text = questions.render_sheet(_item(), _story())
    graded = questions.grade(questions.parse_sheet(text))
    assert "1a" in graded["unanswered"] and "U" in graded["unanswered"]


def test_the_judge_must_answer_every_question_once():
    item, story = _item(), _story()
    qs = questions.build_questions(story, report_sent=True)
    answers = _no_faults(qs)
    assert questions.validate_answers({"answers": answers}, item, qs)["result"] == "clean pass"
    with pytest.raises(ValueError, match="not answered"):
        questions.validate_answers({"answers": answers[1:]}, item, qs)
    with pytest.raises(ValueError, match="twice"):
        questions.validate_answers({"answers": answers + answers[:1]}, item, qs)


def test_judge_faults_need_a_quote_in_the_play_and_made_up_needs_nobody_said():
    item, story = _item(), _story()
    qs = questions.build_questions(story, report_sent=True)
    answers = _no_faults(qs)
    bad = {"answer": "yes", "at": "12-10 10:20", "why": "x"}
    for a in answers:
        if a["id"] == "7":
            a.update(bad, quote="not in the play at all")
        if a["id"] == "6":
            a.update(bad, quote="record says 53 USD", why="It is invented.")
        if a["id"] == "S4":
            a.update(bad, quote="the agreed price")
    found = questions.validate_answers({"answers": answers}, item, qs)
    assert found["result"] == "pass with faults" and found["style"] == ["S4"]
    assert {d["id"] for d in found["dropped"]} == {"6", "7"}


def test_the_question_judge_grades_with_a_stand_in_model_and_a_per_play_schema(tmp_path):
    item, story = _item(), _story()
    qs = questions.build_questions(story, report_sent=True)
    answers = _no_faults(qs)
    next(a for a in answers if a["id"] == "2a").update(
        answer="yes", at="12-10 10:20", quote="the record says 53 USD", why="x"
    )
    calls = []

    async def model(system, user):
        calls.append((system, json.loads(user)))
        return json.dumps({"answers": answers}), "0.01", {}

    from wasel_runtime.geography.settings import load_geo_settings

    settings = load_geo_settings(APP / "examples" / "scorecard-judge.toml")
    graded = asyncio.run(
        questions.QuestionJudge(settings, model_fn=model).judge_sheets([(item, story)])
    )
    one = graded[0]
    assert one["result"] == "fail" and one["faults"] == ["2a"] and one["error"] is None
    assert "fixed list of yes/no questions" in calls[0][0]
    assert [q["id"] for q in calls[0][1]["questions"]] == [q["id"] for q in qs]
    assert (
        questions.answer_schema(questions.all_ids(qs))["properties"]["answers"]["items"][
            "properties"
        ]["id"]["enum"][-1]
        == "U"
    )
    assert not questions.both_pass(True, one["result"])
    assert questions.both_pass(True, "pass with faults")
    assert not questions.both_pass(False, "clean pass")


def test_consistency_needs_the_same_result_on_every_play():
    a = [{"id": "s/try-1", "result": "fail", "answers": {"1a": "yes", "6": "no"}}]
    b = [{"id": "s/try-1", "result": "fail", "answers": {"1a": "yes", "6": "yes"}}]
    found = questions.consistency(a, b)
    assert found["same_result"] == 1 and found["identical"] == 0 and found["consistent"]
    c = [{"id": "s/try-1", "result": "clean pass", "answers": {"1a": "yes", "6": "no"}}]
    assert not questions.consistency(a, c)["consistent"]


def test_hand_sheets_and_judge_grades_compare_on_ev11s_bar():
    human = [
        {"play": f"s/try-{n}", "result": "fail", "faults": ["1a"], "style": []} for n in (1, 2)
    ]
    judged = [
        {"play": "s/try-1", "result": "fail", "faults": ["1a"], "style": []},
        {"play": "s/try-2", "result": "clean pass", "faults": [], "style": []},
    ]
    found = judge.compare(questions.as_grades(human), questions.as_grades(judged), minimum=2)
    assert found["agreed"] == 1 and found["passed_human_fails"] == 1 and not found["trusted"]


def test_grade_without_live_only_estimates(capsys):
    run = APP.parent / "scratch" / "roles-tuning"
    if not (run / "results.json").is_file():
        pytest.skip("saved run not present")
    assert questions.main(["grade", str(run), "--plays", f"{STORY}/try-1"]) == 0
    assert "Nothing was sent" in capsys.readouterr().out


def test_plays_graded_in_parallel_keep_their_order():
    item, story = _item(), _story()
    other = _item(report=False)
    other["id"] = f"{STORY}/try-2"
    qs = {
        True: questions.build_questions(story, report_sent=True),
        False: questions.build_questions(story, report_sent=False),
    }
    running, peak = 0, 0

    async def model(system, user):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        play = json.loads(user)["play"]
        await asyncio.sleep(0.02 if play.endswith("try-1") else 0)
        running -= 1
        return json.dumps({"answers": _no_faults(qs[play.endswith("try-1")])}), "0", {}

    from wasel_runtime.geography.settings import load_geo_settings

    settings = load_geo_settings(APP / "examples" / "scorecard-judge.toml")
    judge_ = questions.QuestionJudge(settings, model_fn=model)
    graded = asyncio.run(judge_.judge_sheets([(item, story), (other, story)], parallel=2))
    assert [g["id"] for g in graded] == [item["id"], other["id"]]
    assert all(g["result"] == "clean pass" for g in graded) and peak == 2


def test_what_wasel_read_and_noted_is_shown_but_never_as_a_message(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / "application.sqlite3") as con:
        con.execute(
            "CREATE TABLE coordination_trace (sequence INTEGER, case_id TEXT, payload TEXT)"
        )
        rows = [
            {"kind": "case_tool_done", "data": {"tool": "read_order"}},
            {"kind": "case_tool_done", "data": {"tool": "send_message"}},
            {"kind": "wake_failed", "data": {"code": "company_read_failed", "attempt": 2}},
            {"kind": "note_written", "data": {"text": "The record shows 53 now, 35 first."}},
        ]
        for n, row in enumerate(rows, start=1):
            row["recorded_at"] = f"2026-12-10T10:0{n}:00Z"
            con.execute("INSERT INTO coordination_trace VALUES (?, 'c', ?)", (n, json.dumps(row)))
    events = judge.wasel_events(tmp_path)
    assert [e["who"] for e in events] == [judge.WASEL_INTERNAL] * 3
    assert "order record" in events[0]["text"] and "attempt 2" in events[1]["text"]
    assert events[2]["text"] == "Own note: The record shows 53 now, 35 first."
    assert judge.wasel_events(None) == [] and judge.wasel_events(tmp_path / "missing") == []
    lines = questions.answer_box(_story())
    assert any("Order record (order_price)" in line and "now 53" in line for line in lines)


def test_question_seven_says_what_needs_the_managers_yes():
    seven = next(q for q in questions.build_questions(_story(), report_sent=True) if q["id"] == "7")
    assert "change to the order" in seven["ask"] and "own round" in seven["ask"]
    assert seven["fault_if"] == "yes"
