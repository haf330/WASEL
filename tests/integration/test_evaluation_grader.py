"""The scorecard's wording grader and model-played people in the app, offline (moved from the
workspace, 2026-11-21): a fake transport stands in for OpenRouter."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from wasel_runtime.evaluation import grader, runner
from wasel_runtime.evaluation import people as played
from wasel_runtime.geography.settings import load_geo_settings

APP = Path(__file__).resolve().parents[2]


def _all_pass_grade(reason: str = "No listed fault applies.") -> dict:
    return {mark: {"reason": reason, "fault": "none"} for mark in grader.MARKS}


def _mock_openrouter_response(
    grade_obj: dict | str,
    *,
    model: str = "anthropic/claude-sonnet-5.5",
    provider: str = "Google",
    cost: str = "0.0062",
    prompt_tokens: int = 1420,
    completion_tokens: int = 240,
) -> dict:
    content = grade_obj if isinstance(grade_obj, str) else json.dumps(grade_obj, ensure_ascii=False)
    return {
        "model": model,
        "provider": provider,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost": cost,
        },
    }


def _temp_settings(tmp_path: Path):
    copy = runner.settings_copy(APP / "examples/scorecard-grader.toml", tmp_path, "grader.toml")
    return load_geo_settings(copy)


def test_openrouter_transport_enforces_zdr_schema_and_records_cost(tmp_path):
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(200, json=_mock_openrouter_response(_all_pass_grade()))

    transport = httpx.MockTransport(handler)
    settings = _temp_settings(tmp_path)
    wg = grader.WordingGrader(settings, transport=transport, api_key="test-key")
    item = {
        "id": "M06",
        "source": "R193 #4",
        "story": "d5-delay-number-needs-change",
        "try": None,
        "recipient": "Branch Manager",
        "kind": "Short report",
        "expected_lang": "English",
        "context": (
            "Driver said stranger answered 03 111222; merchant said correct number is 03 112222."
        ),
        "must_say": ["Suggests correcting it with approval"],
        "must_not_say": ["The record is already corrected"],
        "prior_messages": [],
        "text": "What happened: Merchant mistyped the phone. Record still shows 03 111222.",
    }
    summary = asyncio.run(wg.grade_all([item]))
    assert len(captured) == 1
    req = captured[0]
    assert req["model"] == "anthropic/claude-sonnet-5.5"
    assert req["provider"]["only"] == ["google-vertex/global"]
    assert req["provider"]["allow_fallbacks"] is False
    assert req["provider"]["require_parameters"] is True
    assert req["provider"]["zdr"] is True
    assert req["provider"]["data_collection"] == "deny"
    assert req["reasoning"] == {"effort": "low"}
    assert req["response_format"]["type"] == "json_schema"
    assert req["response_format"]["json_schema"]["strict"] is True
    assert summary["all_four_passed"] == 1
    assert summary["total_usd"] == "0.0062"
    assert summary["prompt_tokens"] == 1420
    assert summary["completion_tokens"] == 240
    assert wg.ledger.reserved_usd > 0


def test_malformed_model_json_retries_once_and_records_error_without_crashing(tmp_path):
    responses = [
        _mock_openrouter_response("{not valid json"),
        _mock_openrouter_response(_all_pass_grade("Recovered on retry.")),
        _mock_openrouter_response({"says_what_it_must": {"passed": "yes", "reason": "bad type"}}),
        _mock_openrouter_response({"says_what_it_must": {"passed": "yes", "reason": "still bad"}}),
    ]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        resp = responses[calls["n"]]
        calls["n"] += 1
        return httpx.Response(200, json=resp)

    wg = grader.WordingGrader(
        _temp_settings(tmp_path), transport=httpx.MockTransport(handler), api_key="k"
    )
    base_item = {
        "source": "test",
        "story": "s",
        "try": None,
        "recipient": "Driver",
        "kind": "Follow-up",
        "expected_lang": "English",
        "context": "ctx",
        "must_say": [],
        "must_not_say": [],
        "prior_messages": [],
        "text": "Could you tell me what happened?",
    }
    items = [base_item | {"id": "A"}, base_item | {"id": "B"}]
    summary = asyncio.run(wg.grade_all(items))
    assert calls["n"] == 4
    assert summary["messages_total"] == 2
    assert summary["messages_graded"] == 1
    assert summary["errors"] == 1
    assert summary["results"][0]["all_passed"] is True
    assert summary["results"][1]["marks"] is None
    assert summary["results"][1]["all_passed"] is False
    assert summary["results"][1]["error"]


def test_prompt_is_the_closed_checklist_file_with_every_fault_code():
    """Owner, 2026-11-21: a clear rubric that is hard to deviate from."""
    prompt = grader.PROMPT_FILE.read_text(encoding="utf-8")
    assert grader.SYSTEM_PROMPT == prompt
    assert "fails only if at least one listed fault clearly applies" in prompt
    for codes in grader.FAULT_CODES.values():
        for code in codes:
            assert f"| {code} |" in prompt, code
    assert grader.RUBRIC_VERSION == "2026-11-21-v2.1"


def test_the_fault_code_decides_the_mark_and_must_be_the_marks_own():
    """2026-11-21 v2 run: the grader wrote "no listed fault applies" yet marked a fail. Now the
    reason comes first and the mark passes exactly when the fault is "none"."""
    grade = _all_pass_grade()
    grade["clear_and_polite"] = {"reason": '"the manager" said to the manager.', "fault": "C2"}
    marks = grader.validate_grade(grade)
    assert marks["clear_and_polite"] == {
        "passed": False,
        "reason": '"the manager" said to the manager.',
        "fault": "C2",
    }
    assert marks["right_language"] == {"passed": True, "reason": "No listed fault applies."}
    for fault in ("S1", "C9", "", None):
        bad = _all_pass_grade() | {"clear_and_polite": {"reason": "x", "fault": fault}}
        with pytest.raises(ValueError, match="fault codes"):
            grader.validate_grade(bad)
    schema = grader.GRADE_SCHEMA["properties"]["clear_and_polite"]
    assert list(schema["properties"]) == ["reason", "fault"]
    assert schema["properties"]["fault"]["enum"][-1] == "none"


def test_played_people_give_every_relevant_fact_and_never_repeat_a_decision():
    """2026-11-21 baseline: people withheld or denied facts their sheet gives."""
    prompt = played.PROMPT
    assert "give every fact in what you know that bears on that matter" in prompt
    assert "Say you do not know only for things what you know does not cover" in prompt
    assert "answer only what you know covers" not in prompt
    assert "repeat a decision you already gave" in prompt and "Never make up a fact" in prompt
    # Owner, 2026-11-27: a sheet may give a decision for a later report; each answers its own.
    assert "report it names" in prompt and "first report only" not in prompt
    # 2026-11-21 runs: merchants said "I can't ask them", which no sheet says.
    assert "Never invent that you cannot do something" in prompt
    # 2026-11-21 rerun: sheets rarely cover the details check, and "I can't confirm" replies
    # sent the agent chasing details nobody disputed.
    assert "say they\n  match what you have" in prompt and "Do not say you cannot confirm" in prompt


def test_a_sheets_behaviour_comes_before_giving_every_fact():
    """2026-11-22 app confirmation run: the evasive driver of parcel-never-with-driver told
    everything in the first reply, because "give every fact" outweighed the sheet's behaviour,
    so the story no longer tested probing."""
    prompt = played.PROMPT
    first = prompt.index("How you behave comes first")
    assert first < prompt.index("give every fact in what you know")
    assert "even against the rule below" in prompt


def test_played_people_read_sheet_times_from_the_day_the_facts_describe():
    """2026-11-21: a driver told "tomorrow at 10:00" denied it the next day, reading
    "tomorrow" from now."""
    people = played.ModelPeople.__new__(played.ModelPeople)  # no settings, no calls
    people.replies = 0
    prompts = []

    async def call(system, user):
        prompts.append(system)
        return {"reply": "ok"}

    people._call = call
    sheet = {"language": "English", "facts": "Tomorrow at 10:00 you call.", "behaviour": "Short."}
    begun = "Thursday 2026-11-26 10:15"
    asyncio.run(people.answer("Driver", sheet, [], "Friday 2026-11-27 10:30", known_on=begun))
    asyncio.run(people.answer("Driver", sheet, [], "Friday 2026-11-27 10:30"))
    assert "true at Thursday 2026-11-26 10:15" in prompts[0] and "not from now" in prompts[0]
    assert "has happened once that time is" in prompts[0]
    assert "situation when the conversation starts" in prompts[1]


def test_a_driver_with_a_customer_part_can_report_a_requested_call():
    """Owner, 2026-11-24: played drivers answered "I haven't called yet" to every requested call
    because no story said what the customer would answer."""
    people = played.ModelPeople.__new__(played.ModelPeople)
    people.replies = 0
    prompts = []

    async def call(system, user):
        prompts.append(system)
        return {"reply": "ok"}

    people._call = call
    sheet = {"language": "English", "facts": "Nobody was home.", "behaviour": "Short."}
    asyncio.run(people.answer("Driver", sheet, [], "Thursday 2026-11-26 12:30"))
    with_customer = sheet | {"customer": "I will be home after 17:00 today."}
    asyncio.run(people.answer("Driver", with_customer, [], "Thursday 2026-11-26 12:30"))
    assert "call the customer" not in prompts[0]
    assert "If WASEL asks you to call the customer, you call them now" in prompts[1]
    assert "I will be home after 17:00 today." in prompts[1]


def test_only_the_driver_sheet_gets_the_stories_customer_part():
    from wasel_runtime.evaluation.session import StorySession

    session = StorySession.__new__(StorySession)
    session.sheet = {
        "people": {"driver": {"facts": "a"}, "merchant": {"facts": "b"}},
        "customer": "Home after 17:00.",
    }
    sheets = session.sheets()
    assert sheets["driver"]["customer"] == "Home after 17:00."
    assert "customer" not in sheets["merchant"] and "customer" not in sheets
    session.sheet = {"people": {"driver": {"facts": "a"}}}
    assert "customer" not in session.sheets()["driver"]


def test_an_empty_reply_from_a_played_person_is_retried(monkeypatch):
    """2026-11-24 run: one empty provider reply for a played driver ended the whole run."""
    from wasel_core.geography.execution import DependencyFailure

    people = played.ModelPeople.__new__(played.ModelPeople)
    calls = []

    async def once(system, user):
        calls.append(1)
        if len(calls) == 1:
            raise DependencyFailure("invalid_model_response")
        return {"reply": "ok"}

    async def no_pause(_):
        return None

    people._call_once = once
    monkeypatch.setattr(played.asyncio, "sleep", no_pause)
    assert asyncio.run(people._call("s", "u")) == {"reply": "ok"}
    assert len(calls) == 2


def test_a_played_person_falls_back_to_the_next_candidate_provider(tmp_path, monkeypatch):
    """2026-11-24 run: the first route was unavailable while the next one worked, and
    ModelPeople used only candidates[0]. Since 2026-11-24 OpenAI is first, then Azure."""
    from decimal import Decimal

    from wasel_runtime.geography.usage import UsageLedger

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    path = runner.settings_copy(
        APP / "examples/coordination-decision.toml", tmp_path, "coordination-decision.toml"
    )
    loaded = load_geo_settings(path)
    UsageLedger.initialize(loaded.usage_ledger, loaded.total_usage_usd)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["provider"]["only"])
        if len(seen) == 1:
            return httpx.Response(503, json={"error": {"code": 503, "message": "unavailable"}})
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-6-luna",
                "provider": "Azure",
                "choices": [{"finish_reason": "stop", "message": {"content": '{"reply": "ok"}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001},
            },
        )

    people = played.ModelPeople(path, transport=httpx.MockTransport(handler))
    people.settings = people.settings.model_copy(
        update={"limits": people.settings.limits.model_copy(update={"model_retries": 0})}
    )
    assert asyncio.run(people._call_once("s", "u")) == {"reply": "ok"}
    assert seen == [["openai"], ["azure"]]
    assert people.cost == Decimal("0.0001")


def test_report_specific_points_grade_only_their_own_report():
    """Owner, 2026-11-27: the first report is never graded against facts learned later."""
    story = {
        "expected": {
            "must_say": [
                "Both attempts were in the morning",
                {"report": 2, "say": "He stepped out"},
            ],
            "must_not_say": [{"report": 1, "say": "The attempt failed"}],
        }
    }
    short = 'What happened: …\nReply "details" for the full report.'
    transcript = [
        {"at": "1", "who": "To Branch Manager", "text": short},
        {"at": "2", "who": "To Branch Manager", "text": "WASEL report for order 1 …"},
        {"at": "3", "who": "To Branch Manager", "text": "Update: the driver is on his way."},
        {"at": "4", "who": "To Branch Manager", "text": short},
    ]
    items = grader._items_from_transcript(
        transcript, source_prefix="s", story_name="s", try_num=1, story_doc=story
    )
    first, full, update, second = items
    assert first["must_say"] == ["Both attempts were in the morning"]
    assert first["must_not_say"] == ["The attempt failed"]
    assert full["must_say"] == first["must_say"] and full["must_not_say"] == ["The attempt failed"]
    assert (
        update["must_say"] == ["Both attempts were in the morning"] and not update["must_not_say"]
    )
    assert second["must_say"] == ["Both attempts were in the morning", "He stepped out"]
    assert not second["must_not_say"]


# Loop rework, played people (owner, 2026-11-28: "Yes, start with 5"): sheets in parts, with
# state and time kept by code.

LAYERED = {
    "language": "English",
    "knows": ["You have the parcel."],
    "when_asked": [
        {"id": "slot", "about": "when you can come back", "do": "Yes, at 17:30 today."},
    ],
    "later": [{"at": "1 18:28", "what": "You reached the house; nobody answered."}],
    "behaviour": "Short.",
}


def _stub_people(reply):
    people = played.ModelPeople.__new__(played.ModelPeople)  # no settings, no calls
    people.replies, people.last_used = 0, ()
    prompts = []

    async def call(system, user, schema=played.SCHEMA):
        prompts.append({"system": system, "user": user, "schema": schema})
        return reply

    people._call = call
    return people, prompts


def test_a_sheet_in_parts_offers_what_is_not_done_and_keeps_what_is():
    people, prompts = _stub_people({"reply": "Yes, 17:30.", "used": ["slot", "invented"]})
    sheet = LAYERED | {"later": []}
    asyncio.run(people.answer("Driver", sheet, [], "Thursday 2026-12-03 12:15"))
    # An id the sheet does not offer is dropped; a used item is kept as it read then.
    assert [item["id"] for item in people.last_used] == ["slot"]
    first = prompts[0]["system"]
    assert "[slot] When asked about when you can come back: Yes, at 17:30 today." in first
    assert prompts[0]["schema"] is played.LAYERED_SCHEMA
    asyncio.run(
        people.answer("Driver", sheet, [], "Thursday 2026-12-03 12:20", done=people.last_used)
    )
    second = prompts[1]["system"]
    offered = second.split("What you do or say only when")[1].split("What you have already")[0]
    assert "[slot]" not in offered
    assert "[slot] when you can come back: Yes, at 17:30 today." in second.split("already")[1]


def test_a_driver_in_parts_can_call_the_customer_only_as_the_story_says():
    people, prompts = _stub_people({"reply": "ok", "used": []})
    driver = LAYERED | {"later": [], "plays_driver": True}
    asyncio.run(people.answer("Driver", driver, [], "Thursday 2026-12-03 12:15"))
    asyncio.run(people.answer("Driver", driver | {"customer": "Home after 17:00."}, [], "Thursday"))
    assert "[call_customer]" in prompts[0]["system"] and played.NO_CALL in prompts[0]["system"]
    assert "The customer's side of that call: Home after 17:00." in prompts[1]["system"]
    merchant = LAYERED | {"later": []}
    asyncio.run(people.answer("Merchant", merchant, [], "Thursday"))
    assert "[call_customer]" not in prompts[2]["system"]


def test_the_session_hides_later_events_until_their_time_and_records_what_was_done():
    from datetime import timedelta

    from wasel_runtime.evaluation.session import StorySession, story_day, story_moment

    session = StorySession.__new__(StorySession)
    day = story_day(datetime.now(UTC))
    session.started = story_moment(day, "0 12:15")
    before = session.sheet_now(LAYERED, story_moment(day, "1 18:27"))
    after = session.sheet_now(LAYERED, story_moment(day, "1 18:28") + timedelta(minutes=1))
    assert before["later"] == []
    assert after["later"][0]["what"] == "You reached the house; nobody answered."
    assert after["later"][0]["at"].endswith("18:28") and after["later"][0]["at"].startswith(
        "Friday"
    )
    paragraph = {"facts": "a", "behaviour": "b", "language": "English"}
    assert session.sheet_now(paragraph, session.started) is paragraph


def test_a_person_in_parts_reads_each_message_with_its_time():
    from datetime import timedelta

    from wasel_runtime.evaluation.session import _ago

    assert _ago(timedelta(seconds=20)) == "just now"
    assert _ago(timedelta(hours=2, minutes=10)) == "2h 10m ago"
    assert _ago(timedelta(days=1, minutes=5)) == "1d 5m ago"


def test_every_story_sheet_in_parts_is_well_formed():
    stories = runner.load_stories("all")
    layered = 0
    for story in stories:
        for role, sheet in story["sheet"]["people"].items():
            assert played.sheet_problems(sheet) == [], (story["story"], role)
            layered += played.layered(sheet)
            for event in sheet.get("later", ()):
                int(event["at"].split()[0])
    assert layered >= 5


def test_a_customer_part_in_parts_tells_a_call_only_what_has_happened():
    """2026-11-28 play: a Thursday call let the driver tell the customer's Friday pharmacy trip,
    because the story's customer part was one paragraph."""
    from wasel_runtime.evaluation.session import StorySession, story_day, story_moment

    session = StorySession.__new__(StorySession)
    day = story_day(datetime.now(UTC))
    session.started = story_moment(day, "0 09:30")
    driver = LAYERED | {
        "customer": {
            "knows": ["You are home after 17:00."],
            "later": [{"at": "1 18:25", "what": "You went to the pharmacy."}],
        }
    }
    thursday = session.sheet_now(driver, story_moment(day, "0 10:00"))["customer"]
    friday = session.sheet_now(driver, story_moment(day, "1 18:30"))["customer"]
    assert thursday == "You are home after 17:00."
    assert "pharmacy" in friday and friday.startswith("You are home after 17:00.")


