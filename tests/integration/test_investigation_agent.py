"""The case investigator, offline: scripted models, a simulated order and typed replies.

Moved with the agent from the workspace open experiment (owner, 2026-11-14). Models are scripted, so
these check mechanics and wording, not reasoning quality.
"""

import asyncio
import json

import investigation_support as tool
import pytest

from wasel_core.coordination.investigation import agent as inv
from wasel_core.coordination.investigation import base
from wasel_core.coordination.investigation.agent import case_file_content
from wasel_core.geography.execution import GeographicLimits

SCENARIO = "no-answer-bad-hour"


class Script:
    def __init__(self, default=None):
        self.replies, self.seen, self.default = [], [], default

    async def complete(self, messages, context):
        self.seen.append(case_file_content(messages))
        if self.replies:
            reply = self.replies.pop(0)
        elif self.default is not None:
            reply = self.default(len(self.seen)) if callable(self.default) else self.default
        else:
            raise AssertionError("No scripted reply left")
        return json.dumps(reply, ensure_ascii=False)


class Models:
    def __init__(self):
        self.m = {name: Script() for name in inv.SCHEMAS}
        self.m["read_confirmation"].default = {"status": "confirmed", "corrections": []}
        self.m["read_commitment"].default = {"kind": "commitment", "why": "Scripted."}
        self.m["write_message"].default = lambda n: {
            "text": f"A message {n}.",
            "arabic_text": f"رسالة {n}.",
        }
        self.m["translate"].default = lambda n: {"arabic_text": f"ترجمة {n}"}

    def factory(self, store, messaging, company, policy, clock):
        return inv.investigation_coordinator(
            store,
            messaging,
            company,
            policy,
            clock,
            actor_reference=tool.ACTOR,
            calls=inv.ModelCalls(self.m),
            limits=GeographicLimits(model_attempts=500, total_seconds=600),
            allowance=None,
        )

    def queue(self, name, *replies):
        self.m[name].replies.extend(replies)


def step(next_step, notes=(), ledger=(), **fields):
    return {
        "notes": list(notes) or [{"text": "Nothing known yet.", "kind": "unknown", "refs": []}],
        "ledger": list(ledger),
        "thinking": "Scripted thinking.",
        "next": next_step,
        **fields,
    }


def ask(to, question, kind="question", about="what happened"):
    return {
        "to": to,
        "kind": kind,
        "about": about,
        "question": question,
        "answers": [
            {"answer": "Yes.", "changes": "cause", "how": "Scripted."},
            {"answer": "No.", "changes": "nothing", "how": "Scripted."},
        ],
    }


REPORT = {
    "problem_clear": True,
    "record_and_rejection": "No Answer recorded; the merchant asked to try again.",
    "driver_account": "Called twice around 10am, no answer.",
    "customer_account": "Unknown: the merchant was not asked.",
    "cause": "Calls at 10am; the customer cannot take calls before 5pm.",
    "this_trip": "Ruled out: the driver passes only in the morning.",
    "requests_and_results": "None",
    "limits": "Customer: calls only after 5pm. Driver: mornings only.",
    "decision_needed": "How to deliver given the two limits.",
    "suggestion": "Arrange a delivery the two limits allow.",
    "if_no_response": None,
}


@pytest.fixture
def models():
    return Models()


def started(tmp_path, models, *steps):
    play = tool.CasePlay(tool.find_case(SCENARIO), tmp_path / "state", models.factory)
    models.queue("decide", *steps)
    asyncio.run(play.open_case())
    return play


def sent_to(play, label):
    return [entry["text"] for entry in play.transcript() if entry["who"] == f"To {label}"]


def numbers(seen, text):
    return [m["number"] for m in seen["messages"] if m.get("text") == text]


