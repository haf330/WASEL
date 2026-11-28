"""Saved-order experiment (2026-11-25): WASEL's saved order beside the company record, off by
default. Offline checks only; whether it helps the agent is measured by live story runs."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from test_coordination_order_details import read

from wasel_core.coordination.agent import CaseAgentBase
from wasel_core.coordination.tools import CaseTools
from wasel_core.domain.logistics import LogisticsReadStatus
from wasel_runtime.evaluation.session import MERCHANT, SheetSavedOrders, StorySession

APP = Path(__file__).resolve().parents[2]
SIMULATOR = APP / "examples/simulator.toml"

SHEET = {
    "id": "saved-order-check",
    "family": "delay",
    "entry": "delay",
    "steps": [{"status": "Delayed", "holder": "driver", "reason": "No Answer لم يرد"}],
    "current": {"customer_phone": "03 111222"},
    "submitted": None,
    "saved_order": {"customer_phone": "03 112222", "map_link": "https://maps.google.com/?q=1,2"},
    "people": {},
    "times": {"steps": ["0 10:00"], "now": "0 10:15"},
}


class Evidence:
    def __init__(self):
        self.added = []

    def add_evidence(self, merchant, evidence):
        self.added.append(evidence)
        return len(self.added)


def tools_for(number, saved_orders=None):
    tools = CaseTools.__new__(CaseTools)
    tools.merchant_id = MERCHANT
    tools.case = SimpleNamespace(case_id=uuid4(), company_order_number=number)
    tools.store, tools.clock = Evidence(), lambda: datetime.now(UTC)
    tools.saved_orders = saved_orders
    return tools


def test_a_resumed_unsent_report_gets_the_agents_switch(monkeypatch):
    from wasel_core.coordination import agent as coordination
    from wasel_core.domain.coordination import ProposalState

    seen = []

    async def capture(tools, proposal, contact):
        seen.append(tools.saved_orders)

    monkeypatch.setattr(coordination, "send_proposal", capture)
    reader = SheetSavedOrders(SHEET, "SIM-1")
    case = SimpleNamespace(merchant_id=MERCHANT, case_id=uuid4())
    proposal = SimpleNamespace(state=ProposalState.PENDING, proposal_id=uuid4())
    host = SimpleNamespace(
        store=SimpleNamespace(case_proposals=lambda m, c: [proposal], find_thread=lambda c: None),
        policy=SimpleNamespace(branch_manager_for=lambda branch: "manager"),
        messenger=None,
        company=None,
        clock=lambda: datetime.now(UTC),
        agent=SimpleNamespace(saved_orders=reader),
        _trace=lambda *a, **k: None,
    )
    wake = SimpleNamespace(
        case=case,
        history=SimpleNamespace(delivery_branch_id="b", current_step=None),
    )
    asyncio.run(coordination.CaseCoordinator._resume_unsent_proposal(host, wake))
    assert seen == [reader]


def test_the_switch_is_off_by_default():
    assert CaseAgentBase.saved_orders is None and CaseTools.saved_orders is None
    tools = tools_for("SIM-1")
    result = {"found": True, "current": {"customer_phone": "03 111222"}}
    assert tools._with_saved_order(dict(result), result["current"]) == result


def test_a_sheet_without_a_company_copy_builds_an_order_without_one(tmp_path):
    session = StorySession(SHEET, tmp_path / "story", None, SIMULATOR)
    found = read(session.company, session.number)
    assert found.status == LogisticsReadStatus.FOUND
    assert found.details.originally_submitted is None
    assert found.details.current.customer_phone == "03 111222"


def test_switched_on_the_saved_order_sits_beside_the_record_labelled_not_proof():
    reader = SheetSavedOrders(SHEET, "SIM-1")
    tools = tools_for("SIM-1", reader)
    current = {"customer_phone": "03 111222", "address": "Invented street 5, Beirut"}
    result = tools._with_saved_order({"found": True, "current": current}, current)
    saved = result["wasel_saved_order"]
    assert "not proof" in saved["what_it_is"] and "intake can be wrong" in saved["what_it_is"]
    assert saved["values"]["map_link"] == "https://maps.google.com/?q=1,2"
    # Only fields both sides hold are compared; the map link has no company field.
    assert saved["differences_from_company_now"] == {
        "customer_phone": {"company_now": "03 111222", "wasel_saved": "03 112222"}
    }
    assert [e.kind for e in tools.store.added] == ["saved_order"]


def test_another_order_or_no_sheet_value_reads_as_no_saved_order():
    assert SheetSavedOrders(SHEET, "SIM-1").saved_order(MERCHANT, "SIM-2") is None
    assert SheetSavedOrders(SHEET, "SIM-1").saved_order("other", "SIM-1") is None
    assert SheetSavedOrders({}, "SIM-1").saved_order(MERCHANT, "SIM-1") is None
    tools = tools_for("SIM-1", SheetSavedOrders({}, "SIM-1"))
    assert tools._with_saved_order({"found": False}, {})["wasel_saved_order"] is None


def test_the_experiment_sheets_build(tmp_path):
    folder = APP.parent / "experiments/saved-order-crosscheck/stories"
    if not folder.is_dir():  # the sheets live in the workspace, not the app
        return
    for path in sorted(folder.glob("*.json")):
        story = json.loads(path.read_text(encoding="utf-8"))
        session = StorySession(story["sheet"], tmp_path / story["story"], None, SIMULATOR)
        assert session.number and story["sheet"]["saved_order"]


def _first_decision_input(tmp_path, at_start):
    from test_investigation_agent import Models, step

    models = Models()
    models.m["decide"].default = step("wait")

    def factory(store, messaging, company, policy, clock):
        coordinator = models.factory(store, messaging, company, policy, clock)
        with company.state.transaction() as con:
            number = con.execute("SELECT number FROM orders ORDER BY sequence").fetchone()[0]
        coordinator.agent.saved_orders = SheetSavedOrders(SHEET, number)
        coordinator.agent.saved_order_at_start = at_start
        return coordinator

    session = StorySession(SHEET, tmp_path / "story", factory, SIMULATOR)
    asyncio.run(session.open_case())
    assert models.m["decide"].seen, "the agent made no decision"
    return json.dumps(models.m["decide"].seen[0], ensure_ascii=False, default=str)


def test_at_start_the_saved_order_is_in_the_first_decision(tmp_path):
    seen = _first_decision_input(tmp_path, at_start=True)
    assert "wasel_saved_order" in seen and "03 112222" in seen and "not proof" in seen


def test_on_read_only_the_first_decision_has_no_saved_order(tmp_path):
    assert "wasel_saved_order" not in _first_decision_input(tmp_path, at_start=False)


def test_the_command_takes_both_switch_values():
    from wasel_runtime.evaluation.__main__ import parser

    def parsed(*extra):
        return parser().parse_args(["run", *extra]).saved_order

    assert parsed() is None
    assert parsed("--saved-order") == "on-read"
    assert parsed("--saved-order", "at-start") == "at-start"
