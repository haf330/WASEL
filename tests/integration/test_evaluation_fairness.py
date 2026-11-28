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