@pytest.mark.parametrize("check", ["order_details", "order_steps", "earlier_cases"])
def test_successful_checks_are_reused_across_wakes(tmp_path, models, monkeypatch, check):
    calls = []
    original = inv.CaseInvestigator._run

    async def counted(self, tools, action):
        calls.append(action.tool)
        return await original(self, tools, action)

    monkeypatch.setattr(inv.CaseInvestigator, "_run", counted)
    play = started(
        tmp_path,
        models,
        step("check", check=check),
        step("check", check=check),
        step("ask", ask=[ask("merchant", "What happened?")]),
        step("wait"),
    )
    models.queue("decide", step("check", check=check), step("wait"))
    asyncio.run(play.reply("merchant", "I am not sure."))
    assert calls.count(base.CHECK_TOOLS[check]) == 1
    assert check in models.m["decide"].seen[-1]["tool_results"]


@pytest.mark.parametrize("check", ["order_details", "order_steps", "earlier_cases"])
def test_a_stated_reason_refreshes_the_saved_result(tmp_path, models, monkeypatch, check):
    calls = []
    original = inv.CaseInvestigator._run

    async def counted(self, tools, action):
        if action.tool == base.CHECK_TOOLS[check]:
            calls.append(action.tool)
            return {"read": len(calls)}, []
        return await original(self, tools, action)

    monkeypatch.setattr(inv.CaseInvestigator, "_run", counted)
    play = started(
        tmp_path,
        models,
        step("check", check=check),
        # R177: a second read in the same turn shows nothing new and is refused.
        step("check", check=check, refresh_reason="Check again."),
        step("ask", ask=[ask("merchant", "What happened?")]),
        step("wait"),
    )
    assert len(calls) == 1
    assert "already read" in models.m["decide"].seen[2]["not_done"][0]
    assert models.m["decide"].seen[2]["tool_results_read_at"][check]
    models.queue(
        "decide",
        step("check", check=check, refresh_reason="Staff say the order record changed."),
        step("check", check=check, refresh_reason="  "),
        step("wait"),
    )
    asyncio.run(play.reply("merchant", "Staff changed the order record."))
    assert len(calls) == 2
    assert models.m["decide"].seen[-1]["tool_results"][check] == {"read": 2}
    events = [e for e in play._trace() if e.kind == "open_check"]
    assert events[1].data["refresh_reason"] == "Staff say the order record changed."
    assert events[2].data["reused"] is True


def test_a_refused_check_can_be_retried_without_a_refresh_reason(tmp_path, models, monkeypatch):
    calls = []
    original = inv.CaseInvestigator._run

    async def refused_once(self, tools, action):
        if action.tool == "read_order_details":
            calls.append(action.tool)
            if len(calls) == 1:
                return None, ["Temporarily unavailable."]
            return {"found": True}, []
        return await original(self, tools, action)

    monkeypatch.setattr(inv.CaseInvestigator, "_run", refused_once)
    started(
        tmp_path,
        models,
        step("check", check="order_details"),
        step("check", check="order_details"),
        step("check", check="order_details"),
        step("wait"),
    )
    assert len(calls) == 2
    assert "order_details" not in models.m["decide"].seen[1]["tool_results"]
    assert models.m["decide"].seen[-1]["tool_results"]["order_details"] == {"found": True}


def test_questions_go_out_as_the_decider_wrote_them(tmp_path, models):
    play = started(
        tmp_path,
        models,
        step("check", check="order_details"),
        step(
            "ask",
            ask=[
                ask("parcel_holder", "What happened when you tried to deliver it?"),
                ask("merchant", "What did the customer tell you about it?"),
            ],
        ),
        step("wait"),
    )
    [holder], [merchant] = sent_to(play, "Parcel holder"), sent_to(play, "Merchant")
    # Code adds the order number and the details to confirm; the question itself is unchanged.
    assert (
        "Please check the order details" in holder
        and "What happened when you tried to deliver it?" in holder
    )
    assert "What did the customer tell you about it?" in merchant
    # No writer rewords a question: only a translation for the person whose language is not known
    # yet.
    assert models.m["write_message"].seen == []
    assert [s["text"] for s in models.m["translate"].seen] == [
        "What happened when you tried to deliver it?"
    ]
    assert "ترجمة" in holder
    seen = models.m["decide"].seen
    assert (
        seen[0]["playbook"]["recorded_reason"] == "No Answer لم يرد"
        and "order_details" in seen[1]["tool_results"]
    )
    assert [q["id"] for q in seen[-1]["questions_asked"]] == ["Q1", "Q2"]
    assert seen[-1]["questions_asked"][0] | {} == {
        **seen[-1]["questions_asked"][0],
        "replied": False,
    }
    assert all(view["role_limits"] == inv.ROLE_LIMITS for view in seen)


