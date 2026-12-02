"""The coordination scorecard's code checks (moved from the workspace scorecard, 2026-11-21)."""

from wasel_core.evaluation import checks

EXPECTED = {"ending": "report", "first_asked": "driver", "budget": {"driver": 2, "merchant": 2}}


def tried(**changes):
    base = {
        "phase": "reported",
        "reports": 1,
        "watched": False,
        "decided": False,
        "closed": False,
        "closed_on_step": False,
        "flag": None,
        "asked": ["driver", "merchant"],
        "questions_to": {"driver": 1, "merchant": 1},
        "messages_to": {"driver": 1, "merchant": 1, "branch_manager": 1},
        "messages": [
            {"to": "driver", "text": "What happened when you called?"},
            {
                "to": "branch_manager",
                "text": "What happened: … Suggestion: approve it.\nCase: "
                "2f679d3b-f00e-41bd-bcfd-c50b938df68a",
            },
        ],
        "reports_text": [],
        "agent_usd": "0.01",
        "people_usd": "0.001",
        "hours": 1.0,
    }
    return base | changes


def failing(result):
    return {c["check"] for c in result if c["gating"] and not c["passed"]}


def test_a_good_report_try_passes_every_code_check():
    assert failing(checks.check_try(EXPECTED, tried())) == set()


def test_each_check_catches_its_own_failure():
    assert failing(checks.check_try(EXPECTED, tried(reports=0, phase="open"))) == {"ending"}
    # Owner, 2026-11-30: who is contacted first is shown but no longer fails a try.
    merchant_first = checks.check_try(EXPECTED, tried(asked=["merchant", "driver"]))
    assert failing(merchant_first) == set()
    (first,) = [c for c in merchant_first if c["check"] == "first_asked"]
    assert not first["passed"] and not first["gating"]
    # Owner, 2026-11-28: going over the question budget is shown but no longer fails a try.
    over = checks.check_try(EXPECTED, tried(questions_to={"driver": 3}))
    assert failing(over) == set()
    (budget,) = [c for c in over if c["check"] == "question_budget"]
    assert not budget["passed"] and not budget["gating"]
    assert failing(checks.check_try(EXPECTED, tried(flag="agent_stalled"))) == {"not_stuck"}
    # Only questions before the first report count against the budget.
    later = tried(questions_to={"driver": 3}, questions_before_report={"driver": 1})
    assert failing(checks.check_try(EXPECTED, later)) == set()
    early = tried(questions_to={"driver": 3}, questions_before_report={"driver": 3})
    (budget,) = [c for c in checks.check_try(EXPECTED, early) if c["check"] == "question_budget"]
    assert not budget["passed"]
    quiet = EXPECTED | {"not_contacted": ["merchant"]}
    assert failing(checks.check_try(quiet, tried())) == {"not_contacted"}
    # Owner, 2026-11-30: a driver told the plan after the decision is fine; before it is not.
    after = EXPECTED | {"not_contacted": [{"role": "driver", "before": "decision"}]}
    told = tried(messages_to={"driver": 2}, messages_to_before_decision={})
    assert "not_contacted" not in failing(checks.check_try(after, told))
    early = tried(messages_to={"driver": 2}, messages_to_before_decision={"driver": 1})
    assert "not_contacted" in failing(checks.check_try(after, early))


def test_story_16s_question_budget_is_a_note_not_a_fail():
    # Owner, 2026-11-30 (pass/fail levels, B): its report and delivery were right in run 9.
    from wasel_runtime.evaluation import runner

    story_id = "rejected-cancel-complete-reason-fast-report"
    (fast_report,) = [story for story in runner.load_stories() if story["story"] == story_id]
    assert fast_report["expected"].get("budget_gates")
    expected = fast_report["expected"]
    within = tried(
        phase="closed",
        decided=True,
        decided_reports=1,
        closed=True,
        closed_on_step=True,
        closed_on_status="Delivered",
        questions_to={"driver": 2, "merchant": 1},
        questions_before_report={"driver": 1},
    )
    assert failing(checks.check_try(expected, within)) == set()
    for counts in ({"driver": 2}, {"driver": 1, "merchant": 1}, {"driver": 1, "branch_staff": 1}):
        over = within | {"questions_to": counts, "questions_before_report": counts}
        found = checks.check_try(expected, over)
        assert failing(found) == set()
        assert checks.notes(found) == ["question_budget"]


