"""Read-only case views over saved records, including with the coordinator switched off."""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_service import MERCHANT, world  # noqa: F401

from wasel_core.domain.coordination import CaseDeadline, CaseProposal, CoordinationCase
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime.case_views import _trace_links, case_views
from wasel_runtime.http import create_app
from wasel_runtime.tracing.store import SpanStore

NOW = datetime(2026, 11, 21, 8, tzinfo=UTC)


def cases(page: str) -> str:
    start = page.index("<section class='case-section")
    return page[start : page.index("</section>", start)]


@pytest.fixture
def saved(world):  # noqa: F811
    store = SQLiteCoordinationStore(world.service.database)

    def opened(number):
        case = CoordinationCase(
            merchant_id="shop",
            company_order_number=number,
            trigger="delay",
            trigger_reference=number,
            opened_at=NOW,
        )
        return store.open_case(case)[0]

    case = opened("ORDER-1")
    thread = store.thread_for(MERCHANT, at=NOW)
    key = (case.merchant_id, case.case_id)
    store.add_participant(*key, thread.thread_id, "merchant", at=NOW)
    app = create_app(world.service, secret="fixture-secret-for-tests", manage=False)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    return SimpleNamespace(
        service=world.service,
        store=store,
        opened=opened,
        case=case,
        key=key,
        thread=thread.thread_id,
        client=client,
        app=app,
    )


def test_all_open_and_needs_you_are_case_scoped(saved):
    normal = saved.opened("ORDER-2")
    closed = saved.opened("ORDER-3")
    saved.store.close_case("shop", closed.case_id, closed_by="staff", reason="finished", at=NOW)
    saved.store.trace(saved.case, "open_asked", NOW, thread_id=str(saved.thread), to="merchant")
    state = saved.client.get("/operations/state").json()["open_cases"]
    assert [r["order"] for r in state] == ["ORDER-1", "ORDER-2"]
    assert state[0]["waiting"] == ["Merchant"] and state[0]["flags"] == ["No next check"]
    assert state[0]["cost_usd"] is None
    # The case list only: the pipeline strip above it always shows every open case.
    filtered = cases(saved.client.get("/operations?needs_you=1").text)
    assert "ORDER-1" in filtered and "ORDER-2" not in filtered and "ORDER-3" not in filtered
    saved.store.schedule_deadline(
        "shop",
        CaseDeadline(
            case_id=saved.case.case_id,
            kind="reminder",
            thread_id=saved.thread,
            due_at=NOW + timedelta(hours=3),
            created_at=NOW,
        ),
    )
    assert "No open cases need you" in saved.client.get("/operations?needs_you=1").text
    saved.store.flag_case("shop", normal.case_id, reason="manual_review", at=NOW)
    assert "ORDER-2" in cases(saved.client.get("/operations?needs_you=1").text)


def test_case_agent_reply_wait_is_visible_until_the_wake_is_replaced(saved):
    def schedule(at, **data):
        saved.store.trace(saved.case, "wake_set", at, **data)
        saved.store.schedule_deadline(
            "shop",
            CaseDeadline(
                case_id=saved.case.case_id,
                kind="timeline_check",
                note="wake: check",
                created_at=at,
                due_at=at + timedelta(hours=2),
            ),
            replace_pending=True,
        )

    schedule(NOW, waiting_for=MERCHANT.recipient_reference)
    assert case_views(saved.service)[0]["waiting"] == ["Merchant"]
    assert case_views(saved.service, case_id=saved.case.case_id)["waiting"] == ["Merchant"]
    schedule(NOW + timedelta(minutes=1))
    assert case_views(saved.service)[0]["waiting"] == []