@pytest.mark.parametrize("reason", [None, "Unlisted reason", *inv.PLAYBOOK["reasons"]])
def test_the_playbook_is_cause_based_and_readable(reason):
    # Owner, 2026-11-13: causes with their tests and plain-English conditions, after R139.
    import re

    book = inv.playbook_for(reason)
    assert book["recorded_reason"] == reason and "Once a cause is established" in book["note"]
    assert [item["id"] for item in book["first"]] == ["E0"]
    assert {item["tool"] for item in book["checks"]} == {"order_details", "earlier_cases"}
    ids = [cause["id"] for cause in book["possible_causes"]]
    assert len(ids) == len(set(ids)) and {"C_NO_ATTEMPT", "C_NO_PARCEL"} <= set(ids)
    for cause in book["possible_causes"]:
        for test in cause["tests"]:
            assert test["who"] in ("parcel_holder", "merchant")
            # Conditions are plain words, not item codes such as "E5 is no".
            assert not re.search(r"\b[A-Z]\d+\b", test.get("only_when", "")), test
    asked = {test["id"] for cause in book["possible_causes"] for test in cause["tests"]}
    assert not ({"C2", "H3", "E6", "F1", "F3", "F4", "F5", "F6", "F7"} & asked)
    assert [topic["id"] for topic in book["report_topics_only"]] == ["C2"]
    assert sorted(inv.PLAYBOOK["reasons"]) == [
        "No Answer لم يرد",
        "Not Available غير موجود",
        "Wrong Number رقم غلط",
        "لا يريد الاستلام - Cancel By Customer",
        "لم يرد اكثر من مرة",
    ]


def test_a_long_question_is_refused_with_its_length(tmp_path, models):
    bundle = (
        "What happened when you tried to deliver this order, including whether you went to the "
        "address or "
        "called, what the customer said if you spoke, and whether you can reach the address on "
        "this trip?"
    )
    play = started(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", bundle)]),
        step(
            "ask", ask=[ask("parcel_holder", "What happened when you tried to deliver this order?")]
        ),
        step("wait"),
    )
    assert models.m["decide"].seen[1]["not_done"] == [
        f"Ask one thing: your question to the parcel_holder is {len(bundle)} characters; at most "
        f"160."
    ]
    [holder] = sent_to(play, "Parcel holder")
    assert (
        "What happened when you tried to deliver this order?" in holder
        and "including" not in holder
    )
    prompt = inv.PROMPT["decide"]
    assert "Start with the person's own account if it is missing." in prompt
    assert "These are report topics, not questions to complete before reporting." in prompt


def test_one_open_question_per_person_and_the_other_may_still_be_asked(tmp_path, models):
    play = started(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("ask", ask=[ask("parcel_holder", "Which number did you call?")]),
        step("ask", ask=[ask("merchant", "What did the customer tell you about it?")]),
        step("wait"),
    )
    seen = models.m["decide"].seen
    assert "one open question per person" in seen[2]["not_done"][0]
    assert len(sent_to(play, "Parcel holder")) == 1 and len(sent_to(play, "Merchant")) == 1
    assert started is not None


def test_a_pending_details_check_does_not_block_a_first_question(tmp_path, models):
    # Quick-set run after M152 (refused-both-firm, parcel-never-with-driver): the merchant's only
    # unanswered message was the details check, and three refused asks flagged the case to staff.
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    [details_check] = sent_to(play, "Merchant")
    assert "Please check the order details" in details_check
    question = "What did the customer tell you about it?"
    models.queue("decide", step("ask", ask=[ask("merchant", question)]))
    models.m["decide"].default = step("wait")
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    merchant = sent_to(play, "Merchant")
    assert len(merchant) == 2 and question in merchant[-1]
    assert inv.CONFIRM_AGAIN[0] in merchant[-1]  # the details check is asked for again
    assert not models.m["decide"].seen[-1].get("not_done")
    # A real question still waiting blocks the next one.
    models.queue("decide", step("ask", ask=[ask("merchant", "Anything else?")]))
    asyncio.run(play.reply("holder", "That is all I know."))
    assert "one open question per person" in models.m["decide"].seen[-1]["not_done"][0]