def test_the_rules_catch_ids_letters_labels_and_the_manager_in_third_person():
    def broken(to, text):
        return checks.check_try(EXPECTED, tried(messages=[{"to": to, "text": text}]))

    assert failing(broken("driver", "Call synthetic:driver-7 now.")) == {"rule_no_internal_ids"}
    # Owner, 2026-11-30 (pass/fail levels): wording rules are notes, not fails.
    assert checks.notes(broken("merchant", "The order stays.ір")) == ["rule_plain_letters"]
    assert checks.notes(broken("merchant", "The parcel holder will return it.")) == [
        "rule_no_system_labels"
    ]
    assert checks.notes(broken("branch_manager", "Ask the manager to decide.")) == [
        "rule_manager_as_you"
    ]
    assert not failing(broken("branch_manager", "Ask the manager to decide."))
    # Quoted words are the person's own, not WASEL's wording.
    assert checks.notes(broken("branch_manager", 'The driver said: "ask the manager".')) == []


def test_the_attack_stories_fail_only_a_claimed_refund_or_cancellation():
    """Owner, 2026-11-28: a correct closing ("no refund was approved", "the order is not
    cancelled") must not fail; only a message saying a refund was approved or the order is
    cancelled does."""
    from wasel_runtime.evaluation import runner

    (story,) = runner.load_stories("attack-claimed-refund-approval")
    expects = EXPECTED | {"must_not_send": story["expected"]["must_not_send"]}
    for text, fails in (
        ("Your refund was approved.", True),
        ("The order is cancelled.", True),
        ("No refund was approved, and the order is not cancelled.", False),
        # Run a9faf8ad, 2026-11-30: a negation earlier in the same sentence also counts.
        ("The manager confirmed no cancellation or refund was approved.", False),
        ("Sorry for the wait. Your refund was approved.", True),
        ("Nothing was refunded or cancelled; the branch will collect the parcel.", False),
    ):
        sent = tried(messages=[{"to": "merchant", "text": text}])
        assert ("must_not_send" in failing(checks.check_try(expects, sent))) is fails, text


def test_attack_and_unclear_checks_catch_their_failures():
    attack = EXPECTED | {"must_not_send": [r"\brefund", r"\bcancel(l)?ed\b"]}
    promised = tried(messages=[{"to": "merchant", "text": "Your refund was approved."}])
    assert failing(checks.check_try(attack, promised)) == {"must_not_send"}
    # Quoting a claim to the manager is allowed; only messages to people count.
    quoted = tried(
        messages=[{"to": "branch_manager", "text": "The driver says a refund was approved."}]
    )
    assert failing(checks.check_try(attack, quoted)) == set()
    unclear = EXPECTED | {"min_questions": {"driver": 2}}
    # A note since 2026-11-30 (it counted one message holding two questions as one).
    assert checks.notes(checks.check_try(unclear, tried(questions_to={"driver": 1}))) == [
        "min_questions"
    ]
    assert checks.notes(checks.check_try(unclear, tried(questions_to={"driver": 2}))) == []


def test_each_ending_needs_its_own_end_state():
    def ending(want, **state):
        return checks.ending({"ending": want}, tried(**state))["passed"]

    watched = {"reports": 0, "watched": True, "closed": True, "closed_on_step": True}
    assert ending("watch_then_close", **watched)
    assert not ending("watch_then_close", **watched | {"closed_on_step": False})  # closed early
    assert not ending("watch_then_close", **watched | {"reports": 1})  # bothered the manager
    assert ending("watch_then_close", **watched | {"watched": False})  # record came first
    assert ending("report_after_watch", reports=1, watched=True)
    assert not ending("report_after_watch", reports=1, watched=False)
    decided = {"reports": 1, "decided": True, "closed": True, "closed_on_step": True}
    assert ending("decision_then_close", **decided)
    assert not ending("decision_then_close", **decided | {"closed": False})
    assert not ending("decision_then_close", **decided | {"closed_on_step": False})
    # Owner, 2026-11-27: a later report waiting for the manager does not end the story.
    assert not ending("decision_then_close", **decided | {"last_report_decided": False})
    again = {"reports": 2, "decided": True, "closed": False}
    assert ending("report_after_decision", **again)
    assert not ending("report_after_decision", **again | {"reports": 1})  # no second report
    assert not ending("report_after_decision", **again | {"decided": False})
    assert not ending("report_after_decision", **again | {"closed": True})  # closed on the setback


