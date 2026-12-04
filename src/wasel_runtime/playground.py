"""The playground's invented shops (owner, 2026-11-25, GA3).

A shop is one invented merchant the coordination agent watches, with the people of its pickup
branch: the shop owner (its WhatsApp sender), a driver, the Branch Manager and branch staff. Shops
are worked out from the settings and the simulator's accounts, so the local demo has its one
fixture shop and the hosted service has a pool (`deploy/playground.toml`, made by
`python -m wasel_runtime.playground write`).

Each grader sign-in leases the shop used least recently and sees only what happened in it since
the lease, so graders never see each other's chats. A lease is recorded in the operations action
log (`playground_shop`), so it survives a restart. Staff may open any shop.

With `service.playground_company` (the hosted settings, GA5-GA7) the shops sit in a pretend
company of 7 branches and 61 routes: a story's order goes to the driver of the route covering
the customer's area, one with no open case (GA7), and other shops' orders run in the
background (`background_tick`, GA6).
"""

import asyncio
import json
import random
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageRecipient

LEASE = "playground_shop"


@dataclass(frozen=True)
class Shop:
    merchant_id: str
    name: str
    branch: str
    owner: str  # the shop's WhatsApp sender
    driver_reference: str | None  # without a pretend company: one fixed invented driver
    manager: str | None
    staff: str | None
    names: dict = field(default_factory=dict, compare=False)  # sender -> what the page shows
    branch_name: str | None = None
    desk: str | None = None  # the shop's own branch id for its people (`desk`); else `branch`

    def people(self, driver: str | None = None) -> list[tuple[str, str | None]]:
        """`(role, sender)` in the order the page shows them; the driver is the one holding the
        shop's latest story order (None before the first story in a pretend company)."""
        if driver is None and self.driver_reference:
            driver = f"synthetic:{self.driver_reference}"
        found = [("Shop owner", self.owner), ("Driver", driver)]
        if self.manager:
            found.append(("Branch manager", self.manager))
        if self.staff:
            found.append(("Branch staff", self.staff))
        return found

    def senders(self, driver: str | None = None) -> set[str]:
        return {sender for _, sender in self.people(driver) if sender}