def test_notes_must_cite_real_messages_and_show_who_sent_them(tmp_path, models):
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue(
        "decide",
        step("wait", notes=[{"text": "He called twice.", "kind": "said", "refs": [99]}]),
        step("wait"),
    )
    reply = "I called twice around 10am, no answer."
    asyncio.run(play.reply("holder", reply))
    seen = models.m["decide"].seen[-1]
    assert "Message numbers 99 are not in this case" in seen["not_done"][0]
    [number] = numbers(seen, reply)
    models.queue(
        "decide",
        step(
            "ask",
            ask=[ask("merchant", "What did the customer tell you about it?")],
            notes=[{"text": "He called twice around 10am.", "kind": "said", "refs": [number]}],
            ledger=[
                {
                    "question": "Q1",
                    "addressed": True,
                    "known": True,
                    "part_unknown": None,
                    "refs": [number],
                }
            ],
        ),
        step("wait"),
    )
    asyncio.run(play.reply("merchant", "Details are right."))
    # The step after the notes were kept: the note shows who sent the cited message.
    seen = models.m["decide"].seen[-1]
    [reference] = seen["your_notes"][0]["refs"]
    assert reference["message"] == number and reference["from"] == "parcel_holder"
    assert reference["message_id"] and reference["thread_id"]
    first = seen["questions_asked"][0]
    assert first["replied"] is True and first["known"] is True


def test_ledger_entries_must_name_asked_questions_by_id(tmp_path, models):
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    reading = {"addressed": True, "known": True, "part_unknown": None, "refs": []}
    models.queue(
        "decide",
        step("wait", ledger=[{"question": "What happen", **reading}]),
        step("wait", ledger=[{"question": "Q1: What happened?", **reading}]),
    )
    asyncio.run(play.reply("holder", "I called twice, no answer."))
    seen = models.m["decide"].seen[-1]
    assert seen["not_done"] == [
        (
            "ledger names What happen, which are not question ids. Use the `id` of a question "
            "in `questions_asked`, such as Q1."
        )
    ]
    models.queue(
        "decide",
        step("ask", ask=[ask("merchant", "What did the customer tell you about it?")]),
        step("wait"),
    )
    asyncio.run(play.reply("merchant", "Details are right."))
    assert models.m["decide"].seen[-1]["questions_asked"][0]["known"] is True
    assert inv.question_id("Q12: Please tell") == "Q12" and inv.question_id("Q3") == "Q3"
    assert "naming it by its `id`" in inv.PROMPT["decide"]
    assert "any request WASEL itself made" in inv.PROMPT["write_report"]


def test_the_report_covers_each_part_and_unknowns_reach_the_manager(tmp_path, models):
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue(
        "decide",
        step(
            "report",
            notes=[{"text": "The customer's side is not known.", "kind": "unknown", "refs": []}],
        ),
    )
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    [short] = sent_to(play, "Branch Manager")
    assert 'Reply "details"' in short  # NC: the manager gets a short report
    [report] = [e.data["text"] for e in play._trace() if e.kind == "report_details"]
    assert models.m["write_report"].seen[-1]["role_limits"] == inv.ROLE_LIMITS
    for title in (
        "The record and the merchant's rejection:",
        "The driver's account:",
        "The customer's account:",
        "Why it failed:",
        "This trip:",
        "Requests made and their results:",
        "Limits for the next step:",
        "What you need to decide:",
        "What each person said:",
    ):
        assert title in report
    assert "Unknown: the merchant was not asked." in report
    # Each reply with the question it answered; the merchant's rejection first.
    assert '- Driver, asked "What happened?": "I called twice around 10am, no answer."' in report
    assert (
        '- Merchant, rejecting the cancellation: "Please try again, the customer wants the order."'
        in report
    )
    with pytest.raises(ValueError):
        inv.Report.model_validate({**REPORT, "this_trip": ""})
    # A person's own correction is not a difference between accounts.
    side = {"source": "parcel_holder", "holder_step": None}
    with pytest.raises(ValueError, match="two different sources"):
        inv.Report.model_validate(
            {
                **REPORT,
                "differences": [
                    {
                        "first": {**side, "text": "I called"},
                        "second": {**side, "text": "I did not call"},
                    }
                ],
            }
        )
    inv.Report.model_validate(
        {
            **REPORT,
            "differences": [
                {
                    "first": {**side, "text": "I called"},
                    "second": {
                        "source": "customer",
                        "holder_step": None,
                        "text": "Nobody called me",
                    },
                }
            ],
        }
    )
    # After the report only tell, wait and handoff.
    models.queue("decide", step("ask", ask=[ask("merchant", "Anything else?")]), step("wait"))
    asyncio.run(play.reply("merchant", "Any news?"))
    assert "only tell, wait or handoff" in models.m["decide"].seen[-1]["not_done"][0]