def test_unsent_and_handoff_each_qualify_alone(saved):
    message, _ = saved.store.claim_outbound(
        saved.thread, (saved.key,), "ORDER-1: Please check", dedupe_key="test", at=NOW
    )
    assert case_views(saved.service)[0]["flags"] == ["Unsent message"]
    saved.store.mark_outbound_sent(message.message_id, actor="staff", at=NOW)
    assert not case_views(saved.service)[0]["needs_you"]
    saved.store.trace(saved.case, "open_handoff", NOW, next_owner="staff", issue="Review")
    row = case_views(saved.service)[0]
    assert row["flags"] == ["Staff handoff"] and row["waiting"] == ["Staff"]


def test_a_handoff_in_the_agents_words_is_a_short_chip(saved):
    """Moustafa, 2026-12-01: the whole 300-character handoff filled the Open cases row. The list
    shows "Staff handoff" with the reason on hover; the case page shows it in full."""
    reason = "the driver reports that the customer received the parcel and paid 10 usd, " * 3
    saved.store.flag_case("shop", saved.case.case_id, reason=f"handoff: {reason}"[:300], at=NOW)
    row = case_views(saved.service)[0]
    assert row["flags"] == ["Staff handoff"] and row["needs_you"]
    assert row["flag_reason"].startswith("The driver reports that the customer received")
    listed = cases(saved.client.get("/operations").text)
    assert "<span class='chip' title='The driver reports" in listed
    assert ">Staff handoff</span>" in listed
    assert "customer received" not in re.sub(r"title='[^']*'", "", listed)  # only on hover
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert "<strong>Why it needs a person</strong>The driver reports that the customer" in page
    # A coded reason keeps its label and has no reason line.
    other = saved.opened("ORDER-9")
    saved.store.flag_case("shop", other.case_id, reason="manager_silent", at=NOW)
    row = next(r for r in case_views(saved.service) if r["order"] == "ORDER-9")
    assert row["flags"] == ["Manager silent"] and row["flag_reason"] is None


def test_simulator_order_numbers_read_as_people_say_them(saved):
    """Moustafa, 2026-12-01: "SIM-<run>-000001" filled four lines of the case list. Pages show
    "#000001" with the full number on hover and on the case page; other numbers are unchanged."""
    from wasel_runtime.case_pages import order_label

    assert order_label("SIM-03a7edb36b84e308e07fecd0dfe5712-000004") == "#000004"
    assert order_label("ORDER-1") == "ORDER-1" and order_label(None) == ""
    full = "SIM-03a7edb36b84e308e07fecd0dfe5712-000001"
    case = saved.opened(full)
    listed = cases(saved.client.get("/operations").text)
    assert f"title='{full}'><span class='desktop-only'>#000001</span>" in listed
    assert f">{full}<" not in listed  # never as visible text
    page = saved.client.get(f"/operations/cases/{case.case_id}").text
    assert "<h1>#000001</h1>" in page and f"Company number {full}" in page
    other = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert "<h1>ORDER-1</h1>" in other and "Company number" not in other


def test_message_held_for_a_busy_merchant_clears_only_after_release(saved):
    message, _ = saved.store.claim_outbound(
        saved.thread, (saved.key,), "ORDER-1: Question", dedupe_key="held-test", at=NOW
    )
    saved.store.mark_outbound_sent(message.message_id, actor="staff", at=NOW)
    saved.service.memory.hold("held:test", message.request, NOW)
    assert case_views(saved.service)[0]["flags"] == ["Message held for delivery"]
    saved.service.memory.mark_released(("held:test",), "released", NOW + timedelta(seconds=2))
    row = case_views(saved.service, case_id=saved.case.case_id)
    assert not row["needs_you"]
    assert "Message released" in [kind for _, kind, _ in row["events"]]


def test_missing_zero_and_partial_provider_cost(saved):
    saved.store.trace(
        saved.case, "wake_finished", NOW, reported_cost_usd="0", cost_known_for_all_calls=True
    )
    assert case_views(saved.service)[0]["cost_usd"] is None
    saved.store.trace(saved.case, "call", NOW, model=[{"reported_cost_usd": "0.00"}])
    saved.store.trace(saved.case, "wake_finished", NOW, reported_cost_usd="0.00")
    assert case_views(saved.service)[0]["cost_usd"] == "0.00"
    saved.store.trace(
        saved.case, "wake_finished", NOW, reported_cost_usd="0.0012", cost_known_for_all_calls=False
    )
    row = case_views(saved.service)[0]
    assert row["cost_usd"] == "0.0012" and row["partial_cost"]