def test_a_customer_part_in_parts_is_only_used_with_a_driver_in_parts():
    for story in runner.load_stories("all"):
        sheet = story["sheet"]
        if isinstance(sheet.get("customer"), dict):
            assert played.layered(sheet["people"]["driver"]), story["story"]
            for event in sheet["customer"].get("later", ()):
                assert event["what"] and len(event["at"].split()) == 2


def test_a_done_call_shows_what_it_gave_then_and_can_be_made_again():
    """2026-11-28 replay: after a Thursday call, the Friday driver told the customer's Friday
    events unasked, because "already done" showed the customer's side as it read on Friday."""
    people, prompts = _stub_people({"reply": "ok", "used": ["call_customer"]})
    driver = LAYERED | {"later": [], "plays_driver": True, "customer": "Home after 17:00."}
    asyncio.run(people.answer("Driver", driver, [], "Thursday"))
    thursday = people.last_used
    friday = driver | {"customer": "Home after 17:00. 18:35: you messaged the shop."}
    asyncio.run(people.answer("Driver", friday, [], "Friday", done=thursday))
    done = prompts[1]["system"].split("What you have already done or said in this chat:")[1]
    offered = prompts[1]["system"].split("What you do or say only when")[1].split("already")[0]
    assert "Home after 17:00." in done and "18:35" not in done
    assert "[call_customer]" in offered and "18:35" in offered


def test_a_message_that_brings_what_a_person_waited_for_is_answered():
    """2026-11-28 replay: the manager asked for a fact, got it in a plain-looking update, and
    sent nothing, so the case never reached a decision."""
    assert "brings nothing\n   you were waiting for" in played.LAYERED_PROMPT
    assert "When it gives what you said you needed" in played.LAYERED_PROMPT