def test_a_suggestion_to_have_wasel_ask_someone_already_asked_is_sent_back(tmp_path, models):
    # Quick-set rerun 2026-11-21 (d5-delay-holder-silent): after WASEL asked and reminded the
    # driver, the report suggested "Ask WASEL to seek the driver's account of the attempt".
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.m["decide"].default = step("wait")
    again = "Ask WASEL to seek the driver's account of the attempt before you decide."
    better = "Have the warehouse check where the parcel is."
    models.queue("write_report", {**REPORT, "suggestion": again}, {**REPORT, "suggestion": better})
    last_user_text, writer = [], models.m["write_report"]
    complete = writer.complete

    async def capture(messages, context):
        last_user_text.append([m["content"] for m in messages if m["role"] == "user"][-1])
        return await complete(messages, context)

    writer.complete = capture
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    assert len(last_user_text) == 2
    assert "WASEL already asked the driver" in str(last_user_text[1])
    [report] = [e.data["text"] for e in play._trace() if e.kind == "report_details"]
    assert better in report and again not in report


def test_a_suggestion_naming_wasel_passes_for_someone_not_yet_asked():
    from types import SimpleNamespace

    agent = object.__new__(inv.CaseInvestigator)
    agent._events = lambda tools, kind: [SimpleNamespace(data={"to": "parcel_holder"})]
    check = agent._suggestion_problem
    asked_driver = SimpleNamespace(suggestion="Ask WASEL to ask the driver again.")
    new_person = SimpleNamespace(suggestion="Ask WASEL to ask the merchant what the customer said.")
    no_wasel = SimpleNamespace(suggestion="Have the driver call the customer after 5 pm.")
    assert "already asked the driver" in check(None, asked_driver)
    assert check(None, new_person) is None
    assert check(None, no_wasel) is None


def test_a_handoff_names_the_issue_and_flags_the_case(tmp_path, models):
    play = started(
        tmp_path,
        models,
        step(
            "handoff",
            handoff={
                "issue": "Two accounts conflict and nobody can tell more.",
                "next_owner": "Branch Manager",
            },
        ),
    )
    assert "flagged for a person (handoff: Two accounts conflict" in play.status()


def test_three_refused_actions_in_a_row_stop_and_go_to_staff(tmp_path, models):
    play = started(tmp_path, models, step("report"), step("report"), step("report"))
    assert "flagged for a person (agent_stalled)" in play.status()
    # Only the order details to confirm went out; no report and no question.
    assert sent_to(play, "Branch Manager") == []
    assert all(
        "Please check the order details" in text
        and "?" not in text.split("Amount to collect")[1].split("\n")[0]
        for text in sent_to(play, "Parcel holder")
    )


def test_the_amount_is_sent_with_its_currency(tmp_path, models, monkeypatch):
    # Owner, 2026-11-25: "Amount to collect: 30. 30 what? If dollars, it should be explicit."
    monkeypatch.setitem(tool.BASE_DETAILS, "currency", "USD")
    play = started(tmp_path, models, step("report"), step("report"), step("report"))
    texts = sent_to(play, "Parcel holder")
    assert texts and all("• Amount to collect: 30 USD\n" in t for t in texts)
    assert all("• المبلغ المطلوب: 30 USD" in t for t in texts)
    assert not any("currency not given" in t for t in texts)