def test_detail_reads_messages_company_steps_decisions_and_reports_in_time_order(saved):
    step = {
        "sequence": 1,
        "status": "Delayed",
        "reason": "No Answer لم يرد",
        "occurred_at": NOW.isoformat(),
    }
    saved.store.trace(saved.case, "open_check", NOW, tool="order_steps", result={"steps": [step]})
    saved.store.trace(
        saved.case,
        "open_step",
        NOW,
        stage="investigating",
        step={"next": "ask", "ask": [{"to": "merchant"}]},
    )
    saved.store.trace(saved.case, "open_asked", NOW, thread_id=str(saved.thread), to="merchant")
    later = NOW + timedelta(seconds=5)
    reply, _ = saved.store.record_inbound(saved.thread, "<reply> yes", at=later, dedupe_key="reply")
    saved.store.attach_inbound("shop", saved.case.case_id, reply.message_id)
    proposal = saved.store.save_proposal(
        "shop",
        CaseProposal(
            case_id=saved.case.case_id,
            text="Review report",
            what_happened="Delay",
            proposed_solution="Check",
            claim_ids=(),
            created_at=later,
        ),
    )
    url = f"/operations/cases/{saved.case.case_id}"
    before = saved.store.case_trace(*saved.key)
    page = saved.client.get(url).text
    assert page.index("No Answer لم يرد") < page.index("Ask Merchant") < page.index("&lt;reply&gt;")
    assert "Review report" in page and "Manager report prepared" in page
    # The timeline has no forms; forms are the staff actions above it and the ratings after it.
    timeline = page.split("<ol class='timeline'>")[1].split("</ol>")[0]
    assert "<form" not in timeline and "<reply>" not in page
    assert saved.store.case_trace(*saved.key) == before
    assert "Merchant" not in case_views(saved.service)[0]["waiting"]
    assert case_views(saved.service)[0]["stage"] == "Report prepared"
    report, _ = saved.store.claim_outbound(
        saved.thread,
        (saved.key,),
        "ORDER-1: Review report",
        dedupe_key=f"proposal:{proposal.proposal_id}",
        at=later,
    )
    confirmed = later + timedelta(minutes=2)
    saved.store.mark_outbound_sent(report.message_id, actor="staff", at=confirmed)
    row = case_views(saved.service)[0]
    assert row["stage"] == "Report with manager"
    assert row["waiting_since"] == {"Branch manager": confirmed}
    assert "No next check" in row["flags"]
    assert saved.client.post(url).status_code == 405
    assert saved.client.get("/operations/cases/" + str(uuid4())).status_code == 404
    assert saved.client.get(url, headers={"Host": "elsewhere.example"}).status_code == 403


def test_trace_links_select_only_this_cases_spans_and_work_offline(saved, monkeypatch):
    import json
    import sqlite3

    path = saved.service.settings.span_store
    SpanStore(path)
    trace = "a" * 32
    with sqlite3.connect(path) as db:
        for span, tid, case in [("s1", trace, saved.case.case_id), ("s2", "b" * 32, uuid4())]:
            db.execute(
                "INSERT INTO spans VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    span,
                    tid,
                    None,
                    "wake",
                    "agent",
                    1,
                    2,
                    "ok",
                    None,
                    None,
                    json.dumps({"wasel.case": str(case)}),
                    "[]",
                    "[]",
                ),
            )
    assert _trace_links(saved.service, str(saved.case.case_id)) == [(trace, None)]
    monkeypatch.setenv("LANGFUSE_HOST", "https://observations.example")
    monkeypatch.setattr(saved.service, "tracing", SimpleNamespace(sender=True))
    assert _trace_links(saved.service, str(saved.case.case_id)) == [
        (trace, "https://observations.example/trace/" + trace)
    ]