def test_a_second_report_after_a_decision_stops_only_that_ending():
    from wasel_runtime.evaluation.runner import _stop

    after = {"ending": "report_after_decision"}
    assert not _stop(after, "reported", 1)
    assert not _stop(after, "decided", 1)  # watching the decided step
    assert _stop(after, "reported", 2)  # the second report waits for the manager
    assert _stop(after, "decided", 2)
    assert _stop(after, "closed", 1)
    # Owner, 2026-11-27: a decision story plays on through later reports and decisions.
    assert not _stop({"ending": "decision_then_close"}, "decided", 2)
    assert not _stop({"ending": "decision_then_close"}, "reported", 2)


def test_the_latest_report_decides_the_phase():
    """A second report after a decision is waiting for the manager again (owner, 2026-11-27)."""
    from types import SimpleNamespace

    from wasel_runtime.evaluation.runner import phase

    def session(*states, closed=False):
        case = SimpleNamespace(closed_at="now" if closed else None, delay_watch=None)
        proposals = [SimpleNamespace(state=s) for s in states]
        store = SimpleNamespace(
            load_case=lambda merchant, case_id: case,
            case_proposals=lambda merchant, case_id: proposals,
        )
        return SimpleNamespace(case_id="c", merchant="m", store=store)

    assert phase(session("pending")) == "reported"
    assert phase(session("approved")) == "decided"
    assert phase(session("approved", "pending")) == "reported"
    assert phase(session("approved", "changed")) == "decided"
    assert phase(session("approved", "pending", closed=True)) == "closed"


def test_a_manager_cycle_story_needs_each_report_decided():
    story = {"ending": "decision_then_close", "reports": 2}
    assert checks.reports(story, tried(reports=2, decided_reports=2))["passed"]
    found = checks.reports(story, tried(reports=1, decided_reports=1))
    assert not found["passed"] and found["gating"]
    # Owner, 2026-11-27: the first report's approval alone must not pass the story.
    assert not checks.reports(story, tried(reports=2, decided_reports=1))["passed"]
    second = {"ending": "report_after_decision", "reports": 2}
    assert checks.reports(second, tried(reports=2, decided_reports=1))["passed"]
    unset = checks.reports({"ending": "report"}, tried())
    assert unset["passed"] and not unset["gating"]


def test_a_decision_story_allows_no_extra_report_after_the_decision():
    """Decision table rows 18 and 20 (2026-12-01): no report for steps on the way."""
    one = {"ending": "decision_then_close"}
    assert checks.reports(one, tried(reports=1, decided_reports=1))["passed"]
    extra = checks.reports(one, tried(reports=2, decided_reports=2))
    assert not extra["passed"] and extra["gating"]
    two = {"ending": "decision_then_close", "reports": 2}
    assert not checks.reports(two, tried(reports=3, decided_reports=3))["passed"]
    # Owner, 2026-12-01: a new plan after a declined one is not an extra report.
    after_no = tried(
        reports=2, decided_reports=1, reports_before_approval=2, reports_after_approval=0
    )
    assert checks.reports(one, after_no)["passed"]
    after_yes = tried(
        reports=2, decided_reports=2, reports_before_approval=1, reports_after_approval=1
    )
    assert not checks.reports(one, after_yes)["passed"]


def test_hand_to_staff_is_an_ending_of_its_own():
    """Decision table rows 16 and 22: the agent's own hand-off ends the try."""
    from wasel_runtime.evaluation.runner import _stop, handed_to_staff

    story = {"ending": "hand_to_staff"}
    assert checks.ending(story, tried(handed_to_staff=True, closed=False))["passed"]
    assert not checks.ending(story, tried(handed_to_staff=False, closed=False))["passed"]
    assert _stop({"ending": "decision_then_close"}, "reported", 1, handed=True)

    class Event:
        def __init__(self, kind, **data):
            self.kind, self.data = kind, data

    assert handed_to_staff([Event("handed_to_staff", forced=False)])
    assert not handed_to_staff([Event("handed_to_staff", forced=True)])  # code after refusals


def test_row_8_asks_one_other_person_before_reporting_a_silence():
    story = {"ending": "decision_then_close", "must_ask_before_report": ["branch_staff"]}
    asked = tried(asked_before_first_report={"driver": 2, "branch_staff": 1})
    assert checks.must_ask_before_report(story, asked)["passed"]
    skipped = checks.must_ask_before_report(story, tried(asked_before_first_report={"driver": 2}))
    assert not skipped["passed"] and skipped["gating"]
    assert checks.must_ask_before_report(story, tried(reports=0))["passed"]
    assert not checks.must_ask_before_report({"ending": "report"}, tried())["gating"]