def test_an_amount_without_a_currency_says_so_and_does_not_guess(tmp_path, models):
    play = started(tmp_path, models, step("report"), step("report"), step("report"))
    texts = sent_to(play, "Parcel holder")
    assert texts and all("• Amount to collect: 30 (currency not given)\n" in t for t in texts)
    assert all("• المبلغ المطلوب: 30 (العملة غير محددة)" in t for t in texts)
    assert not any("USD" in t or "LBP" in t for t in texts)


def test_a_manager_task_after_the_report_reaches_the_decider(tmp_path, models):
    # R138: the manager's task was in the case file, but the decider waited (owner, 2026-11-13).
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    models.queue(
        "read_decision",
        {
            "kind": "task",
            "quote": "check with the driver",
            "what_happens": None,
            "who_must_act": ["parcel_holder"],
            "task": "Ask the driver what time he called.",
            "question_to_manager": None,
        },
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("manager", "check with the driver"))
    seen = models.m["decide"].seen[-1]
    assert seen["manager_instruction"] == "Ask the driver what time he called."
    assert seen["stage"] == "investigating"


def test_closing_messages_do_not_close_while_someone_else_must_act(tmp_path, models):
    # R140: the merchant was told "WASEL will check" and "the case is closed" together (owner,
    # 2026-11-13).
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": "Perfect",
            "what_happens": "The driver delivers today.",
            "who_must_act": ["parcel_holder"],
            "task": None,
            "question_to_manager": None,
        },
    )
    models.queue(
        "write_message",
        {
            "text": "The branch is handling the next step. The case is closed on our side.",
            "arabic_text": None,
        },
        {"text": "The branch decided you deliver it today.", "arabic_text": None},
    )
    asyncio.run(play.reply("manager", "Perfect"))
    closings = [seen for seen in models.m["write_message"].seen if seen.get("kind") == "closing"]
    assert [c["others_must_act"] for c in closings] == [["parcel_holder"], []]
    # R143: a closing message does not ask for the details check.
    assert all(c["also_ask_to_confirm"] is False for c in closings)
    merchant = sent_to(play, "Merchant")[-1]
    assert "handling the next step" in merchant and "closed" not in merchant
    prompt = inv.PROMPT["write_message"]
    assert "If `others_must_act` names someone else, the case is not finished" in prompt
    assert "Leave out only how WASEL, the branch and other people pass messages" in prompt
    assert "do not ask it or ask them to reply" in prompt
    report = inv.PROMPT["write_report"]
    assert "do not suggest confirming what someone will report anyway" in report
    assert "do not repeat a caution in several parts" in report
    assert "do not leave one of them as a separate unexplained reason" in report  # R143
    assert "when any of these is ruled out, the trip is ruled out" in report  # R143
    assert (
        "Use the current time (`now_local`) to judge what is still possible today" in report
    )  # owner, 2026-11-14
    assert 'Never write only "decide" or "arrange the next handling"' in report  # R144
    assert "Keep each fact with the place, time and person it was about" in report  # R144
    assert (
        'Questions are not requests: if WASEL only asked questions, write "None"' in report
    )  # R144
    [hour] = [
        c for c in inv.playbook_for("No Answer لم يرد")["possible_causes"] if c["id"] == "C_HOUR"
    ]
    assert (
        "Ask the driver once whether they can come at a time the customer said"
        in hour["when_established"]
    )
    assert (
        "`now_local` is the current time: use it to judge what is still possible today and on "
        "this trip" in inv.PROMPT["decide"]
    )
    assert (
        "Company steps show when they were recorded, which may be after the attempt itself"
        in inv.PROMPT["decide"]
    )
    c1 = inv.playbook_for(None)["customer_side"][0]
    assert (
        "what the merchant passes on about what the customer experienced" in c1["only_when"]
    )  # R143
    assert (
        "do not ask someone to spell out what their words already make clear"
        in inv.PROMPT["decide"]
    )