def test_the_case_page_keeps_the_sidebar_and_tells_the_story():
    """Owner, 2026-12-02: the case page's styles recoloured the sidebar (dark links on the dark
    sidebar), and the page was a long list of lines. Its styles now sit under <main>; it has a
    state, a stage bar, a Now card and a timeline grouped by day that can be filtered; a
    grader's copy has no empty staff parts."""
    from wasel_runtime import access, case_pages

    at = datetime(2026, 12, 3, 18, 13, tzinfo=UTC)
    row = {
        "id": "c1",
        "order": "SIM-f72f-000126",
        "kind": "Delivery delay",
        "stage": "Report with manager",
        "needs_you": False,
        "flags": [],
        "flag_reason": None,
        "waiting_since": {"Branch manager": at},
        "next_check": at + timedelta(hours=14),
        "step_owners": [],
        "opened_at": at,
        "cost_usd": "0.006780320",
        "partial_cost": False,
        "traces": [("444d71d8aa", "https://cloud.langfuse.com/t/444d71d8aa")],
        "events": [
            (at, "Company step", "Delayed · No Answer · Ziad Saade"),
            (at + timedelta(minutes=1), "WASEL → Driver · Sent", "Which number did you call?"),
            (at + timedelta(minutes=9), "Driver → WASEL", "رقمها مطفأ"),
            (at + timedelta(days=1), "Manager decision · Approved", "Approve a retry at 6 pm"),
        ],
        "checks": {"broken": [], "questions": {}, "reviewed_at": None},
        "rating": None,
        "is_open": True,
        "held": None,
        "people": [],
        "agent_off": None,
        "report_sent": False,
        "flagged": False,
        "decision_choices": None,
    }
    page = case_pages.case_page(row, "", token="t")
    assert "<body class='case-page'>" in page and "<main class='case-detail'>" in page
    assert page.index("class='admin-sidebar'") < page.index("<main")
    assert "<a href='/operations#cases' aria-current='location'>" in page
    assert "<h1>#000126</h1>" in page and "With the agent" in page
    assert "aria-label='Step 2 of 5: Report'" in page and "aria-current='step'" in page
    assert "<dt>Waiting on</dt><dd><span>Branch manager <small>since" in page
    assert ">444d71d8</a>" in page and "USD 0.006780320" in page
    timeline = page.split("<ol class='timeline'>")[1]
    assert timeline.count("<li class='day'>") == 2  # 3 and 4 December, Beirut
    assert "class='ev company' data-group='company'" in timeline
    assert "class='ev msg out' data-group='messages'" in timeline
    assert "class='ev msg in' data-group='messages'" in timeline
    assert "class='ev decision' data-group='agent'" in timeline
    assert "data-show='messages'" in page and "class='tl-filter'" in page
    assert "Staff actions" in page and "Check now" in page
    grader = access.Viewer(name="grader", role=access.GRADER)
    shown = access.for_viewer(page, grader)
    assert "Staff actions" not in shown and "<form" not in shown
    assert "Timeline" in shown and "class='tl-filter'" in shown


def _row(page: str, anchor: str) -> str:
    start = page.index(f"id='{anchor}'")
    return page[page.rindex("<li", 0, start) : page.index("</li>", start)]


