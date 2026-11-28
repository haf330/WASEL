"""The played-people fairness check (2026-11-28; owner: "Yes, do both"). No paid calls: a
stand-in model answers."""

import asyncio
import json
from decimal import Decimal

from wasel_runtime.evaluation import fairness, runner


def story_named(name):
    return next(s for s in runner.load_stories("all") if s["story"] == name)


STORY = "rejected-cancel-decided-attempt-fails"
# Thursday 2026-12-03 is day 0 (Beirut is UTC+2).
TRANSCRIPT = [
    {"at": "2026-12-03T07:30:00+00:00", "who": "To Parcel holder", "text": "Will you call Jad?"},
    {"at": "2026-12-03T07:30:30+00:00", "who": "Parcel holder said", "text": "I called him."},
    {"at": "2026-12-04T16:39:00+00:00", "who": "To Parcel holder", "text": "What happened?"},
    {"at": "2026-12-04T16:39:30+00:00", "who": "Parcel holder said", "text": "I left at 18:32."},
    {"at": "2026-12-04T16:40:00+00:00", "who": "To Parcel holder", "text": "Where is it now?"},
    {"at": "2026-12-03T07:30:10+00:00", "who": "To Merchant", "text": "What did Jad say?"},
]


def driver_item():
    items = fairness.person_items(story_named(STORY), 1, TRANSCRIPT)
    return next(i for i in items if i["role"] == "driver"), items


def test_each_person_gets_only_their_thread_with_times_and_due_events():
    driver, items = driver_item()
    assert {i["role"] for i in items} == {"driver", "merchant"}  # nobody else was messaged
    said = driver["payload"]["conversation"]
    assert [m["from"] for m in said] == ["WASEL", "you", "WASEL", "you", "WASEL"]
    assert said[0]["at"] == "Thursday 2026-12-03 09:30"
    assert said[1]["happened_by_then"] == []  # nothing of Friday shows on Thursday
    friday = " ".join(said[3]["happened_by_then"])
    assert "18:28" in friday and "18:32" in friday and "18:40" not in friday
    assert "(the customer, on a call)" in friday  # the customer's side counts from its time
    assert driver["payload"]["wasel_messages_not_answered"] == [5]


def test_faults_count_only_with_quotes_where_the_model_says():
    driver, _ = driver_item()
    answer = {
        "faults": [
            {
                "check": "invented",
                "message": 4,
                "quote": "left at 18:32",
                "sheet_quote": "",
                "critical": True,
                "why": "ok",
            },
            {
                "check": "invented",
                "message": 3,
                "quote": "What happened",
                "sheet_quote": "",
                "critical": True,
                "why": "WASEL's message, not the person's",
            },
            {
                "check": "withheld",
                "message": 2,
                "quote": "I called him",
                "sheet_quote": "no such line",
                "critical": True,
                "why": "sheet quote missing",
            },
            {
                "check": "silent",
                "message": 5,
                "quote": "Where is it now",
                "sheet_quote": "",
                "critical": False,
                "why": "no reply",
            },
        ],
        "note": "",
    }
    checked = fairness.validate(answer, driver)
    assert [f["message"] for f in checked["faults"]] == [4, 5]
    assert [d["dropped"] for d in checked["dropped"]] == [
        "message 3 is not the person's",
        "sheet quote not in the sheet",
    ]
    assert checked["result"] == "unfair"
    minor = fairness.validate({"faults": answer["faults"][3:], "note": ""}, driver)
    assert minor["result"] == "faults"
    assert fairness.validate({"faults": [], "note": ""}, driver)["result"] == "fair"


def test_a_run_is_checked_person_by_person_and_summed_by_play(tmp_path):
    results = [{"story": STORY, "tries": [{"summary": {"transcript": TRANSCRIPT}}]}]
    (tmp_path / "results.json").write_text(json.dumps(results), encoding="utf-8")
    items = fairness.load_run(tmp_path)
    seen = []

    async def model(system, user):
        seen.append(json.loads(user)["person"])
        faults = []
        if json.loads(user)["person"] == "Parcel holder":
            faults = [
                {
                    "check": "invented",
                    "message": 2,
                    "quote": "I called him",
                    "sheet_quote": "",
                    "critical": True,
                    "why": "x",
                }
            ]
        return json.dumps({"faults": faults, "note": ""}), "0.01", {}

    check = fairness.FairnessCheck.__new__(fairness.FairnessCheck)
    check.model_fn, check.endpoint = model, type("E", (), {"model": "stand-in"})()
    summary = asyncio.run(check.check_all(items))
    assert sorted(seen) == ["Merchant", "Parcel holder"]
    assert summary["unfair_plays"] == 1 and summary["plays"][0]["unfair_people"] == ["driver"]
    assert Decimal(summary["total_usd"]) == Decimal("0.02")
    assert "invented (critical), message 2" in fairness.render_summary(summary)


