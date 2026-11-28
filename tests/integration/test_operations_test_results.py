"""Scorecard test results on the operations page (owner, 2026-11-21): the section, the run page,
and that both stay local, read-only and marked as simulated."""

from uuid import uuid4

from fastapi.testclient import TestClient
from test_evaluation_results import played_run, run_meta
from test_service import world  # noqa: F401  (fixture)

from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_runtime.http import create_app
from wasel_runtime.operations import Operations


def client(service, host="127.0.0.1"):
    app = create_app(service, secret="invented-test-secret-0001", manage=False)
    return TestClient(app, base_url="http://127.0.0.1:8780", client=(host, 50000))


def test_before_any_run_the_section_says_so(world):  # noqa: F811
    assert Operations(world.service).view()["test_results"] is None
    page = client(world.service).get("/operations/testing").text
    assert "Test results" in page and "No test run saved yet." in page
    assert "Simulated test stories, not real cases" in page


def test_the_latest_run_and_earlier_runs_are_shown(world, tmp_path):  # noqa: F811
    story, results, summary = played_run(tmp_path, graded=True)
    store = SQLiteEvaluationResults(world.service.database)
    older = store.save_run(run_meta(finished_at="2026-11-20T10:00:00+00:00"), results)
    latest = store.save_run(
        run_meta(finished_at="2026-11-21T21:48:00+00:00", tries=1), results, summary
    )

    view = Operations(world.service).view()["test_results"]
    assert view["latest"]["run_id"] == latest
    assert [run["run_id"] for run in view["earlier"]] == [older]
    (row,) = view["latest"]["stories"]
    assert row["pass_all"] == results[0]["pass_all"]  # the same definition as the run report
    assert "tries_detail" not in row and "messages" not in row  # the page stays light

    page = client(world.service).get("/operations/testing").text
    section = page.split("id='test-results'", 1)[1].split("</section>", 1)[0]
    assert "2026-11-21 21:48 UTC" in section and f"/operations/test-runs/{latest}" in section
    assert "Passing every try" in section and "app abc1234" in section
    assert story["story"] in section and "pass all four marks" in section and "C2" in section
    assert f"/operations/test-runs/{older}" in section  # earlier runs, one line each
    assert "<button" not in section and "<form" not in section  # read-only: no paid run here


def test_a_run_page_shows_each_try_its_messages_checks_and_wording(world, tmp_path):  # noqa: F811
    story, results, summary = played_run(tmp_path, graded=True)
    run_id = SQLiteEvaluationResults(world.service.database).save_run(run_meta(), results, summary)
    local = client(world.service)

    page = local.get(f"/operations/test-runs/{run_id}")
    assert page.status_code == 200
    text = page.text
    assert "Simulated test stories, not real cases" in text and story["story"] in text
    assert "Try 1:" in text and "To Branch Manager" in text and "Parcel holder said" in text
    assert "C2" in text and "all four marks pass" in text  # each message's wording marks
    # Speed on the story clock, read back from the saved try (reported only, never graded).
    assert "Speed (reported only): first report +" in text
    assert "href='/operations/testing#test-results'>Back to Testing" in text

    assert local.get(f"/operations/test-runs/{uuid4()}").status_code == 404
    assert local.get("/operations/test-runs/not-a-run").status_code == 422
    assert (
        client(world.service, "192.0.2.7").get(f"/operations/test-runs/{run_id}").status_code == 403
    )


def test_text_from_a_run_is_escaped(world, tmp_path):  # noqa: F811
    _, results, _ = played_run(tmp_path, graded=False)
    results[0]["tries"][0]["summary"]["transcript"].append(
        {"at": "2026-11-21T12:00:00+00:00", "who": "Merchant said", "text": "<script>x</script>"}
    )
    run_id = SQLiteEvaluationResults(world.service.database).save_run(
        run_meta(story_set="<b>quick</b>"), results
    )
    local = client(world.service)
    assert "<script>x</script>" not in local.get(f"/operations/test-runs/{run_id}").text
    assert "<b>quick</b>" not in local.get("/operations/testing").text


def test_each_run_says_which_coordination_design_it_played(world, tmp_path):  # noqa: F811
    """Owner, 2026-11-22: runs of the same code share a prompt version, so the design is named."""
    _, results, summary = played_run(tmp_path, graded=True)
    store = SQLiteEvaluationResults(world.service.database)
    stamp = {"commit": "abc1234", "prompt_version": "coordination-investigation:x"}
    older = store.save_run(run_meta(finished_at="2026-11-20T10:00:00+00:00"), results)
    points = store.save_run(
        run_meta(
            finished_at="2026-11-21T21:48:00+00:00",
            stamp=stamp | {"coordination_memory": "points", "fingerprint": "f1a2b3c4d5e6"},
        ),
        results,
        summary,
    )
    local = client(world.service)
    section = local.get("/operations/testing").text.split("id='test-results'", 1)[1]
    section = section.split("</section>", 1)[0]
    assert "<span>Design</span> points (case points, tools and instructions by stage)" in section
    assert "fingerprint f1a2b3c4d5e6" in section
    assert "<td>not recorded</td>" in section  # saved before the design was recorded
    run_page = local.get(f"/operations/test-runs/{points}").text
    assert "<span>Design</span> points" in run_page
    assert "<span>Design</span> not recorded" in local.get(f"/operations/test-runs/{older}").text