def test_blocked_actions_and_recovery_show_in_the_timeline_and_link_from_the_case(saved):
    """Moustafa, 2026-12-03: refused tool calls, second-reader rejections, blocked checks and
    the company record coming back were saved but missing from the timeline, so silence after
    a reply could not be told from waiting. Each is a row with an id; the latest block that
    nothing visible followed is offered with that id."""
    at = NOW + timedelta(minutes=1)
    trace = saved.store.trace
    trace(saved.case, "case_wake_started", at, wake="w1", reason="reply", resumed=False)
    for _ in range(2):
        trace(saved.case, "case_tool_refused", at, wake="w1", tool="update_manager",
              code="manager_nothing_new")  # fmt: skip
    problems = [{"kind": "invented_fact", "quote": "tomorrow", "why": "Nobody said tomorrow."}]
    trace(saved.case, "reader_rejected", at, wake="w1", tool="send_message",
          draft="The parcel arrives tomorrow.", problems=problems)  # fmt: skip
    trace(saved.case, "case_tool_done", at, wake="w1", tool="wake_me", result="{}")
    row = case_views(saved.service, case_id=saved.case.case_id)
    titles = [kind for _, kind, _ in row["events"]]
    assert titles.count("Action blocked · Manager update") == 2
    assert "Draft blocked by the second reader · Message" in titles
    blocked = row["blocked"]
    # Waiting is not visible to a player, so the rejection still explains the silence.
    assert blocked["title"] == "Message blocked by the second reader"
    assert blocked["detail"] == "WASEL tried to send a message. Not sent: Nobody said tomorrow."
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    rejected = _row(page, blocked["anchor"])
    assert "class='ev alert' data-group='agent'" in rejected
    assert "The parcel arrives tomorrow." in rejected and "[invented_fact]" in rejected
    refused = page.split("Action blocked · Manager update")[1]
    assert "The manager was already answered and nothing new has come in." in refused
    assert "(manager_nothing_new)" in refused
    ids = re.findall(r"<li class='ev [^']*' data-group='[a-z]+' id='(ev-[0-9a-f-]+)'", page)
    assert len(ids) == len(row["events"]) == len(set(ids))  # two same-minute refusals differ

    # A message that went out after the block is the visible outcome: nothing is offered.
    trace(saved.case, "case_tool_done", at, wake="w1", tool="send_message", result="{}")
    assert case_views(saved.service, case_id=saved.case.case_id)["blocked"] is None

    # A blocked check while the company record is down, then the record coming back.
    later = NOW + timedelta(hours=1)
    trace(saved.case, "deadline_blocked", later, deadline="timeline_check")
    row = case_views(saved.service, case_id=saved.case.case_id)
    assert row["blocked"]["title"] == "Check postponed · company record unreachable"
    assert row["events"][-1][1] == "Check postponed · company record unreachable"
    trace(saved.case, "company_back", later + timedelta(minutes=5))
    row = case_views(saved.service, case_id=saved.case.case_id)
    assert row["blocked"] is None
    assert row["events"][-1][1] == "Recovered · company record readable again"
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert "id='checks'" in page
    recovered = page.split("Recovered · company record readable again")[0]
    assert recovered[recovered.rindex("<li") :].startswith("<li class='ev agent'")


def test_outcome_names_the_closing_company_step_or_the_handoff(saved):
    """Moustafa, 2026-12-03: the playground's chapter result leads with what the records show,
    linked to the row that shows it: the company step a case closed on, or its handoff."""
    step = {"sequence": 3, "status": "Delivered", "occurred_at": NOW.isoformat()}
    saved.store.trace(saved.case, "open_check", NOW, tool="order_steps", result={"steps": [step]})
    row = case_views(saved.service, case_id=saved.case.case_id)
    assert row["outcome"] == {
        "state": "open",
        "text": f"Case still open · {row['stage']}",
        "anchor": None,
        "link": None,
    }
    saved.store.close_case(
        *saved.key, closed_by="case_agent", reason="company step 3: Delivered", at=NOW
    )
    row = case_views(saved.service, case_id=saved.case.case_id)
    outcome = row["outcome"]
    assert outcome["text"] == "Case closed on company step 3 · Delivered"
    assert outcome["link"] == "View company step"
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert "<strong>Company step</strong>" in _row(page, outcome["anchor"])
    assert row["blocked"] is None  # a closed case offers no blocked action

    handed = saved.opened("ORDER-2")
    saved.store.flag_case(
        "shop", handed.case_id, reason="The driver and merchant disagree on the address.", at=NOW
    )
    row = case_views(saved.service, case_id=handed.case_id)
    outcome = row["outcome"]
    assert outcome["text"] == "Handed to staff · The driver and merchant disagree on the address."
    assert outcome["link"] == "View handoff"
    page = saved.client.get(f"/operations/cases/{handed.case_id}").text
    assert "<strong>Flag</strong>" in _row(page, outcome["anchor"])
    stuck = saved.opened("ORDER-3")
    saved.store.flag_case("shop", stuck.case_id, reason="company_unreachable", at=NOW)
    outcome = case_views(saved.service, case_id=stuck.case_id)["outcome"]
    assert outcome["text"] == "Needs a person · Company unreachable"