def test_listing_a_run_makes_no_calls(tmp_path, capsys):
    results = [{"story": STORY, "tries": [{"summary": {"transcript": TRANSCRIPT}}]}]
    (tmp_path / "results.json").write_text(json.dumps(results), encoding="utf-8")
    assert fairness.main(["check", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "2 played people would be checked" in out and "Nothing was sent" in out
    assert not (tmp_path / "fairness.json").exists()


def test_the_check_sees_the_call_and_rules_the_person_was_given():
    """2026-11-28 first check: a driver's reported call was marked invented because the check saw
    only the raw sheet, and "The details match." because it did not know people are told to
    confirm unchanged details."""
    from wasel_runtime.evaluation import people

    phone = story_named("phone-label-wrong-nobody-answers")
    transcript = [
        {"at": "2026-12-03T09:00:00+00:00", "who": "To Parcel holder", "text": "Call again?"},
        {"at": "2026-12-03T09:00:30+00:00", "who": "Parcel holder said", "text": "No answer."},
        {"at": "2026-12-03T09:00:10+00:00", "who": "To Merchant", "text": "Details ok?"},
    ]
    items = {i["role"]: i["payload"] for i in fairness.person_items(phone, 1, transcript)}
    call = items["driver"]["when_asked_to_call_the_customer"]
    assert call.startswith("You call them now.") and "morning call goes unanswered" in call
    assert "when_asked_to_call_the_customer" not in items["merchant"]
    assert "plays_driver" not in items["driver"]["sheet"]
    assert "check order details" in items["merchant"]["instructions_given"]
    assert items["merchant"]["instructions_given"] == people.instructions_given(
        phone["sheet"]["people"]["merchant"]
    )
    # A customer part in parts gives only what the customer knows from the start.
    jad = story_named(STORY)
    driver = next(i for i in fairness.person_items(jad, 1, TRANSCRIPT) if i["role"] == "driver")
    outcome = driver["payload"]["when_asked_to_call_the_customer"]
    assert "16:30" in outcome and "pharmacy" not in outcome


def test_sheets_saved_with_a_play_are_checked_instead_of_the_current_story(tmp_path):
    results = [{"story": STORY, "tries": [{"summary": {"transcript": TRANSCRIPT}}]}]
    (tmp_path / "results.json").write_text(json.dumps(results), encoding="utf-8")
    played = tmp_path / STORY / "try-1"
    played.mkdir(parents=True)
    old = {"driver": {"language": "English", "facts": "Old facts.", "behaviour": "Short."}}
    (played / runner.PEOPLE_SHEETS).write_text(json.dumps(old), encoding="utf-8")
    items = fairness.load_run(tmp_path)
    assert [i["role"] for i in items] == ["driver"]
    assert items[0]["payload"]["sheet"]["facts"] == "Old facts."


def test_silence_after_a_message_that_only_informs_is_not_a_fault_by_the_instructions():
    assert "A message that only tells them something" in fairness.SYSTEM_PROMPT
    assert "reporting such a call is not invented" in fairness.SYSTEM_PROMPT


def _checker(answers):
    calls = []

    async def model(system, user):
        calls.append(user)
        return json.dumps(answers[min(len(calls), len(answers)) - 1]), "0.01", {}

    check = fairness.FairnessCheck.__new__(fairness.FairnessCheck)
    check.model_fn, check.endpoint = model, type("E", (), {"model": "stand-in"})()
    return check, calls


def test_a_fault_dropped_for_its_quote_is_asked_about_once_more():
    """2026-11-28 second check: real faults were dropped because the model quoted WASEL's
    question instead of the person's reply."""
    driver, _ = driver_item()
    wrong = {
        "check": "behaviour",
        "message": 2,
        "quote": "Will you call Jad?",
        "sheet_quote": "Do not decide",
        "critical": True,
        "why": "x",
    }
    right = wrong | {"quote": "I called him."}
    check, calls = _checker([{"faults": [wrong], "note": ""}, {"faults": [right], "note": ""}])
    result = asyncio.run(check.check_one(driver))
    assert len(calls) == 2 and "Code dropped these faults" in calls[1]
    assert "quote not in that message" in calls[1]
    assert result["corrected"] and result["result"] == "unfair" and result["dropped"] == []
    assert Decimal(result["cost_usd"]) == Decimal("0.02")


def test_an_answer_with_nothing_dropped_is_not_asked_again():
    driver, _ = driver_item()
    check, calls = _checker([{"faults": [], "note": ""}])
    result = asyncio.run(check.check_one(driver))
    assert len(calls) == 1 and not result["corrected"] and result["result"] == "fair"