def test_the_stage_the_decider_sees_follows_the_case(tmp_path, models):
    # R137 showed "investigating" after the report; check each stage the decider is shown (owner,
    # 2026-11-14).
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    assert models.m["decide"].seen[-1]["stage"] == "investigating"
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    # A later reply while the report is with the manager.
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("holder", "Also, I can try again tomorrow."))
    assert models.m["decide"].seen[-1]["stage"] == "report_with_manager"
    # A manager task reopens the investigation, with the task shown.
    models.queue(
        "read_decision",
        {
            "kind": "task",
            "quote": "ask him the time",
            "what_happens": None,
            "who_must_act": ["parcel_holder"],
            "task": "Ask the driver what time he called.",
            "question_to_manager": None,
        },
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("manager", "ask him the time"))
    assert models.m["decide"].seen[-1]["stage"] == "investigating"
    assert (
        models.m["decide"].seen[-1]["manager_instruction"] == "Ask the driver what time he called."
    )


@pytest.mark.parametrize("case", tool.load_cases(), ids=lambda case: case["id"])
def test_simulated_times_follow_each_story(tmp_path, models, case):
    # Owner, 2026-11-14: recorded step times and the current time fit each scenario's sheets.
    play = tool.CasePlay(case, tmp_path / "state", models.factory)
    models.queue("decide", step("wait"))
    asyncio.run(play.open_case())
    seen = models.m["decide"].seen[0]

    def clock(text):
        return text.rsplit(", ", 1)[1]

    recorded = [clock(st["recorded_at_local"]) for st in seen["case"]["current_order"]["steps"]]
    assert recorded == [spec.split()[1] for spec in case["times"]["steps"]]
    assert clock(seen["now_local"]) == case["times"]["now"].split()[1]
    days = {st["recorded_at_local"].split(",")[0] for st in seen["case"]["current_order"]["steps"]}
    assert len(days) == len({spec.split()[0] for spec in case["times"]["steps"]})


def test_a_manager_decision_after_a_task_tells_everyone_and_is_watched(tmp_path, models):
    # R146: after a task, the manager's decision went to the decider and nobody was told (owner,
    # 2026-11-14). M148: an approved plan nobody must act on is then watched, not closed.
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    models.queue(
        "read_decision",
        {
            "kind": "task",
            "quote": "ask him",
            "what_happens": None,
            "who_must_act": ["parcel_holder"],
            "task": "Ask the driver if he can come at 6pm.",
            "question_to_manager": None,
        },
    )
    models.queue(
        "decide", step("ask", ask=[ask("parcel_holder", "Can you come at 6pm?")]), step("wait")
    )
    asyncio.run(play.reply("manager", "ask him"))
    models.queue(
        "decide",
        step(
            "tell",
            tell={
                "to": "branch_manager",
                "kind": "manager_update",
                "note": "The driver said: no, mornings only.",
            },
        ),
        step("wait"),
    )
    asyncio.run(play.reply("holder", "no, mornings only"))
    decides = len(models.m["decide"].seen)
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": "the branch will arrange a redelivery",
            "what_happens": "The branch will arrange a redelivery.",
            "who_must_act": [],
            "task": None,
            "question_to_manager": None,
        },
    )
    asyncio.run(play.reply("manager", "fine, the branch will arrange a redelivery"))
    assert len(models.m["decide"].seen) == decides  # read as a decision, not handed to the decider
    assert "open" in play.status().lower()
    assert "decision_watch_started" in [e.kind for e in play._trace()]
    closings = [seen for seen in models.m["write_message"].seen if seen.get("kind") == "closing"]
    assert [c["to"] for c in closings] == ["merchant", "parcel_holder"]
    assert "open_decision_after_task" in [e.kind for e in play._trace()]