def test_the_case_page_puts_the_story_before_the_forms(saved):
    """Case page cleanup (owner, 2026-12-03): why it needs a person on top, each staff action
    folded behind its own button, the timeline before the checks, cost and traces folded under
    Now, and long messages cut with "Show all"."""
    from wasel_runtime.case_pages import _body

    saved.store.flag_case("shop", saved.case.case_id, reason="manager_silent", at=NOW)
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert "<strong>Why it needs a person</strong>Manager silent" in page
    assert "Behind the scenes</h2>" not in page
    now = page[page.index("id='now-title'") : page.index("</section>", page.index("now-title"))]
    assert "<details class='behind' data-keep='behind'><summary>Behind the scenes:" in now
    forms = page.count("/act'>")  # every staff form sits in its own closed fold
    assert forms and page.count("<details class='act'") == forms
    assert "<details class='act' data-keep='act-case_close'><summary>Close the case" in page
    assert page.index("id='actions'") < page.index("id='timeline'")
    if "id='checks'" in page:
        assert page.index("id='timeline'") < page.index("id='checks'")
    short = _body("Short reply.", "e1")
    assert short == "<p class='body' dir='auto'>Short reply.</p>"
    long = _body("Hello. " * 80, "e2")
    assert "<details class='more' data-keep='more-e2'>" in long and "Show all" in long
    assert 80 < long.count("Hello.") < 160  # the full text, plus its first lines


