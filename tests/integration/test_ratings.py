"""Rating on the case page (owner, 2026-11-22, rating plan T1–T5): message marks and case ticks
from the page, the "To rate" pick, agreement and kappa, the grader on rated messages (a fake
model), Langfuse scores (a mocked endpoint), the calibration import and the pages. No paid call."""

import asyncio
import csv
import json
import re
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from test_insights import Spans
from test_operations_case_views import NOW, saved  # noqa: F401  (fixture)
from test_operations_live_checks import sent
from test_service import world  # noqa: F401  (fixture)

from wasel_core.memory.ratings import SQLiteRatings
from wasel_runtime import insights, ratings
from wasel_runtime.evaluation.grader import RUBRIC_VERSION, WordingGrader
from wasel_runtime.geography.settings import load_geo_settings

ALL_PASS = {m: True for m in ratings.MARKS}


def token_of(page):
    return re.search(r"name='token' value='([^']+)'", page).group(1)


def post(saved, **form):  # noqa: F811
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    answer = saved.client.post(
        "/operations/rate",
        data={"token": token_of(page), "case": str(saved.case.case_id)} | form,
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    return answer.text


def marks(**fails):
    return {f"mark_{m}": "fail" if m in fails else "pass" for m in ratings.MARKS} | {
        f"fault_{m}": code for m, code in fails.items()
    }


def test_a_message_is_rated_from_the_case_page_and_a_new_rating_replaces_it(saved):  # noqa: F811
    message = sent(saved, "ORDER-1: The parcel holder will call you back.")
    page = post(saved, kind="message", subject=str(message.message_id), actor="Owner",
                note="Says 'parcel holder'", **marks(clear_and_polite="C4"))  # fmt: skip
    assert "Rating saved; Langfuse: not sent (no Langfuse keys)" in page
    assert "Owner" in page and "(C4)" in page and "Says &#x27;parcel holder&#x27;" in page

    post(saved, kind="message", subject=str(message.message_id), actor="Owner", **marks())
    (latest,) = SQLiteRatings(saved.service.database).latest("message")
    assert latest["marks"] == ALL_PASS and latest["faults"] == {}

    refused = post(saved, kind="message", subject=str(message.message_id), actor="Owner",
                   **marks() | {"fault_right_language": "L1"})  # fmt: skip
    assert "Not saved: a fault code needs the mark to fail (Right language)" in refused
    refused = post(saved, kind="message", subject="not-a-message", actor="Owner", **marks())
    assert "Not saved: that is not an agent message on a case" in refused
    half = {k: v for k, v in marks().items() if k != "mark_right_language"}
    assert "Not saved: give all four marks" in post(saved, kind="message",
        subject=str(message.message_id), actor="Owner", **half)  # fmt: skip


def _stored(saved):  # noqa: F811
    with saved.service.database.transaction() as con:
        return con.execute("SELECT COUNT(*) FROM ratings WHERE kind='message'").fetchone()[0]


@pytest.mark.parametrize("mark", ratings.MARKS)
def test_contradictory_or_incomplete_ratings_save_nothing(saved, mark):  # noqa: F811
    """Moustafa, 2026-12-04: a pass with a fault, or a fail without one, is refused on every
    mark and nothing is stored, so neither can reach the counts or Langfuse."""
    message = sent(saved, "ORDER-1: The parcel holder will call you back.")
    code = ratings.fault_codes()[mark][0]
    other = next(c for m, found in ratings.fault_codes().items() if m != mark for c in found)
    rate = {"kind": "message", "subject": str(message.message_id), "actor": "Owner"}
    reads = ratings.MARK_READS[mark]
    pass_with_fault = post(saved, **rate, **marks() | {f"fault_{mark}": code})
    assert f"Not saved: a fault code needs the mark to fail ({reads})" in pass_with_fault
    fail_without = post(saved, **rate, **marks() | {f"mark_{mark}": "fail"})
    assert f"Not saved: a failed mark needs its fault code ({reads})" in fail_without
    wrong_list = post(saved, **rate, **marks(**{mark: other}))
    assert f"Not saved: unknown fault code &#x27;{other}&#x27; for {mark}" in wrong_list
    assert _stored(saved) == 0

    assert "Rating saved" in post(saved, **rate, **marks(**{mark: code}))
    (kept,) = SQLiteRatings(saved.service.database).latest("message")
    assert kept["marks"] == ALL_PASS | {mark: False} and kept["faults"] == {mark: code}


def test_the_fault_list_shows_only_for_a_fail(saved):  # noqa: F811
    sent(saved, "ORDER-1: The parcel holder will call you back.")
    page = saved.client.get(f"/operations/cases/{saved.case.case_id}").text
    assert ".rate fieldset:not(:has(input[value='fail']:checked)) .fault{display:none}" in page
    for mark in ratings.MARKS:
        assert (
            f"<label class='fault'>fault <select name='fault_{mark}'>"
            "<option value=''>choose the fault</option>"
        ) in page
    script = saved.client.get("/operations/lively.js").text
    assert "fault.required = failed;" in script and 'if (!failed) fault.value = "";' in script


def test_case_ticks_are_kept_and_counted_in_insights_and_the_weekly_report(saved, world):  # noqa: F811
    world.now = NOW + timedelta(hours=1)
    refused = post(saved, kind="case", subject=str(saved.case.case_id), actor="Owner",
                   problem=["other"])  # fmt: skip
    assert "Not saved: say what else went wrong in the note" in refused
    page = post(saved, kind="case", subject=str(saved.case.case_id), actor="Owner",
                problem=["asked_again", "blunt_ask"], note="Asked the driver twice")  # fmt: skip
    assert "Saved what went wrong" in page and "Asked bluntly or in a challenging way" in page
    other = saved.opened("ORDER-2")
    ratings.mark_case(saved.service, case_id=str(other.case_id), rater="Moustafa",
                      problems=["asked_again"], note="")  # fmt: skip
    found = insights.build_from(
        None, saved.service.database, NOW - timedelta(days=1), NOW + timedelta(days=1)
    )
    assert found["marked"][0] == {
        "problem": "asked_again",
        "reads": ratings.PROBLEMS["asked_again"],
        "cases": 2,
    }
    assert "What staff marked wrong" in saved.client.get("/operations/quality").text


def test_to_rate_picks_reports_first_from_cases_closed_today(saved, world):  # noqa: F811
    from wasel_core.memory.coordination import SQLiteCoordinationStore

    store = SQLiteCoordinationStore(saved.service.database)
    manager = store.thread_for(
        saved.store.load_thread(saved.thread).recipient.model_copy(
            update={"recipient_reference": "whatsapp:+96170000009"}
        ),
        at=NOW,
    )
    store.add_participant(*saved.key, manager.thread_id, "branch_manager", at=NOW)
    first = sent(saved, "ORDER-1: What happened?")
    report = sent(saved, "ORDER-1: What happened: the driver is late.", thread=manager.thread_id)
    old = saved.opened("ORDER-OLD")
    store.add_participant(old.merchant_id, old.case_id, saved.thread, "merchant", at=NOW)
    claimed, _ = store.claim_outbound(
        saved.thread, ((old.merchant_id, old.case_id),), "ORDER-OLD: old", dedupe_key="o", at=NOW
    )
    store.mark_outbound_sent(claimed.message_id, actor="staff", at=NOW)
    saved.store.close_case(
        "shop", old.case_id, closed_by="staff", reason="done", at=NOW + timedelta(hours=1)
    )
    later = NOW + timedelta(days=3)
    saved.store.close_case("shop", saved.case.case_id, closed_by="staff", reason="done", at=later)
    world.now = later + timedelta(hours=2)
    picked = ratings.to_rate(saved.service, now=world.now)
    assert [p["id"] for p in picked] == [str(report.message_id), str(first.message_id)]
    ratings.rate_message(saved.service, message_id=str(report.message_id), rater="Owner",
                         marks=ALL_PASS, faults={}, note="")  # fmt: skip
    assert [p["id"] for p in ratings.to_rate(saved.service, now=world.now)] == [
        str(first.message_id)
    ]
    from wasel_runtime import space_pages, spaces

    found = spaces.quality(saved.service)  # the list sits in Agent quality's needs review
    found["review"]["to_rate"] = ratings.to_rate(saved.service, now=world.now)
    page = space_pages.quality(found, "", token="fixture-token")
    assert "To rate" in page and f"/operations/cases/{saved.case.case_id}#rating" in page


def test_kappa_and_agreement_with_the_grader_and_between_people(saved):  # noqa: F811
    assert ratings.kappa([(True, True), (True, True), (False, False), (True, False)]) == 0.5
    assert ratings.kappa([(True, True), (True, True)]) is None  # chance explains it all
    store = SQLiteRatings(saved.service.database)
    messages = [sent(saved, f"ORDER-1: question {n}") for n in range(3)]
    for n, message in enumerate(messages):
        subject = str(message.message_id)
        for rater, polite in (("Owner", n != 2), ("Moustafa", True), ("grader:v", n == 0)):
            store.add(kind="message", subject=subject, source="live", rater=rater, at=str(n),
                      payload={"marks": ALL_PASS | {"clear_and_polite": polite,
                                                    "says_what_it_must": rater != "grader:v"},
                               "faults": {}, "text": f"question {n}"})  # fmt: skip
    found = ratings.agreement(saved.service, "live")
    by_mark = {m["mark"]: m for m in found["marks"]}
    polite = by_mark["clear_and_polite"]
    assert polite["with_grader"]["pairs"] == 6 and polite["with_grader"]["agree"] == 3
    assert polite["between_people"] == {"pairs": 3, "agree": 2, "share": 67, "kappa": 0.0}
    says = by_mark["says_what_it_must"]
    assert not says["grader_compared"] and says["with_grader"]["pairs"] == 0
    assert {d["mark"] for d in found["disagreements"]} == {"clear_and_polite"}
    page = saved.client.get("/operations/ratings").text  # moved into Agent quality
    assert "id='ratings'" in page and "Real cases" in page and "κ" in page
    assert "people only on real cases" in page


def test_the_grader_grades_rated_messages_once(saved, tmp_path):  # noqa: F811
    from wasel_runtime.evaluation import runner

    message = sent(saved, "ORDER-1: Why didn't you call the customer?")
    ratings.rate_message(
        saved.service,
        message_id=str(message.message_id),
        rater="Owner",
        marks=ALL_PASS | {"clear_and_polite": False},
        faults={"clear_and_polite": "C1"},
        note="",
    )
    seen = []

    async def fake(system, user):
        seen.append(json.loads(user))
        grade = {m: {"reason": "No listed fault applies.", "fault": "none"} for m in ratings.MARKS}
        grade["clear_and_polite"] = {"reason": '"Why didn\'t you" challenges.', "fault": "C1"}
        return grade, Decimal("0.01"), {}

    base = runner.STORIES.parents[3] / "examples/scorecard-grader.toml"
    settings = load_geo_settings(runner.settings_copy(base, tmp_path, "g.toml"))
    grader = WordingGrader(settings, model_fn=fake)
    done = asyncio.run(ratings.grade_rated(saved.service, grader))
    assert done == {"graded": 1, "errors": 0, "usd": 0.01, "asked": 1}
    assert seen[0]["message_to_grade"].endswith("Why didn't you call the customer?")
    assert asyncio.run(ratings.grade_rated(saved.service, grader))["asked"] == 0
    graded = [r for r in SQLiteRatings(saved.service.database).latest("message")
              if r["rater"] == f"grader:{RUBRIC_VERSION}"]  # fmt: skip
    assert graded[0]["faults"] == {"clear_and_polite": "C1"}
    polite = ratings.agreement(saved.service, "live")["marks"][1]
    assert polite["with_grader"] == {"pairs": 1, "agree": 1, "share": 100, "kappa": None}


def langfuse_on(found, monkeypatch):
    """The settings with `tracing_langfuse = true` (off by default since 2026-11-29)."""
    settings = found.service.settings
    service = settings.service.model_copy(update={"tracing_langfuse": True})
    monkeypatch.setattr(found.service, "settings", settings.model_copy(update={"service": service}))


def test_ratings_go_to_langfuse_as_scores_on_the_message_trace(saved, monkeypatch):  # noqa: F811
    message = sent(saved, "ORDER-1: What happened?")
    record = SQLiteRatings(saved.service.database).add(
        kind="message", subject=str(message.message_id), source="live", rater="Owner", at="x",
        payload={"marks": ALL_PASS | {"right_language": False},
                 "faults": {"right_language": "L1"}, "note": "Arabic missing"},
    )  # fmt: skip
    keys = {"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk", "LANGFUSE_HOST": "https://lf"}
    assert ratings.send_to_langfuse(saved.service, record, keys) == (
        "not sent (Langfuse off in the settings)"
    )
    langfuse_on(saved, monkeypatch)
    assert ratings.send_to_langfuse(saved.service, record, keys) == (
        "not sent (no trace for this message)"
    )
    spans = Spans(saved.service.settings.span_store)
    _, trace = spans.add("send", 5, layer="channel", message=str(message.message_id))
    got = []

    def answer(request):
        got.append(json.loads(request.content))
        return httpx.Response(200, json={})

    sent_ = ratings.send_to_langfuse(saved.service, record, keys, httpx.MockTransport(answer))
    assert sent_ == "sent" and [g["name"] for g in got] == [f"wasel.{m}" for m in ratings.MARKS]
    assert {g["traceId"] for g in got} == {trace} and got[2]["value"] == 0
    assert got[2]["comment"] == "Owner: Arabic missing (L1)" and got[0]["dataType"] == "BOOLEAN"

    def refuse(request):
        return httpx.Response(401, json={})

    assert ratings.send_to_langfuse(saved.service, record, keys, httpx.MockTransport(refuse)) == (
        "not sent (HTTPStatusError)"
    )


def test_an_unreadable_trace_store_never_fails_a_saved_rating(saved, monkeypatch):  # noqa: F811
    """Review 2026-11-22, finding 11: the rating is saved and the page says why it was not sent."""
    import sqlite3

    message = sent(saved, "ORDER-1: What happened?")
    Spans(saved.service.settings.span_store).add("send", 5, layer="channel",
                                                 message=str(message.message_id))  # fmt: skip
    for name, value in (("LANGFUSE_PUBLIC_KEY", "pk"), ("LANGFUSE_SECRET_KEY", "sk")):
        monkeypatch.setenv(name, value)
    langfuse_on(saved, monkeypatch)

    def unreadable(*_):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(ratings, "message_trace", unreadable)
    page = post(saved, kind="message", subject=str(message.message_id), actor="Owner", **marks())
    assert "Rating saved; Langfuse: not sent (trace store unreadable: OperationalError)" in page
    assert len(SQLiteRatings(saved.service.database).latest("message")) == 1


def test_the_trace_lookup_reads_a_span_store_whose_path_has_a_hash(tmp_path):
    from types import SimpleNamespace

    store = tmp_path / "a#b" / "spans.sqlite3"
    store.parent.mkdir()
    _, trace = Spans(store).add("send", 5, layer="channel", message="m-1")
    service = SimpleNamespace(settings=SimpleNamespace(span_store=store), tracing=object())
    assert ratings.message_trace(service, "m-1") == trace


def test_the_calibration_set_is_imported_apart_from_real_cases(saved, tmp_path):  # noqa: F811
    path = tmp_path / "ratings.csv"
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "source", "story", "recipient", "kind", "expected_lang",
                         *ratings.MARKS, "note"])  # fmt: skip
        writer.writerow(["M01", "R1", "s", "Driver", "Opening", "Bilingual", "p", "f", "p", "p",
                         "Owner"])  # fmt: skip
    grades = tmp_path / "grades.json"
    grades.write_text(json.dumps({"rubric_version": "v2.1", "results": [
        {"id": "M01", "text": "Hello", "marks": {m: {"passed": True, "fault": "none"}
                                                for m in ratings.MARKS}}]}))  # fmt: skip
    assert ratings.import_calibration(saved.service.database, path, grades, at="2026-11-22") == {
        "people": 1,
        "grader": 1,
    }
    found = ratings.agreement(saved.service, "calibration")
    polite = next(m for m in found["marks"] if m["mark"] == "clear_and_polite")
    assert polite["with_grader"]["agree"] == 0 and found["messages"] == 1
    says = next(m for m in found["marks"] if m["mark"] == "says_what_it_must")
    assert says["grader_compared"] and says["with_grader"]["agree"] == 1
    assert ratings.agreement(saved.service, "live")["messages"] == 0


@pytest.mark.parametrize("rater", ["", "grader:me"])
def test_names_are_required_and_cannot_pose_as_the_grader(saved, rater):  # noqa: F811
    message = sent(saved, "ORDER-1: What happened?")
    with pytest.raises(ValueError, match="type your name"):
        ratings.rate_message(saved.service, message_id=str(message.message_id), rater=rater,
                             marks=ALL_PASS, faults={}, note="")  # fmt: skip


def test_every_fault_code_has_a_meaning_from_the_rubric():
    labels = ratings.fault_labels()
    codes = [code for found in ratings.fault_codes().values() for code in found]
    assert sorted(labels) == sorted(codes) and all(labels[c] for c in codes)