def test_case_file_is_sent_in_parts_with_one_cache_marker(tmp_path, models):
    """SV63: background, each case message, then the current state; the marker sits on the last
    part before the state, so the next call reuses everything up to it. Same keys and values."""
    captured = []
    original = models.m["decide"].complete

    async def keep(messages, context):
        captured.append(messages)
        return await original(messages, context)

    models.m["decide"].complete = keep
    started(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", "What happened when you tried to deliver it?")]),
        step("wait"),
    )
    later = captured[-1]
    assert later[0]["role"] == "system" and all(m["role"] == "user" for m in later[1:])
    marked = [
        n for n, m in enumerate(later) if m["role"] == "user" and "cache_control" in m["content"][0]
    ]
    assert marked == [len(later) - 2]  # the last part before the current state
    assert "current_state" in json.loads(later[-1]["content"][0]["text"])
    assert "case_file" in json.loads(later[1]["content"][0]["text"])
    content = case_file_content(later)
    assert content == models.m["decide"].seen[-1] and content["messages"]
    # The earlier call's parts up to its marker are the start of the later call.
    first = captured[0]
    shared = [
        n for n, m in enumerate(first) if m["role"] == "user" and "cache_control" in m["content"][0]
    ][0]

    def texts(messages, upto):
        return [m["content"][0]["text"] for m in messages[1 : upto + 1]]

    assert texts(first, shared) == texts(later, shared)


def test_a_huge_unusable_answer_is_resent_shortened_so_the_retry_fits(tmp_path):
    """SV64: a live answer ran so long that resending it for correction passed the input limit
    and the wake failed. The correction now resends its start and end only."""
    from types import SimpleNamespace

    from wasel_core.geography.execution import DependencyFailure

    limit = 150_000  # the coordination settings' max_input_bytes
    sent = []

    class Model:
        async def complete(self, messages, context):
            encoded = json.dumps(messages, ensure_ascii=False).encode()
            if len(encoded) > limit:
                raise DependencyFailure("model_input_limit")
            sent.append(messages)
            if len(sent) == 1:
                return '{"arabic_text": "' + "ب" * 120_000  # cut off: not valid JSON
            return json.dumps({"arabic_text": "ترجمة"})

    context = SimpleNamespace(events=[], start_model=lambda: None)
    calls = inv.ModelCalls({"translate": Model()})
    result = asyncio.run(calls.ask("translate", {"text": "Hello"}, context, lambda *a, **k: None))
    assert result.arabic_text == "ترجمة" and len(sent) == 2
    resent = sent[1][-2]["content"]
    assert resent.startswith('{"arabic_text": "') and "characters of this answer left out" in resent
    assert len(resent) < 5_000
    assert inv.shortened("short answer") == "short answer"


def test_a_manager_who_replies_details_gets_the_full_report_without_a_model_call(tmp_path, models):
    """NC (owner, 2026-11-19): a short report first; "details" sends the full one, by code."""
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    [short] = sent_to(play, "Branch Manager")
    assert "What should happen with this order?" in short and "Case:" not in short
    assert "What WASEL tried:" not in short  # M194: a "None" part stays out
    reads = len(models.m["read_decision"].seen)
    asyncio.run(play.reply("manager", "Details"))
    short_again, full = sent_to(play, "Branch Manager")
    assert short_again == short and "What each person said:" in full
    assert len(models.m["read_decision"].seen) == reads  # no model call for the details


def test_the_short_report_says_what_wasel_tried_and_who_did_not_answer(tmp_path, models):
    """M194 (owner, 2026-11-25): a call WASEL asked for and an unanswered question reach the
    short manager message, not only the full report."""
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    tried = (
        "Asked the driver to call the customer at 10:00: no answer. Asked the merchant at "
        "10:01 when the customer can receive the parcel, reminded at 12:00: no reply."
    )
    models.queue("write_report", REPORT | {"requests_and_results": tried})
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    [short] = sent_to(play, "Branch Manager")
    assert f"What WASEL tried: {tried}" in short
    assert short.index("What happened:") < short.index("What WASEL tried:")


def test_the_report_lists_an_answer_that_lacked_the_fact():
    """2026-11-25 (owner: "Yes, fix the report"): story 4's short report left out the merchant's
    answer that the customer gave no time. Points reports now list such answers under "What WASEL
    tried"; the frozen notes wording is unchanged."""
    line = "each question someone answered without the fact asked for"
    assert line in inv.prompts_for("cancellation", "points")["write_report"]
    assert line in inv.prompts_for("delay", "points")["write_report"]
    assert line not in inv.prompts_for("cancellation", "notes")["write_report"]