def test_agent_steps_show_the_case_agents_steps_and_problems_without_message_text():
    """Owner, 2026-12-04: the Playground's live timeline lists the agent's steps and the problems
    it hits, from the saved trace, with no message text or draft words."""
    from wasel_core.domain.coordination import CaseTraceEvent
    from wasel_runtime.case_views import agent_steps

    case_id, start = uuid4(), datetime(2026, 12, 4, 8, tzinfo=UTC)

    def event(minute, kind, **data):
        return CaseTraceEvent(
            case_id=case_id, kind=kind, data=data, recorded_at=start + timedelta(minutes=minute)
        )

    secret = "Please call the customer at 70 111 222"
    trace = [
        event(1, "case_wake_started", wake="a", reason="case_opened", resumed=False),
        event(2, "case_tool_done", wake="a", tool="send_message", result=secret),
        event(3, "plan_reported", plan=1, proposal="p", merchant_return=False),
        event(
            4,
            "reader_rejected",
            tool="send_message",
            draft=secret,
            problems=[{"kind": "unsupported_claim", "why": "says " + secret}],
        ),  # fmt: skip
        event(5, "case_tool_refused", tool="close_case", code="close_step"),
        event(
            6,
            "promise_watched",
            person="driver",
            step="deliver",
            quote=secret,
            due="2026-12-04T16:00:00+00:00",
        ),  # fmt: skip
        event(7, "note_written", text=secret),
        event(8, "timer_ended", purpose="reply", why="driver", ended="answered"),
        event(9, "wake_set", why="x", purpose="check", wake_at="04 Dec 18:00", by="code"),
        event(10, "wake_finished", wake="a", outcome="step_cap", steps=8),
        event(11, "case_wake_started", wake="b", reason="reply", resumed=False),
    ]
    steps = agent_steps(trace, opened_at=start, trigger="delay")
    titles = [s["title"] for s in steps]
    assert titles == [
        "Case opened",
        "Wake started",
        "Reported plan 1 to the manager",
        "Draft stopped by the second reader · Message",
        "Blocked · Closing the case",
        "Watching a promise · Driver",
        "Wrote a note",
        "Timer ended · Reply",
        "Next check set · Check (set by code)",
        "Wake stopped · step limit reached",
        "Wake started",
    ]
    tones = {s["title"]: s["tone"] for s in steps[:-1]}
    assert tones["Blocked · Closing the case"] == "bad"
    assert tones["Wake stopped · step limit reached"] == "bad"
    assert tones["Wake started"] == ""  # the first wake ended
    assert steps[-1]["tone"] == "live"  # the second is still running
    assert not any(secret in s["title"] + s["detail"] for s in steps)
    assert steps[5]["detail"] == "check 04 Dec 18:00"
    # The Playground leaves out drafts the second reader stopped (owner, 2026-12-04).
    quiet = [s["title"] for s in agent_steps(trace, opened_at=start, reader=False)]
    assert "Draft stopped by the second reader · Message" not in quiet
    assert "Blocked · Closing the case" in quiet
    stopped = event(12, "case_tool_refused", tool="send_message", code="reader_rejected")
    assert all("Message" not in s["title"] for s in agent_steps([stopped], reader=False))
    promise = agent_steps(trace, people={"driver": "Driver"}, reader=False)
    assert "Watching a promise · Driver" in [s["title"] for s in promise]


def test_the_playground_timeline_says_what_was_sent_and_quiets_rules_that_held():
    """Moustafa, 2026-12-04 (his play on order #000009): the Playground shows messages sent (no
    text), a rule that caught a retry as amber, no note rows, the next check on "Wake done",
    the person's own words and times for the page to write in its one format."""
    from wasel_core.domain.coordination import CaseTraceEvent
    from wasel_runtime.case_views import agent_steps

    case_id, start = uuid4(), datetime(2026, 12, 14, 17, 45, tzinfo=UTC)

    def event(second, kind, **data):
        return CaseTraceEvent(
            case_id=case_id, kind=kind, data=data, recorded_at=start + timedelta(seconds=second)
        )

    secret = "What time before 6 pm tomorrow can you reach the office?"
    driver = "synthetic:driver"
    trace = [
        event(0, "case_wake_started", wake="w", reason="reply_from_parcel_holder", resumed=False),
        event(1, "reader_passed", wake="w", tool="send_message"),
        event(
            2,
            "message_purpose",
            wake="w",
            message_id="m1",
            purpose="ask",
            expects="time",
            about="Earlier delivery time",
        ),  # fmt: skip
        event(
            3,
            "case_tool_done",
            wake="w",
            tool="send_message",
            result='{"message": 9, "state": "sent"}',
        ),  # fmt: skip
        event(4, "case_tool_refused", wake="w", tool="send_message", code="pace_unanswered"),
        event(5, "case_tool_refused", wake="w", tool="close_case", code="close_step"),
        event(6, "note_written", wake="w", text=secret),
        event(
            7,
            "wake_set",
            wake="w",
            purpose="reply",
            waiting_for=driver,
            wake_at="Tuesday 15 December, 08:00",
        ),  # fmt: skip
        event(8, "wake_finished", wake="w", outcome="waiting", steps=4),
        event(9, "promise_watched", person=driver, due="2026-12-15T18:00:00+00:00"),
    ]
    known = {"people": {driver: "Driver"}, "reason_words": {"parcel_holder": "Driver"}}
    steps = agent_steps(trace, brief=True, reader=False, sent_to={"m1": "Driver"}, **known)
    rows = [(s["title"], s["detail"], s["tone"], s.get("when")) for s in steps]
    assert rows == [
        ("Wake started", "Reply from driver", "", None),
        ("Asked the driver", "Earlier delivery time", "", None),
        ("Caught by a rule · Message",
         "The person already has the allowed unanswered messages in a row.", "warn", None),
        ("Blocked · Closing the case", rows[3][1], "bad", None),  # never done: still a problem
        ("Wake done · waiting", "4 steps · waiting for the driver · next check", "",
         "2026-12-15T08:00:00+02:00"),
        ("Watching a promise · Driver", "check", "", "2026-12-15T18:00:00+00:00"),
    ]  # fmt: skip
    assert not any(secret in s["title"] + s["detail"] for s in steps)
    # A parcel holder not known to be a driver keeps the stored role's words.
    unknown = agent_steps(trace, brief=True, reader=False)
    assert unknown[0]["detail"] == "Reply from parcel holder"
    assert unknown[1]["title"] == "Asked someone"
    # The case page keeps every row as before.
    full = [s["title"] for s in agent_steps(trace, people={driver: "Driver"})]
    assert "Wrote a note" in full and "Next check set · Reply" in full
    assert "Blocked · Message" in full and "Asked the driver" not in full