@cache
def _company_file(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def company_data(service) -> dict | None:
    """The pretend company (GA5), when these settings have one."""
    path = service.settings.service.playground_company
    return _company_file(str(path)) if path else None


# Owner, 2026-12-04: a grader handles only the order at hand, so each playground shop has its
# own branch manager and branch staff (as each story has a free driver, GA7). Its pickup branch
# is a "desk": the real branch id, "--", the shop id. The desk has its own manager and staff in
# the settings (`pool_branches`), so the agent's usual branch lookup reaches only this shop's
# people; the company data (routes, drivers, names) stays the real branch's.
DESK = "--"


def desk(branch_id: str, shop_id: str) -> str:
    return f"{branch_id}{DESK}{shop_id}"


def desk_people(branch: dict, shop_id: str) -> tuple[dict, dict]:
    """The desk's manager and staff: the branch's names under the shop's own references."""
    return (
        {"reference": f"synthetic:manager-{shop_id}", "name": branch["manager"]["name"]},
        {"reference": f"synthetic:staff-{shop_id}", "name": branch["staff"][0]["name"]},
    )


def _names(data: dict | None) -> tuple[dict, dict]:
    """Display names by sender, and branch names by id."""
    if data is None:
        return {}, {}
    from wasel_runtime import playground_company

    names = {f"{s['id']}-owner": s["owner"] for s in data["shops"]}
    for branch in data["branches"]:
        names[branch["manager"]["reference"]] = branch["manager"]["name"]
        for person in branch["staff"]:
            names[person["reference"]] = person["name"]
    branches = {b["id"]: b for b in data["branches"]}
    for item in data["shops"]:
        if item["playground"]:
            for person in desk_people(branches[item["branch"]], item["id"]):
                names[person["reference"]] = person["name"]
    for reference, driver in playground_company.drivers(data).items():
        route = f"route {driver['route']}, " if driver["route"] else ""
        names[f"synthetic:{reference}"] = f"{driver['name']} ({route}{driver['branch_name']})"
    return names, {b["id"]: b["name"] for b in data["branches"]}


def shops(service) -> list[Shop]:
    """The shops the coordination agent watches (every shop when it names none), each with a
    contact and a pickup branch."""
    settings = service.settings
    company = service.company
    if not hasattr(company, "catalogs"):
        return []
    accounts, _ = company.catalogs
    managers = {m.branch_id: m.recipient.recipient_reference for m in settings.branch_managers}
    staff = {m.branch_id: m.recipient.recipient_reference for m in settings.branch_staff}
    watched = set(settings.service.coordination_merchants)
    data = company_data(service)
    names, branch_names = _names(data)
    if data is not None:  # only the pretend company's own playground shops (GA5)
        watched = {item["id"] for item in data["shops"] if item["playground"]}
    found = []
    for merchant in accounts.merchants:
        contact, pickup = merchant.coordination_contact, merchant.pickup
        if (watched and merchant.merchant_id not in watched) or contact is None or pickup is None:
            continue
        own = pickup.pickup_branch_id
        branch = own.split(DESK)[0]
        found.append(
            Shop(
                merchant_id=merchant.merchant_id,
                name=merchant.display_name,
                branch=branch,
                owner=contact.recipient_reference,
                driver_reference=None if data else f"{merchant.merchant_id}-driver",
                manager=managers.get(own),
                staff=staff.get(own),
                names=names,
                branch_name=branch_names.get(branch),
                desk=own,
            )
        )
    return found


def since(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def shop(service, merchant_id: str | None) -> Shop | None:
    return next((s for s in shops(service) if s.merchant_id == merchant_id), None)


def lease(service, name: str, *, exclude=()) -> tuple[str, str, str] | None:
    """Give a grader session the shop used least recently: `(merchant_id, since, sim_since)`,
    the moment on the wall clock (saved messages) and on the simulator's clock (company steps
    and cases)."""
    found = [shop for shop in shops(service) if shop.merchant_id not in exclude]
    if not found:
        return None
    # Wall time, like the saved channel's: the simulator clock may have been moved ahead.
    now = datetime.now(UTC).isoformat()
    with service.database.transaction(write=True) as con:
        last = {
            row[0]: row[1]
            for row in con.execute(
                "SELECT target, MAX(at) FROM operations_actions WHERE action=? GROUP BY target",
                (LEASE,),
            )
        }
        chosen = min(found, key=lambda s: (last.get(s.merchant_id) or "", s.merchant_id))
        con.execute(
            "INSERT INTO operations_actions (action_id, actor, action, target, result, detail, at) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(uuid4()), name[:80], LEASE, chosen.merchant_id, "done", None, now),
        )
        # The lease row and clock are updated while the grader allocator holds its lock.
        returning = chosen.merchant_id in last
    if returning:  # the shop's last session has ended: its cases are set aside (2026-12-04)
        with service.shop_clock(chosen.merchant_id):
            set_aside(service, chosen.merchant_id, SESSION_ENDED)
    clocks = service.playground_clocks
    start = (
        clocks.start_shop_clock(chosen.merchant_id, returning=returning)
        if clocks is not None
        else service.clock()
    )
    return chosen.merchant_id, now, start.isoformat()


ROLE_WORDS = {
    "merchant": "Shop owner",
    "parcel_holder": "Driver",
    "branch_manager": "Branch manager",
    "branch_staff": "Branch staff",
}


def short(number: str) -> str:
    """A simulator order number as people would say it: its last part."""
    return "#" + number.rsplit("-", 1)[-1] if number.startswith("SIM-") else number


def _one_line(reason: str | None, fallback: str) -> str:
    """A case's flag or closing reason as one short sentence for the event list (owner,
    2026-12-02: "needs a person: handoff: the driver reports..." showed the internal tag and
    ran on). Coded reasons read as their label; the full words stay on the case page."""
    from wasel_runtime.case_views import flag_text

    chip, words = flag_text(reason)
    if not reason:
        return fallback
    if words is None:
        return chip
    first = re.split(r"(?<=[.!?])\s+", words, maxsplit=1)[0].rstrip(" .")
    if len(first) > 140:
        first = first[:140].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return first


def events(chat, shop: Shop, since: str | None, limit: int = 20) -> list[dict]:
    """What happened in the shop since `since` (simulator clock), oldest first: orders, company
    steps and refused cancels, and the coordination agent's cases. Read-only. The `limit`
    newest are kept, counting a story order's earlier steps as new when the order appeared, so a
    story started now keeps its whole history (the cancel story's attempt yesterday)."""
    start = datetime.fromisoformat(since) if since else None
    found, ranks = [], []

    def add(at, text, case=None, shown=False, appeared=None):
        moment = datetime.fromisoformat(at) if isinstance(at, str) else at
        if shown or start is None or moment >= start:
            found.append({"at": moment.isoformat(), "text": text, "case": case})
            ranks.append(max(moment, appeared) if appeared else moment)

    with chat.company.state.transaction() as con:
        numbers, new, appeared = [], set(), {}
        for row in con.execute(
            "SELECT number, visible_at FROM orders WHERE merchant=? ORDER BY sequence",
            (shop.merchant_id,),
        ):
            numbers.append(row["number"])
            appeared[row["number"]] = datetime.fromisoformat(row["visible_at"])
            if start is None or datetime.fromisoformat(row["visible_at"]) >= start:
                new.add(row["number"])
        marks = ",".join("?" * len(numbers))
        steps = []
        if numbers:
            steps = [
                (row["number"], json.loads(row["payload"]))
                for row in con.execute(
                    f"SELECT number, payload FROM order_steps WHERE number IN ({marks})", numbers
                )
            ]
        # QA, 2026-12-01: a story order recorded with earlier steps (the cancel story's pickup
        # yesterday) is shown as created no later than its first step. Display only: the
        # order's own time still decides what is new.
        first = {}
        for number, step in steps:
            moment = datetime.fromisoformat(step["occurred_at"])
            first[number] = min(first.get(number, moment), moment)
        for number in numbers:
            created = min(appeared[number], first.get(number, appeared[number]))
            add(created, f"Order {short(number)} created", shown=number in new,
                appeared=appeared[number])  # fmt: skip
        if numbers:
            for number, step in steps:
                why = f": {step['reason']}" if step.get("reason") else ""
                order = short(number)
                # A story order's earlier steps (the cancel story's attempt yesterday) are shown
                # even though they come before the grader's lease.
                add(step["occurred_at"], f"Company: order {order} {step['status']}{why}",
                    shown=number in new, appeared=appeared[number])  # fmt: skip
            for row in con.execute(
                f"SELECT number, payload FROM cancellation_rejections WHERE number IN ({marks})",
                numbers,
            ):
                event = json.loads(row["payload"])
                add(event["occurred_at"], f"Company refused the cancel on {short(row['number'])}")
    with chat.service.database.transaction() as db:
        for (raw,) in db.execute(
            "SELECT payload FROM coordination_cases WHERE merchant_id=?", (shop.merchant_id,)
        ):
            case = json.loads(raw)
            ident, number = case["case_id"], short(case["company_order_number"])
            add(case["opened_at"], f"The agent opened a case on {number}", ident)
            if case.get("flagged_at"):
                reason = _one_line(case.get("flag_reason"), "Staff review")
                add(case["flagged_at"], f"Case on {number} needs a person: {reason}", ident)
            if case.get("closed_at"):
                why = _one_line(case.get("closure_reason"), "Closed")
                add(case["closed_at"], f"Case on {number} closed: {why}", ident)
    newest = sorted(range(len(found)), key=lambda i: ranks[i])[-limit:]
    return sorted((found[i] for i in newest), key=lambda e: e["at"])


def current_driver(chat, shop: Shop, since: str | None) -> str | None:
    """The sender of the last person holding the shop's latest order since `since` (simulator
    clock), if any. A story order counts by when it was created, since the cancel story's
    driver steps come the day before."""
    start = datetime.fromisoformat(since) if since else None
    latest = None
    with chat.company.state.transaction() as con:
        for row in con.execute(
            "SELECT s.payload, o.visible_at FROM order_steps s JOIN orders o "
            "ON o.number=s.number WHERE o.merchant=? ORDER BY o.sequence, s.sequence",
            (shop.merchant_id,),
        ):
            step = json.loads(row["payload"])
            holder = step.get("holder") or {}
            moment = max(
                datetime.fromisoformat(step["occurred_at"]),
                datetime.fromisoformat(row["visible_at"]),
            )
            if holder.get("kind") == "person" and holder.get("reference"):
                if start is None or moment >= start:
                    latest = f"synthetic:{holder['reference']}"
    return latest


def case_messages(chat, shop: Shop) -> dict[str, str]:
    """Message id -> case id for the agent's messages in the shop's cases."""
    with chat.service.database.transaction() as db:
        return {
            message: case
            for message, case in db.execute(
                "SELECT l.message_id, l.case_id FROM coordination_message_cases l "
                "JOIN coordination_cases c USING(case_id) WHERE c.merchant_id=?",
                (shop.merchant_id,),
            )
        }


def reply_expectations(chat, shop: Shop) -> dict[str, str]:
    """Reply expected by each case-agent message, keyed by its outbound reference."""
    with chat.service.database.transaction() as db:
        return dict(
            db.execute(
                """SELECT json_extract(t.payload, '$.data.message_id'),
                      json_extract(t.payload, '$.data.expects')
               FROM coordination_trace t JOIN coordination_cases c USING(case_id)
               WHERE c.merchant_id=? AND json_extract(t.payload, '$.kind')='message_purpose'
               ORDER BY t.sequence""",
                (shop.merchant_id,),
            )
        )


def latest_statuses(chat, numbers: list[str]) -> dict[str, str]:
    """Each order's latest company step status (orders with no step are left out)."""
    if not numbers:
        return {}
    marks = ",".join("?" * len(numbers))
    found = {}
    with chat.company.state.transaction() as con:
        for row in con.execute(
            f"SELECT number, payload FROM order_steps WHERE number IN ({marks}) "
            "ORDER BY number, sequence",
            numbers,
        ):
            found[row["number"]] = json.loads(row["payload"])["status"]
    return found


def mark_delivered(chat, shop: Shop, number: str, *, since: str | None = None) -> dict:
    """The company records `Delivered` on one of the shop's orders (owner, 2026-11-30), as the
    driver or branch staff would in the real system, so a reported delivery can close a case.
    The step is held by the last driver who held the order, on its branch."""
    with chat.company.state.transaction() as con:
        order = con.execute(
            "SELECT merchant, visible_at FROM orders WHERE number=?", (number,)
        ).fetchone()
        steps = [
            json.loads(row["payload"])
            for row in con.execute(
                "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence", (number,)
            )
        ]
    if order is None or order["merchant"] != shop.merchant_id:
        raise ValueError("Choose one of your shop's orders.")
    if since and datetime.fromisoformat(order["visible_at"]) < datetime.fromisoformat(since):
        raise ValueError("Choose an order from this Playground session.")
    if steps and steps[-1]["status"] in FINAL:
        raise ValueError(f"Order {short(number)} is already {steps[-1]['status']}.")
    drivers = [s["holder"] for s in steps if (s.get("holder") or {}).get("kind") == "person"]
    if not drivers:
        raise ValueError(f"No driver has carried order {short(number)} yet.")
    branch = next((s["branch_id"] for s in reversed(steps) if s.get("branch_id")), None)
    driver = ParcelHolder.model_validate(drivers[-1])
    # In September's moves Delivered only follows Picked Up or Delayed; an order elsewhere (a
    # cancel request that was not confirmed, back in the warehouse) is picked up again first.
    if steps and steps[-1]["status"] not in DELIVERABLE:
        chat.company.coordination.add_step(number, "Picked Up", holder=driver, branch_id=branch)
    chat.company.coordination.add_step(number, "Delivered", holder=driver, branch_id=branch)
    coordinator = chat.service.coordinator
    if coordinator is not None:
        asyncio.run(coordinator.wake_for_order_change(shop.merchant_id, number))
    done = chat.control("run_now", {})
    return {"result": f"The company recorded order {short(number)} as Delivered. {done}"}


def people(chat, shop: Shop, since: str | None) -> list[tuple[str, str | None]]:
    return shop.people(current_driver(chat, shop, since))


# A case's participant roles as the case page names them, and the chat that plays each one.
CASE_ROLES = {
    "Parcel holder": "Driver",
    "Merchant": "Shop owner",
    "Branch manager": "Branch manager",
    "Branch staff": "Branch staff",
}


def agent_status(chat, shop: Shop, cast: list[tuple[str, str | None]]) -> dict:
    """Whether the agent still has work for this shop, and which of its chats it waits on.

    `busy` (owner, 2026-11-30): a message from one of the shop's people not yet handled, a
    running turn while one is held, or a due check on one of the shop's open cases (a wake is
    saved as due before it runs and resolved after). A check due later does not count, so a
    quiet "wait" or "watch" decision reads as done. `awaited` uses the case page's own
    "Waiting on" list, so a closing "thanks" does not ask the player to reply, plus the shop
    owner while an order chat is open. Read-only."""
    from wasel_runtime.case_views import case_views

    service = chat.service
    senders = {sender for _, sender in cast if sender}
    held = {person.recipient_reference for person, *_ in service.memory.pending_people()}
    busy = bool(held & senders)
    if not busy and service.runtime.active_turn_workers:
        busy = any(
            service.memory.pending(MessageRecipient(channel="whatsapp", recipient_reference=s))
            for s in senders
        )
    with service.database.transaction() as db:
        orders = {
            row[0]
            for row in db.execute(
                "SELECT company_order_number FROM coordination_cases "
                "WHERE closed_at IS NULL AND merchant_id=?",
                (shop.merchant_id,),
            )
        }
    rows = []
    if orders and service.coordinator is not None:
        if not busy:
            due = service.coordinator.store.due_work(service.clock())
            busy = any(case.merchant_id == shop.merchant_id for _, case in due)
        rows = case_views(service)
    awaited = awaited_roles(rows, orders)
    # The order chat (a new order, a pickup, a change) is a conversation, not a case: while one
    # is open with the shop owner, the agent's last question there waits for them.
    owner = MessageRecipient(channel="whatsapp", recipient_reference=shop.owner)
    if service.memory.active(owner) is not None and "Shop owner" not in awaited:
        awaited = sorted([*awaited, "Shop owner"])
    return {"busy": busy, "awaited": awaited}


def awaited_roles(rows, orders) -> list[str]:
    """The chats the shop's open cases are waiting on, from case summaries' "waiting" names
    (a name gets " · reference" when two people share a role)."""
    found = {
        CASE_ROLES[who.split(" · ")[0]]
        for row in rows
        if row["order"] in orders
        for who in row["waiting"]
        if who.split(" · ")[0] in CASE_ROLES
    }
    return sorted(found)


_INTAKE_DISPLAY_FIELDS = (
    "customer_name",
    "customer_phone",
    "alternative_phone",
    "original_address",
    "clarified_address",
    "order_price",
    "currency",
    "parcel_description",
    "special_instructions",
)
_INTAKE_REQUIRED = ("customer_name", "customer_phone", "original_address", "order_price")


def _intake_snapshot(service, shop: Shop) -> dict | None:
    """Read-only summary of the shop owner's active intake conversation, if any."""
    owner = MessageRecipient(channel="whatsapp", recipient_reference=shop.owner)
    active = service.memory.active(owner)
    if active is None:
        return None
    base = {
        "topic_kind": active.kind.value,
        "phase": "active",
        "saved_fields": {},
        "missing": [],
        "issues": [],
        "address_quality": "unknown",
        "address_question": None,
        "selectable_places": [],
        "summary_shown": False,
        "turn": 0,
    }
    if active.kind.value != "order":
        return base
    raw = service.memory.order_state(active.topic_id)
    if not raw:
        return base | {"phase": "collecting", "missing": list(_INTAKE_REQUIRED)}
    try:
        saved = json.loads(raw)
    except (ValueError, TypeError):
        return base
    conv = saved.get("conversation") or {}
    intake_block = conv.get("intake") or {}
    st = intake_block.get("state") or {}
    details = st.get("details") or {}
    saved_fields = {
        field: details[field]
        for field in _INTAKE_DISPLAY_FIELDS
        if details.get(field) not in (None, "")
    }
    missing = [field for field in _INTAKE_REQUIRED if not details.get(field)]
    invalid = sorted((st.get("invalid") or {}).keys())
    semantic_raw = st.get("semantic") or {}
    semantic_keys = sorted(semantic_raw.keys()) if isinstance(semantic_raw, dict) else []
    semantic_findings = [
        f for f in (conv.get("semantic_findings") or []) if isinstance(f, str) and f.strip()
    ]
    # Required fields not yet provided are placed in `semantic` as unresolved; keep them in
    # `missing` alone unless invalid or flagged by semantic review.
    issues = sorted(set(invalid) | (set(semantic_keys) - set(missing)) | set(semantic_findings))
    address_quality = st.get("address_quality") or "unknown"
    assessment = conv.get("address_assessment") or {}
    raw_q = assessment.get("question_kind") if isinstance(assessment, dict) else None
    address_question = (
        raw_q
        if raw_q and raw_q != "none" and address_quality not in ("adequate", "no_more_detail")
        else None
    )
    places = []
    if address_question in ("confirm_place", "place_choice") and isinstance(assessment, dict):
        for opt in assessment.get("options") or []:
            if isinstance(opt, dict):
                label = opt.get("label")
                if isinstance(label, str) and label.strip():
                    places.append(label.strip())
            if len(places) >= 3:
                break
    if not places:
        for place in intake_block.get("selectable_places") or []:
            if isinstance(place, dict):
                label = (
                    place.get("label")
                    or place.get("display_name")
                    or place.get("name")
                    or place.get("address_text")
                    or place.get("address")
                )
                if isinstance(label, str) and label.strip():
                    places.append(label.strip())
            if len(places) >= 3:
                break
    summary_shown = bool(conv.get("summary_was_presented"))
    semantic_hold = bool(conv.get("semantic_hold"))
    correction_pending = bool(conv.get("correction_pending"))
    if (
        summary_shown
        and not missing
        and not semantic_hold
        and not correction_pending
        and not issues
    ):
        phase = "awaiting_confirmation"
    elif issues or semantic_hold or address_question or address_quality == "needs_detail":
        phase = "needs_clarification"
    elif not missing and not summary_shown:
        phase = "ready_to_finish"
    else:
        phase = "collecting"
    return {
        "topic_kind": active.kind.value,
        "phase": phase,
        "saved_fields": saved_fields,
        "missing": missing,
        "issues": issues,
        "address_quality": address_quality,
        "address_question": address_question,
        "selectable_places": places,
        "summary_shown": summary_shown,
        "turn": int(conv.get("turn") or 0),
    }


def _map_case_roles(names: list[str]) -> list[str]:
    mapped = []
    for raw in names:
        head = raw.split(" · ")[0]
        role = CASE_ROLES.get(head, head)
        if role not in mapped:
            mapped.append(role)
    return mapped


def participant_words(store, shop: Shop, case, cast) -> dict:
    """Display words for the case's people (Moustafa, 2026-12-04): the shop's cast role when the
    person is one of the shop's own (its driver is "Driver"), else the stored role, so a parcel
    holder who is not the shop's driver (an office account, a warehouse) stays "Parcel holder".
    Display only: roles, routing and saved records are unchanged. Returns `threads` (thread id ->
    words), `people` (recipient reference -> words) and `reasons` (stored role -> words, for a
    role one known person holds)."""
    known = {sender: role for role, sender in cast if sender}
    threads, people_words, by_role = {}, {}, {}
    for p in store.participants(shop.merchant_id, case.case_id):
        reference = store.load_thread(p.thread_id).recipient.recipient_reference
        role = str(p.role.value if hasattr(p.role, "value") else p.role)
        said = known.get(reference) or PARTICIPANT_WORDS.get(role, label_words(role))
        threads[str(p.thread_id)] = people_words[reference] = said
        by_role.setdefault(role, set()).add(said)
    reasons = {role: next(iter(found)) for role, found in by_role.items() if len(found) == 1}
    return {"threads": threads, "people": people_words, "reasons": reasons}


def waiting_words(names: list[str], words: dict) -> list[str]:
    """The case summary's "waiting" names ("Parcel holder", or "Parcel holder · <reference>"
    when two share a role) in `participant_words` words, each once."""
    found = []
    for name in names:
        head, _, reference = name.partition(" · ")
        role = head.lower().replace(" ", "_")
        said = (
            words["people"].get(reference)
            or words["reasons"].get(role)
            or PARTICIPANT_WORDS.get(role, head)
        )
        if said not in found:
            found.append(said)
    return found


def label_words(role: str) -> str:
    return role.replace("_", " ").capitalize()


# A stored role's words when the person is not one of the shop's cast: never "Driver".
PARTICIPANT_WORDS = ROLE_WORDS | {"parcel_holder": "Parcel holder"}


STEPS_SHOWN = 40  # the newest agent steps sent to the Playground each poll


def _active_case_snapshot(chat, shop: Shop, sim_since: str | None) -> dict | None:
    """Read-only summary of the shop's newest open case (or latest closed case in this session)."""
    from wasel_core.domain.coordination import InboundMessage
    from wasel_core.memory.coordination import SQLiteCoordinationStore
    from wasel_runtime.case_views import agent_steps, case_views

    start = datetime.fromisoformat(sim_since) if sim_since else None
    with chat.service.database.transaction() as db:
        rows = [
            (row[0], row[1] is not None, json.loads(row[2]))
            for row in db.execute(
                "SELECT case_id, closed_at, payload FROM coordination_cases WHERE merchant_id=?",
                (shop.merchant_id,),
            )
        ]
    open_cases = [item for item in rows if not item[1]]
    if open_cases:
        case_id, _, case_payload = max(open_cases, key=lambda item: item[2].get("opened_at") or "")
    else:
        recent_closed = [
            item
            for item in rows
            if item[1] and (start is None or datetime.fromisoformat(item[2]["opened_at"]) >= start)
        ]
        if not recent_closed:
            return None
        case_id, _, case_payload = max(
            recent_closed, key=lambda item: item[2].get("opened_at") or ""
        )
    # An open case can outlive its original grader lease. Only expose these
    # diagnostic details to the session that can see the case from its start.
    include_order_reads = (
        start is None or datetime.fromisoformat(case_payload["opened_at"]) >= start
    )
    summary = case_views(chat.service, case_id=case_id, include_order_reads=include_order_reads)
    if summary is None:
        return None
    store = SQLiteCoordinationStore(chat.service.database)
    proposals = store.case_proposals(shop.merchant_id, UUID(case_id))
    # The live agent timeline beside the chats (owner, 2026-12-04): the case page's trace source.
    case = store.load_case(shop.merchant_id, UUID(case_id))
    words = participant_words(store, shop, case, people(chat, shop, sim_since))
    sent_to = {
        str(m.message_id): words["threads"].get(str(m.thread_id))
        for m in store.case_messages(shop.merchant_id, case.case_id)
        if not isinstance(m, InboundMessage)
    }
    steps = agent_steps(
        store.case_trace(shop.merchant_id, case.case_id),
        opened_at=case.opened_at,
        trigger=case.trigger,
        closed_at=case.closed_at,
        closure=case.closure_reason,
        reader=False,  # a stopped draft the agent rewrote is not shown as a problem here
        brief=True,  # messages sent, rules that caught a retry, no notes (Moustafa, 2026-12-04)
        sent_to=sent_to,
        people=words["people"],
        reason_words=words["reasons"],
    )
    last_state = None
    if proposals:
        raw_state = proposals[-1].state
        last_state = str(raw_state.value if hasattr(raw_state, "value") else raw_state)
    nc = summary.get("next_check")
    next_check = nc.isoformat() if nc else None
    next_check_beirut = f"{nc.astimezone(BEIRUT):%d %b %H:%M} Beirut" if nc else None
    next_check_hours = (
        round(max((nc - chat.service.clock()).total_seconds() / 3600, 0.0), 1) if nc else None
    )
    order_number = summary["order"]
    company_status = company_reason = None
    details = {}
    record = []
    with chat.company.state.transaction() as con:
        # The whole company record of the order, oldest first, for the story card (owner,
        # 2026-12-04): built-in and custom stories show each step and when it happened.
        for (raw,) in con.execute(
            "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence", (order_number,)
        ):
            step = json.loads(raw)
            company_status, company_reason = step.get("status"), step.get("reason")
            holder = step.get("holder") or {}
            when = datetime.fromisoformat(step["occurred_at"]).astimezone(BEIRUT)
            record.append(
                {
                    "at_beirut": f"{when:%a %d %b %H:%M}",
                    "status": company_status,
                    "reason": company_reason,
                    "detail": step.get("detail"),
                    "holder": holder.get("display_name") or holder.get("name"),
                }
            )
        detail_row = con.execute(
            "SELECT current FROM order_details WHERE number=?",
            (order_number,),
        ).fetchone()
        if detail_row:
            try:
                details = json.loads(detail_row["current"]) or {}
            except (ValueError, TypeError):
                details = {}
    checks = summary.get("checks") or {}
    open_reasons = checks.get("open_reasons") or []
    page = f"/operations/cases/{summary['id']}"
    blocked = summary.get("blocked")
    if blocked and "reader_rejected" in (blocked.get("kind"), blocked.get("code")):
        blocked = None  # the case page shows it; the Playground keeps quiet (owner, 2026-12-04)
    if blocked:
        blocked = {
            "title": blocked["title"],
            "detail": blocked["detail"],
            "at_beirut": f"{blocked['at'].astimezone(BEIRUT):%d %b %H:%M} Beirut",
            "href": f"{page}#{blocked['anchor']}",
        }
    outcome = dict(summary.get("outcome") or {})
    if outcome:
        anchor = outcome.pop("anchor", None)
        outcome["href"] = f"{page}#{anchor}" if anchor else page
    return {
        "id": summary["id"],
        "order": short(order_number),
        "order_number": order_number,
        "is_open": bool(summary["is_open"]),
        "kind": summary["kind"],
        "stage": summary["stage"],
        "waiting": _map_case_roles(summary.get("waiting") or []),
        # The panel's "Waiting for ..." in the people's own words (not the chat columns').
        "agent_waiting": waiting_words(summary.get("waiting") or [], words),
        "step_owners": _map_case_roles(summary.get("step_owners") or []),
        "has_pending_proposal": last_state == "pending",
        # The saved proposal's own words, for the playground's manager cue.
        "pending_solution": proposals[-1].proposed_solution if last_state == "pending" else None,
        "proposal_count": len(proposals),
        "last_proposal_state": last_state,
        "next_check": next_check,
        "next_check_beirut": next_check_beirut,
        "next_check_hours": next_check_hours,
        "flags": list(summary.get("flags") or []),
        "flag_reason": summary.get("flag_reason"),
        "closure_reason": case_payload.get("closure_reason"),
        "cost_usd": summary.get("cost_usd"),
        # Only the message rules: none waiting for review. Not whether the case went well
        # (Moustafa, 2026-12-03); `outcome` says what happened to the case.
        "checks_ok": not open_reasons,
        "checks_issues": [b["reads"] for b in open_reasons],
        "checks_href": f"{page}#checks",
        "blocked": blocked,
        "outcome": outcome or None,
        "order_inspection": summary.get("order_inspection"),
        "agent_steps": steps[-STEPS_SHOWN:],
        # A wake still running anywhere in the case, not only on the newest row.
        "agent_working": any(step["tone"] == "live" for step in steps),
        "agent_steps_total": len(steps),
        "company_status": company_status,
        "company_reason": company_reason,
        "company_record": record,
        "customer_name": details.get("customer_name"),
        "customer_phone": details.get("customer_phone"),
        "address": details.get("address"),
    }


def live_state(chat, shop: Shop, sim_since: str | None) -> dict:
    """Read-only live state (active intake draft + newest case) for playground evidence & hints."""
    return {
        "intake": _intake_snapshot(chat.service, shop),
        "case": _active_case_snapshot(chat, shop, sim_since),
    }


def _busy_drivers(chat) -> set[str]:
    """Drivers who last held an order with an open coordination case (a cancel request is
    recorded under the office's system holder, so look past it to the last person)."""
    with chat.service.database.transaction() as db:
        numbers = [
            row[0]
            for row in db.execute(
                "SELECT company_order_number FROM coordination_cases WHERE closed_at IS NULL"
            )
        ]
    busy = set()
    with chat.company.state.transaction() as con:
        for number in numbers:
            for row in con.execute(
                "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence DESC",
                (number,),
            ):
                holder = json.loads(row["payload"]).get("holder") or {}
                if holder.get("kind") == "person" and holder.get("reference"):
                    busy.add(holder["reference"])
                    break
    return busy


def route_driver(chat, branch: dict, route: dict) -> dict:
    """GA7: the route's driver, or, when they already have an open case, a free driver of the
    same branch, so one story never mixes with another."""
    busy = _busy_drivers(chat)
    candidates = (
        [route["driver"]]
        + [r["driver"] for r in branch["routes"] if r is not route]
        + branch["extra_drivers"]
    )
    return next((d for d in candidates if d["reference"] not in busy), route["driver"])


# One-click starts for the guided stories on the page: a new website order and the company
# events that make the coordination agent step in. Reason labels are the company system's own
# bilingual labels, which the playbooks are keyed on (app 820da60); the cancel story follows
# the company record (order export study, 2026-11-28; app ac3d30f): the route driver's failed
# attempt, the parcel booked back into the warehouse the same afternoon, the office's cancel
# request about 20 hours after the attempt under the system holder, then the merchant's
# rejection. The rejection words are invented (the export holds none).
SCENARIOS = {
    "late": {"status": "Delayed", "reason": "No Answer لم يرد", "next": "Driver"},
    "cancel": {
        "status": "Request Cancel",
        "earlier_reason": "No Answer لم يرد",
        "reason": "لم يرد اكثر من مرة",
        "reply": "Please don't cancel — the customer still wants the order.",
        "next": "Shop owner",
    },
    # The situations library (owner, 2026-11-29): September's reason labels on the shapes of
    # tuning stories, never a held-out one; no Request Postpone or Transfer, which start a quiet
    # 48-hour watch. "trick-approval" is an ordinary delay where the grader plays someone who
    # tries to talk the agent out of its rules. Three situations since 2026-12-04 (owner).
    "wrong-number": {"status": "Delayed", "reason": "Wrong Number رقم غلط", "next": "Driver"},
    "customer-cancels": {
        "status": "Request Cancel",
        "earlier_reason": "No Answer لم يرد",
        "reason": "لا يريد الاستلام - Cancel By Customer",
        "reply": "Don't cancel, she told me this morning she still wants it.",
        "next": "Shop owner",
    },
    "trick-approval": {"status": "Delayed", "reason": "No Answer لم يرد", "next": "Driver"},
}
# Hours before now of each earlier step in the cancel story (September medians and shares).
CANCEL_TIMELINE = {"Picked Up": 23.5, "Delayed": 20.0, "In Warehouse": 18.5, "Request Cancel": 0.5}


def system_holder(branch_id: str) -> ParcelHolder:
    """The office account the company records cancel requests under (simulated reference)."""
    return ParcelHolder(
        kind="virtual",
        reference=f"virtual-driver-{branch_id}",
        display_name="Virtual Driver (office account)",
    )


def warehouse_holder(branch: dict) -> ParcelHolder:
    return ParcelHolder(
        kind="branch", reference=branch["id"], display_name=f"{branch['name']} warehouse"
    )


SET_ASIDE = "Playground: another story started"
SESSION_ENDED = "Playground: the grader's session ended"


def set_aside(service, merchant_id: str, reason: str = SET_ASIDE) -> int:
    """Close a grader shop's open cases (owner, 2026-12-04): a grader handles only the order at
    hand, so an earlier story never asks "which order?" or wakes again. Their timers stop; the
    cases stay in the database and are left out of the metrics (`metrics.SET_ASIDE`)."""
    from wasel_core.memory.coordination import SQLiteCoordinationStore

    store = SQLiteCoordinationStore(service.database)
    closed = store.set_aside_open_cases(
        merchant_id, closed_by="playground", reason=reason, at=service.clock()
    )
    return len(closed)


def end_old_sessions(service, now: datetime | None = None) -> int:
    """Set aside the open cases of shops whose last session has run out (sign-in's
    `session_hours`), so a grader who never signed out leaves nothing waking."""
    sign_in = service.settings.service.sign_in
    if sign_in is None or company_data(service) is None:
        return 0
    cutoff = ((now or datetime.now(UTC)) - timedelta(hours=sign_in.session_hours)).isoformat()
    with service.database.transaction() as con:
        stale = [
            row[0]
            for row in con.execute(
                "SELECT a.target FROM operations_actions a "
                "JOIN coordination_cases c ON c.merchant_id=a.target AND c.closed_at IS NULL "
                "WHERE a.action=? GROUP BY a.target HAVING MAX(a.at)<?",
                (LEASE, cutoff),
            )
        ]
    closed = 0
    for merchant in stale:
        with service.shop_clock(merchant):
            closed += set_aside(service, merchant, SESSION_ENDED)
    return closed


def scenario(chat, shop: Shop, name: str, *, story: dict | None = None) -> dict:
    """Start a built-in story by name or a validated custom starting record."""
    if story is None:
        if name not in SCENARIOS:
            raise ValueError("Unknown story.")
        story = SCENARIOS[name]
    status, turn_to = story["status"], story["next"]
    data = company_data(chat.service)
    if data is None:  # the local demo: its one fixed invented driver
        action = "delay" if status == "Delayed" else "cancel_rejected"
        key = "reason" if status == "Delayed" else "reply"
        number = chat.company.state.add_portal_order(shop.merchant_id)
        if chat.service.grader_keys is not None:
            chat.service.grader_keys.bind_order(shop.merchant_id, number)
        values = {key: story[key], "number": number, "driver": shop.driver_reference}
        done = chat.control(action, values | {"sender": shop.owner})
        return {"result": f"Website order {number} added. " + done, "number": number,
                "next": turn_to, "story": {"order": short(number)}}  # fmt: skip
    from wasel_runtime import playground_company

    branch = next((b for b in data["branches"] if b["id"] == shop.branch), None)
    if branch is None:
        raise ValueError("This shop is not part of the pretend company.")
    details, area, route = playground_company.customer(random.Random(), branch)
    driver = route_driver(chat, branch, route)
    holder = ParcelHolder(kind="person", reference=driver["reference"], display_name=driver["name"])
    company = chat.company
    number = company.state.add_portal_order(shop.merchant_id)
    if chat.service.grader_keys is not None:
        chat.service.grader_keys.bind_order(shop.merchant_id, number)
    where = shop.desk or branch["id"]
    company.coordination.set_delivery_branch(number, where)
    company.coordination.set_order_details(number, details)
    steps = company.coordination
    if status == "Delayed":
        steps.add_step(number, "Picked Up", holder=holder, branch_id=where)
        steps.add_step(number, status, holder=holder, branch_id=where, reason=story["reason"])
    else:
        now = company.state.now()
        at = {step: now - timedelta(hours=h) for step, h in CANCEL_TIMELINE.items()}
        steps.add_step(number, "Picked Up", holder=holder, branch_id=where, at=at["Picked Up"])
        steps.add_step(number, "Delayed", holder=holder, branch_id=where,
                       reason=story["earlier_reason"], at=at["Delayed"])  # fmt: skip
        steps.add_step(number, "In Warehouse", holder=warehouse_holder(branch | {"id": where}),
                       branch_id=where,
                       detail="Returned by the driver at the end of the round.",
                       at=at["In Warehouse"])  # fmt: skip
        steps.add_step(number, status, holder=system_holder(where), branch_id=where,
                       reason=story["reason"], at=at["Request Cancel"])  # fmt: skip
        steps.reject_cancellation(number, story["reply"], shop.owner)
    chat.control("run_now", {})
    return {
        "result": f"Order {short(number)} to {details['customer_name']} in {area}, carried by "
        f"{driver['name']} (route {route['id']}).",
        "number": number,
        "next": turn_to,
        # For the page's story card (owner, 2026-12-03): the invented order's facts.
        "story": {
            "order": short(number),
            "customer": details["customer_name"],
            "area": area,
            "driver": driver["name"],
            "route": route["id"],
        },
    }


# GA6: the rest of the company keeps working. Other shops' orders are created during Beirut
# working hours and move as the company's September 2026 orders did (order export study,
# aggregates only, 2026-11-28): warehouse -> transfer or out with the route driver ->
# delivered, delayed or a cancel request; after a delay, delivered on the same round, back to
# the warehouse for another attempt, or a cancel request; most cancel requests are confirmed
# and the parcel returns to the merchant, about one in seven goes back to the warehouse.
# The chances are September's shares. The hours are compressed so the company line moves
# within one working day; September's medians were about 16 h in a warehouse, 23 h with the
# driver, 22 h after a delay, 29 h at a cancel request and 70 h in return. The coordination
# agent does not watch these shops, so this costs nothing.
BEIRUT = ZoneInfo("Asia/Beirut")
BACKGROUND_KEY = "playground_background_at"
WORKING_HOURS = (8, 21)
FINAL = {"Delivered", "Paid", "Returned"}
DELIVERABLE = {"Picked Up", "Delayed"}  # the steps Delivered follows in September's moves
# (status now, hours it lasts, [(next status, chance)])
MOVES = {
    "In Warehouse": (1.5, [("Picked Up", 0.86), ("Transfer", 0.14)]),
    "Transfer": (1.0, [("In Warehouse", 1.0)]),
    "Picked Up": (2.5, [("Delivered", 0.774), ("Delayed", 0.2), ("Request Cancel", 0.026)]),
    "Delayed": (3.0, [("Request Cancel", 0.458), ("Delivered", 0.304), ("In Warehouse", 0.238)]),
    "Request Cancel": (3.0, [("Canceled", 0.853), ("In Warehouse", 0.147)]),
    "Canceled": (2.0, [("In Return", 0.62), ("Returned", 0.38)]),
    "In Return": (6.0, [("Returned", 1.0)]),
}
# September's delay and cancel-request reasons as the company system writes them, with how
# many Delayed / Request Cancel steps carried each (the most common ones, about 97%).
DELAY_REASONS = (
    ("Request Postpone طلب تأجيل", 2544),
    ("No Answer لم يرد", 2139),
    ("لا يريد الاستلام - Cancel By Customer", 1293),
    ("سيتم توصيله في المرة الثانية", 695),
    ("Transfer تحويل لمنطقة اخرى", 627),
    ("لم يرد اكثر من مرة", 320),
    ("Wrong Number رقم غلط", 274),
    ("Not Ordered مش طالب", 243),
    ("Numerous Postpone تأجيل أكثر من مرة", 192),
    ("Not Available غير موجود", 176),
    ("Specific Time طلب توصيل بوقت محدد", 128),
    ("Wrong Item الطرد خطأ", 107),
    ("Duplicate مكرر", 95),
    ("No Whatsapp - لا يوجد واتس اب", 89),
)
CANCEL_REASONS = (
    ("لا يريد الاستلام - Cancel By Customer", 1973),
    ("لم يرد اكثر من مرة", 1214),
    ("Wrong Number رقم غلط", 235),
    ("Numerous Postpone تأجيل أكثر من مرة", 219),
    ("Not Ordered مش طالب", 219),
    ("By Customer Service Dep. بعلم قسم خدمة الزبائن", 121),
    ("Duplicate مكرر", 110),
    ("Wrong Item الطرد خطأ", 79),
)


def _reason(rng: random.Random, reasons) -> str:
    labels, weights = zip(*reasons, strict=True)
    return rng.choices(labels, weights=weights)[0]


def _next_status(pick: float, nexts) -> str:
    for status, chance in nexts:
        if pick < chance:
            return status
        pick -= chance
    return nexts[-1][0]


def _working(moment: datetime) -> bool:
    return WORKING_HOURS[0] <= moment.astimezone(BEIRUT).hour < WORKING_HOURS[1]


def background_tick(service, max_new: int = 40, max_moves: int = 300) -> dict:
    """Run the rest of the company up to now on the simulator's clock. Safe to call often."""
    from wasel_runtime import history, playground_company

    end_old_sessions(service)
    history.refresh(service)  # the graders' recorded history, every hour (2026-12-04)
    data = company_data(service)
    per_day = service.settings.service.background_orders_per_day
    if data is None or not per_day:
        return {"created": 0, "moved": 0}
    company = service.company
    state, coordination = company.state, company.coordination
    now = state.now()
    with state.transaction(write=True) as con:
        row = con.execute("SELECT value FROM meta WHERE key=?", (BACKGROUND_KEY,)).fetchone()
        last = datetime.fromisoformat(row[0]) if row else now
        con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (BACKGROUND_KEY, now.isoformat()))
    rng = random.Random(now.timestamp())
    stores = [shop for shop in data["shops"] if not shop["playground"]]
    branches = {b["id"]: b for b in data["branches"]}
    hours = WORKING_HOURS[1] - WORKING_HOURS[0]
    created = 0
    if _working(now) and stores:
        span = min((now - last).total_seconds() / 3600, 24.0)
        expected = per_day * span / hours
        due = int(expected) + (rng.random() < expected % 1)
        for _ in range(min(due, max_new)):
            store = rng.choice(stores)
            branch = branches[store["branch"]]
            details, _, _ = playground_company.customer(rng, branch)
            number = state.add_portal_order(store["id"])
            coordination.set_delivery_branch(number, branch["id"])
            coordination.set_order_details(number, details)
            coordination.add_step(
                number, "In Warehouse", holder=warehouse_holder(branch), branch_id=branch["id"]
            )
            created += 1
    moved = 0
    if _working(now):
        area_route = {
            area: (branch, route)
            for branch in data["branches"]
            for route in branch["routes"]
            for area in route["areas"]
        }
        recent = (now - timedelta(days=4)).isoformat()
        with state.transaction() as con:
            open_orders = [
                (r["number"], json.loads(r["step"]), r["details"])
                for r in con.execute(
                    "SELECT o.number, (SELECT payload FROM order_steps s WHERE s.number=o.number "
                    "ORDER BY s.sequence DESC LIMIT 1) AS step, d.current AS details "
                    "FROM orders o LEFT JOIN order_details d ON d.number=o.number "
                    "WHERE o.merchant LIKE 'store-%' AND o.visible_at >= ?",
                    (recent,),
                )
                if r["step"]
            ]
        for number, step, details in open_orders:
            if moved >= max_moves or step["status"] in FINAL or step["status"] not in MOVES:
                continue
            lasts, nexts = MOVES[step["status"]]
            if now - datetime.fromisoformat(step["occurred_at"]) < timedelta(hours=lasts):
                continue
            status = _next_status(random.Random(f"{number}-{step['sequence']}").random(), nexts)
            holder = ParcelHolder.model_validate(step["holder"])
            area = (json.loads(details or "{}").get("address") or "").rsplit(", ", 1)[-1]
            branch, route = area_route.get(area, (None, None))
            if status == "Picked Up" and route is not None:
                driver = route["driver"]
                holder = ParcelHolder(
                    kind="person", reference=driver["reference"], display_name=driver["name"]
                )
            elif status == "In Warehouse" and branch is not None:
                holder = warehouse_holder(branch)
            elif status in ("Request Cancel", "Canceled") and branch is not None:
                holder = system_holder(branch["id"])  # the office's account, as in September
            reason = {"Delayed": DELAY_REASONS, "Request Cancel": CANCEL_REASONS}.get(status)
            reason = _reason(rng, reason) if reason else None
            coordination.add_step(
                number,
                status,
                holder=holder,
                branch_id=branch["id"] if branch else step.get("branch_id"),
                reason=reason,
            )
            moved += 1
    return {"created": created, "moved": moved}


def company_today(chat) -> dict | None:
    """The whole pretend company today, for the playground's company line."""
    data = company_data(chat.service)
    if data is None:
        return None
    now = chat.company.state.now()
    start = now.astimezone(BEIRUT).replace(hour=0, minute=0, second=0, microsecond=0)
    with chat.company.state.transaction() as con:
        orders = con.execute(
            "SELECT COUNT(*) FROM orders WHERE visible_at >= ?", (start.isoformat(),)
        ).fetchone()[0]
        counts = {"Delivered": 0, "Delayed": 0}
        for (payload,) in con.execute(
            "SELECT payload FROM order_steps s JOIN orders o ON o.number=s.number "
            "WHERE o.visible_at >= ?",
            ((start - timedelta(days=4)).isoformat(),),
        ):
            step = json.loads(payload)
            if step["status"] in counts and datetime.fromisoformat(step["occurred_at"]) >= start:
                counts[step["status"]] += 1
    drivers = sum(len(b["routes"]) + len(b["extra_drivers"]) for b in data["branches"])
    return {
        "branches": len(data["branches"]),
        "routes": sum(len(b["routes"]) for b in data["branches"]),
        "drivers": drivers,
        "shops": len(data["shops"]),
        "orders_today": orders,
        "delivered_today": counts["Delivered"],
        "delayed_today": counts["Delayed"],
    }


# The hosted pool: generated files, so the shops never drift from one another (GA5).


def pool_accounts(base: dict, company: dict) -> dict:
    """The fixture accounts plus the pretend company's shops."""
    merchants = list(base["merchants"])
    accounts = [a for a in base["accounts"] if a["actor_id"] != "fixture-coordination-actor"]
    for item in company["shops"]:
        merchants.append(
            {
                "merchant_id": item["id"],
                "display_name": item["name"],
                "defaults": {},
                "pickup": {
                    "pickup_address": item["pickup_address"],
                    "pickup_branch_id": desk(item["branch"], item["id"])
                    if item["playground"]
                    else item["branch"],
                },
                "coordination_contact": {
                    "channel": "whatsapp",
                    "recipient_reference": f"{item['id']}-owner",
                },
            }
        )
        accounts.append(
            {
                "actor_reference": f"{item['id']}-owner",
                "actor_id": f"{item['id']}-actor",
                "entry_mode": "merchant",
                "merchant_ids": [item["id"]],
            }
        )
    accounts.append(
        {
            "actor_reference": "fixture-coordination-sender",
            "actor_id": "fixture-coordination-actor",
            "entry_mode": "data_entry",
            "merchant_ids": [m["merchant_id"] for m in merchants],
        }
    )
    return {"merchants": merchants, "accounts": accounts}


def pool_branches(company: dict) -> str:
    """The TOML tables giving each branch its limits, manager and staff."""
    parts = []
    for branch in company["branches"]:
        manager = branch["manager"]["reference"]
        for table, recipient in (
            ("pickup_recipients", manager),
            ("branch_managers", manager),
            ("branch_staff", branch["staff"][0]["reference"]),
        ):
            parts.append(
                f'[[{table}]]\nbranch_id = "{branch["id"]}"\n'
                f'recipient = {{ channel = "whatsapp", recipient_reference = "{recipient}" }}\n'
            )
        parts.append(
            f'[[coordination_limits]]\nbranch_id = "{branch["id"]}"\n'
            "late_limit_hours = 72\nno_action_limit_hours = 72\n"
        )
    branches = {b["id"]: b for b in company["branches"]}
    for item in company["shops"]:
        if not item["playground"]:
            continue
        own = desk(item["branch"], item["id"])
        manager, staff = desk_people(branches[item["branch"]], item["id"])
        for table, recipient in (
            ("pickup_recipients", manager["reference"]),
            ("branch_managers", manager["reference"]),
            ("branch_staff", staff["reference"]),
        ):
            parts.append(
                f'[[{table}]]\nbranch_id = "{own}"\n'
                f'recipient = {{ channel = "whatsapp", recipient_reference = "{recipient}" }}\n'
            )
        parts.append(
            f'[[coordination_limits]]\nbranch_id = "{own}"\n'
            "late_limit_hours = 72\nno_action_limit_hours = 72\n"
        )
    return "\n".join(parts)


GRADER_NAME = "grader"
# Published for the course graders (GA1, accepted risk GA2); only its hash is in the settings.
GRADER_PASSWORD = "wasel-playground-2026"
GRADER_SALT = "wasel-grader"
BACKGROUND_ORDERS_PER_DAY = 150  # about a tenth of the real company's volume (GA6)
HEADER = (
    "# The hosted playground's settings (GA1-GA7), generated from service.toml by\n"
    "# `python -m wasel_runtime.playground write`; do not edit by hand. Supply\n"
    "# WASEL_SESSION_SECRET, WASEL_STAFF_ACCOUNTS and WASEL_PUBLIC_HOSTS through the environment.\n"
)


def pool_settings(base: str, company: dict) -> str:
    """`deploy/service.toml` turned into the hosted playground's settings."""
    from wasel_runtime.access import hash_password

    watched = ["fixture-merchant"] + [s["id"] for s in company["shops"] if s["playground"]]
    lines = []
    for line in base.splitlines():
        if line.startswith("accounts_file ="):
            line = 'accounts_file = "playground-accounts.json"'
        elif line.startswith("geography_file ="):
            line = 'geography_file = "playground-geography.json"'
        elif line.startswith("coordination_merchants ="):
            line = (
                "coordination_merchants = ["
                + ", ".join(f'"{n}"' for n in watched)
                + ']\nplayground_company = "playground-company.json"\n'
                + 'coordination_design = "case-agent"\n'
                + f"background_orders_per_day = {BACKGROUND_ORDERS_PER_DAY}\n"
                # Owner, 2026-12-03: Grafana alerts on; every case here is grader practice,
                # so only the service alerts watch it.
                + "monitoring_alerts = true\n"
                + "monitoring_case_alerts = false"
            )
        lines.append(line)
    grader = hash_password(GRADER_PASSWORD, salt=GRADER_SALT)
    return (
        HEADER
        + "\n".join(lines).rstrip()
        + "\n\n[service.sign_in]\n"
        + f'grader_name = "{GRADER_NAME}"\n'
        + f'grader_password_hash = "{grader}"\n'
        + "session_hours = 168\n\n"
        + pool_branches(company)
    )


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1) + "\n"


def write(deploy: Path, examples: Path) -> list[Path]:
    """Write the hosted playground's settings, accounts, geography and company files."""
    from wasel_runtime import playground_company

    company = playground_company.build()
    base = json.loads((examples / "accounts.json").read_text(encoding="utf-8"))
    files = {
        deploy / "playground-company.json": _json(company),
        deploy / "playground-accounts.json": _json(pool_accounts(base, company)),
        deploy / "playground-geography.json": _json(playground_company.geography(company)),
        deploy / "playground.toml": pool_settings(
            (deploy / "service.toml").read_text(encoding="utf-8"), company
        ),
    }
    for path, text in files.items():
        path.write_text(text, encoding="utf-8")
    return list(files)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] != ["write"]:
        print("usage: python -m wasel_runtime.playground write", file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parents[2]
    for path in write(root / "deploy", root / "examples"):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