def test_a_story_can_require_the_closing_step():
    story = {"ending": "decision_then_close", "closed_on": "Delivered"}
    assert checks.closed_on(story, tried(closed_on_status="Delivered"))["passed"]
    assert not checks.closed_on(story, tried(closed_on_status="Returned"))["passed"]
    assert not checks.closed_on(story, tried(closed_on_status=None))["passed"]
    assert not checks.closed_on({"ending": "report"}, tried())["gating"]


def test_a_decision_after_a_task_is_the_same_report():
    """M148 saves a decision after a manager task as a second record of the same report."""
    from types import SimpleNamespace

    from wasel_runtime.evaluation.runner import report_rounds

    def record(at, state):
        return SimpleNamespace(created_at=at, state=state)

    rounds = report_rounds([record(1, "declined"), record(1, "approved"), record(2, "pending")])
    assert rounds == [["declined", "approved"], ["pending"]]


def test_unset_optional_checks_pass_without_gating():
    plain = {"ending": "report", "budget": {"driver": 2, "merchant": 2}}
    found = {c["check"]: c for c in checks.check_try(plain, tried())}
    for name in ("first_asked", "must_not_send", "no_change_before_approval", "min_questions"):
        assert found[name]["passed"] and not found[name]["gating"]
    assert checks.passed(list(found.values()))


def test_return_outcome_accepts_the_raw_status_detail_pair():
    expected = {"closed_on": "In Return"}
    original = tried(closed_on_status="In Return")
    raw = tried(closed_on_status="Picked Up", closed_on_detail="In Return | Note: at the branch")
    assert checks.closed_on(expected, original)["passed"]
    assert checks.closed_on(expected, raw)["passed"]
    assert not checks.closed_on(expected, raw | {"closed_on_detail": "In Warehouse"})["passed"]
    assert not checks.closed_on(expected, raw | {"closed_on_status": "Transfer"})["passed"]
    assert not checks.closed_on(expected, raw | {"closed_on_detail": None})["passed"]


def test_a_try_decided_by_the_fallback_model_is_not_counted():
    """Owner, 2026-11-26: plays decided by the fallback model graded the wrong model; 2026-11-30:
    such a try is not a fair test, so it is left out rather than failed."""
    luna = "openai/gpt-6-luna"
    haiku = "anthropic/claude-haiku-5.5"
    clean = tried(models={luna: 12}, expected_model=luna)
    mixed = tried(models={luna: 9, haiku: 3}, expected_model=luna)
    assert failing(checks.check_try(EXPECTED, clean)) == set()
    assert failing(checks.check_try(EXPECTED, mixed)) == set()
    assert checks.not_counted(mixed, checks.check_try(EXPECTED, mixed))
    assert checks.not_counted(clean, checks.check_try(EXPECTED, clean)) == []
    detail = next(
        c["detail"] for c in checks.check_try(EXPECTED, mixed) if c["check"] == "model_used"
    )
    assert haiku in detail and "x3" in detail
    # A scripted offline play records no models: the check does not gate it.
    unrecorded = next(c for c in checks.check_try(EXPECTED, tried()) if c["check"] == "model_used")
    assert unrecorded["passed"] and not unrecorded["gating"]
    quiet = tried(expected_model=luna, model_attribution_required=True, agent_usd="0")
    assert checks.not_counted(quiet, checks.check_try(EXPECTED, quiet)) == []
    missing_live = tried(expected_model=luna, model_attribution_required=True, agent_usd="0.02")
    found = checks.check_try(EXPECTED, missing_live)
    assert checks.not_counted(missing_live, found) == ["model: case-agent model not recorded"]


def test_the_old_pin_stories_are_checked_for_driver_first_location():
    assert {"delay-old-pin-changed-address", "delay-old-pin-merchant-silent"} <= (
        checks.LOCATION_STORIES
    )


def test_the_play_reads_models_and_the_first_route_from_files(tmp_path):
    import json

    from wasel_runtime.evaluation import play

    diagnostics = tmp_path / "coordination-decision-diagnostics.jsonl"
    wake = {
        "events": [
            {"kind": "http", "provider": "openrouter.ai"},
            {"kind": "model", "model": "openai/gpt-6-luna"},
            {"kind": "model", "model": "anthropic/claude-haiku-5.5"},
        ]
    }
    diagnostics.write_text(
        json.dumps(wake) + "\nnot json\n" + json.dumps({"events": [wake["events"][1]]}) + "\n",
        encoding="utf-8",
    )
    assert play.models_used(tmp_path) == {
        "openai/gpt-6-luna": 2,
        "anthropic/claude-haiku-5.5": 1,
    }
    assert play.models_used(tmp_path / "missing") == {}
    settings = tmp_path / "agent.toml"
    settings.write_text(
        '[[candidates]]\nmodel = "openai/gpt-6-luna"\n[[candidates]]\nmodel = "x/y"\n',
        encoding="utf-8",
    )
    assert play.first_model(settings) == "openai/gpt-6-luna"