def test_playground_names_a_parcel_holder_a_driver_only_when_it_is_the_shops_driver():
    """Moustafa, 2026-12-04: show the person's own role when known; a parcel holder who is not
    the shop's driver (an office account, a warehouse) stays "Parcel holder". Display only."""
    from wasel_runtime.playground import participant_words, waiting_words

    people = {
        "t1": ("parcel_holder", "synthetic:shop-driver"),
        "t2": ("parcel_holder", "virtual-driver-b1"),
        "t3": ("merchant", "shop-owner"),
    }
    store = SimpleNamespace(
        participants=lambda merchant, case: [
            SimpleNamespace(thread_id=t, role=r) for t, (r, _) in people.items()
        ],
        load_thread=lambda t: SimpleNamespace(
            recipient=SimpleNamespace(recipient_reference=people[t][1])
        ),
    )
    shop = SimpleNamespace(merchant_id="m")
    cast = [("Shop owner", "shop-owner"), ("Driver", "synthetic:shop-driver")]
    words = participant_words(store, shop, SimpleNamespace(case_id="c"), cast)
    assert words["threads"] == {"t1": "Driver", "t2": "Parcel holder", "t3": "Shop owner"}
    assert words["reasons"] == {"merchant": "Shop owner"}  # two different parcel holders
    assert waiting_words(["Parcel holder · virtual-driver-b1", "Merchant"], words) == [
        "Parcel holder",
        "Shop owner",
    ]
    alone = participant_words(store, shop, SimpleNamespace(case_id="c"), [("Driver", None)])
    assert alone["threads"]["t1"] == "Parcel holder"  # no known driver: never assumed


def test_the_case_page_carries_its_tour(saved):
    """Owner, 2026-12-04: the case page has a short tour; every part it lights is on the page."""
    import json
    from html import unescape

    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    data = json.loads(unescape(page.split("data-tour='", 1)[1].split("'", 1)[0]))
    assert data["page"] == "cases" and data["path"] == "/operations/cases/"
    for step in data["steps"][1:]:
        selector = step["at"]
        found = f"id='{selector[1:]}'" if selector.startswith("#") else f"class='{selector[1:]}"
        assert found in page, selector


def test_a_message_shows_a_simulator_order_number_as_its_short_label():
    # Owner, 2026-12-04: "Order SIM-15a0...-000012" filled the message on the case page.
    from wasel_runtime.case_pages import _body

    sim = "SIM-15a03795c7174131a970cdd786cffcfd-000012"
    html = _body(f"Order {sim}\n\nWhich number did you call?", "e1")
    assert "#000012" in html and "SIM-" not in html
    assert "Order 4001" in _body("Order 4001", "e2")