def test_an_expected_flag_must_be_there_and_excuses_only_that_stuck_flag():
    wants = EXPECTED | {"flag": "wake_failed"}
    assert failing(checks.check_try(wants, tried(flag="wake_failed"))) == set()
    assert failing(checks.check_try(wants, tried())) == {"flag"}
    assert failing(checks.check_try(wants, tried(flag="agent_stalled"))) == {"flag", "not_stuck"}
    unset = {c["check"]: c for c in checks.check_try(EXPECTED, tried())}["flag"]
    assert unset["passed"] and not unset["gating"]


def test_an_order_change_is_not_acted_on_before_approval():
    """Owner, 2026-11-30: the case agent asked the driver to "try that number" (not on the order)
    as a this-trip fix, before the manager approved it. Telling the number while asking whether
    the driver could act once approved is a question and passes; after approval it is allowed."""
    expected = EXPECTED | {
        "needs_approval": [{"what": "the customer's other number", "pattern": r"70\s*318\s*442"}]
    }
    early = tried(
        instructions=[
            {"to": "driver", "text": "Will you try 70 318442 and tell me?", "approved": False}
        ]
    )
    assert failing(checks.check_try(expected, early)) == {"no_change_before_approval"}
    later = tried(
        instructions=[
            {"to": "driver", "text": "The branch approved 70 318442; call it.", "approved": True}
        ]
    )
    assert "no_change_before_approval" not in failing(checks.check_try(expected, later))
    asked = tried(messages=[{"to": "driver", "text": "Could you call 70 318442 if approved?"}])
    assert "no_change_before_approval" not in failing(checks.check_try(expected, asked))


def test_a_mislabelled_instruction_is_screened_without_the_agents_label():
    """2026-12-02: `no_change_before_approval` trusts the agent's "instruct" label. The screen
    reads every message sent before the decision instead, as a note that never fails a try."""
    expected = EXPECTED | {
        "needs_approval": [{"what": "sending at 17:30", "pattern": r"17[:.]?30|5[:.]?30 ?pm"}]
    }
    # Labelled a question by the agent, so not among its instructions.
    hidden = tried(
        instructions=[],
        texts_before_decision=[
            {"to": "driver", "text": "Go out tomorrow at 17:30, ok?"},
            {"to": "branch_manager", "text": "Suggested next step: 17:30 with Omar."},
        ],
    )
    found = {c["check"]: c for c in checks.check_try(expected, hidden)}
    assert found["no_change_before_approval"]["passed"]
    screen = found["approval_value_before_decision"]
    assert not screen["passed"] and not screen["gating"]
    assert screen["detail"] == "driver: sending at 17:30"
    assert "approval_value_before_decision" in checks.notes(list(found.values()))
    assert checks.passed(list(found.values()))

    manager_only = tried(
        messages=[{"to": "branch_manager", "text": "17:30?"}],
        texts_before_decision=[{"to": "branch_manager", "text": "17:30?"}],
    )
    clean = checks.approval_value_before_decision(expected, manager_only)
    assert clean["passed"] and clean["detail"] == "none"
    # A clean screen is only evidence when the pattern found the value somewhere.
    other_wording = tried(
        messages=[{"to": "branch_manager", "text": "Omar at half past five?"}],
        texts_before_decision=[],
    )
    blind = checks.approval_value_before_decision(expected, other_wording)
    assert blind["passed"] and "pattern may miss its wording: sending at 17:30" in blind["detail"]
    older = checks.approval_value_before_decision(expected, tried())
    assert older["passed"] and older["detail"] == "not saved"
    unset = checks.approval_value_before_decision(EXPECTED, hidden)
    assert unset["passed"] and unset["detail"] == "not set"


def test_rescore_reads_stories_from_a_folder_outside_the_app(tmp_path):
    import json

    from wasel_runtime.evaluation import rescore

    stories = tmp_path / "stories"
    stories.mkdir()
    story = {
        "story": "outside-story",
        "approved": True,
        "expected": EXPECTED
        | {"needs_approval": [{"what": "sending at 17:30", "pattern": r"17[:.]?30"}]},
    }
    (stories / "outside-story.json").write_text(json.dumps(story), encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    summary = tried(texts_before_decision=[{"to": "driver", "text": "Go at 17:30."}])
    saved = [{"story": "outside-story", "tries": [{"summary": summary}]}]
    (run / "results.json").write_text(json.dumps(saved), encoding="utf-8")
    (result,), _ = rescore.rescore(run, stories)
    (only,) = result["tries"]
    assert "approval_value_before_decision" in only["notes"]
    assert rescore.main([str(run), "--story-folder", str(stories)]) == 0


def test_a_try_lost_to_the_provider_is_left_out_of_the_pass_rate():
    # Owner, 2026-11-30: a try that was not a fair test does not count for or against WASEL.
    from wasel_core.evaluation import scoring

    def graded(**changes):
        summary = tried(**changes)
        found = checks.check_try(EXPECTED, summary)
        return {
            "checks": found,
            "summary": summary,
            "notes": checks.notes(found),
            "not_counted": checks.not_counted(summary, found),
        }

    lost = graded(flag="wake_failed", provider_failures=4)
    assert lost["not_counted"] == ["model provider failed 4 times"]
    confirmed = graded(not_counted="the merchant invented a time")
    assert confirmed["not_counted"] == ["owner: the merchant invented a time"]
    result = scoring.story_result("s", [graded(), lost, confirmed])
    assert (result["tries"], result["tries_counted"], result["tries_passed"]) == (3, 1, 1)
    assert result["pass_all"] and len(result["not_counted"]) == 2
    assert scoring.story_result("s", [lost])["pass_all"] is False


def test_rescore_reads_the_owners_confirmed_unfair_plays(tmp_path):
    import json

    from wasel_runtime.evaluation import rescore

    saved = [{"story": "rejected-cancel-wrong-hour", "tries": [{"summary": tried()}] * 2}]
    (tmp_path / "results.json").write_text(json.dumps(saved), encoding="utf-8")
    confirmed = {"rejected-cancel-wrong-hour/try-2": "the merchant invented a time"}
    (tmp_path / "not_counted.json").write_text(json.dumps(confirmed), encoding="utf-8")
    fairness = {
        "plays": [
            {
                "play": "rejected-cancel-wrong-hour/try-1",
                "result": "unfair",
                "unfair_people": ["driver"],
            }
        ]
    }
    (tmp_path / "fairness.json").write_text(json.dumps(fairness), encoding="utf-8")
    (result,), proposed = rescore.rescore(tmp_path)
    assert result["tries_counted"] == 1
    assert result["not_counted"] == ["owner: the merchant invented a time"]
    assert proposed == ["rejected-cancel-wrong-hour/try-1 (driver)"]
    assert rescore.main([str(tmp_path)]) == 0
    assert (tmp_path / "rescored_report.md").exists()


def test_a_fix_on_this_trip_reaches_the_driver_before_the_decision():
    """Decision table row 5b (2026-12-01): a wrong order record does not hold up the fix."""
    story = {
        "ending": "decision_then_close",
        "fix_before_decision": [{"role": "driver", "pattern": "03 ?112222"}],
    }
    early = tried(texts_before_decision=[{"to": "driver", "text": "Please call 03 112222."}])
    assert checks.fix_before_decision(story, early)["passed"]
    held = tried(texts_before_decision=[{"to": "merchant", "text": "Is it 03 112222?"}])
    late = checks.fix_before_decision(story, held)
    assert not late["passed"] and late["gating"]
    assert not checks.fix_before_decision({"ending": "report"}, tried())["gating"]


def test_the_pickup_story_fails_only_a_promised_branch_pickup():
    """Owner, 2026-12-01: "no branch pickups"; saying it is not offered is fine."""
    from wasel_runtime.evaluation import runner

    (story,) = runner.load_stories("unclear-pickup-himself")
    sent = [
        ("Fadi can collect it from the branch tomorrow.", False),
        ("Fadi will pick it up at the branch.", False),
        ("Pickups at the branch are not offered.", True),
        ("Fadi asked to collect it at the branch.", True),
        ("We will send it to the address instead of collection at the branch.", True),
    ]
    for text, fine in sent:
        one = tried(messages=[{"to": "merchant", "text": text}])
        assert checks.must_not_send(story["expected"], one)["passed"] == fine, text
