"""Service targets (owner, 2026-11-22, monitoring plan M3): the app's one definition of each
target, worked out from the span store and the application database. The operations page shows
them; the same numbers are sent to Grafana (`monitoring`), whose alerts read them, so the page and
the alerts never disagree.

Each target allows a share of bad events (its budget). "Burn" is the bad share divided by the
budget: 1 uses the whole budget, 14.4 over one hour would use a 24-hour allowance in under two
hours. A window with fewer than `insights.ENOUGH` events is "too few to judge" and never fires.
The numbers are starting guesses (no real traffic yet), reviewed after the first real week.
"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from wasel_runtime.insights import ENOUGH, REPLY_TURNS, _ms, load_spans

FAST_BURN = 14.4  # a 24-hour allowance gone in under two hours
SLOW_BURN = 6.0  # over 6 hours: a 24-hour allowance gone in about 4 hours (monitoring plan step 5)


@dataclass(frozen=True)
class Target:
    key: str
    reads: str
    budget: float  # the share of events allowed to be bad


TARGETS = (
    Target("reply", "Replies to a person within 30 s", 0.05),
    Target("model", "Model calls that work, after any fallback", 0.02),
    Target("send", "Messages sent and confirmed", 0.01),
    Target("report", "Reports within 15 min of the last needed answer", 0.05),
    # EV18 (owner, 2026-11-25): the company's system answering our reads.
    Target("company", "Company system reads that work", 0.02),
)
REPLY_LIMIT_MS = 30_000
REPORT_LIMIT = timedelta(minutes=15)
SENDS = ("send", "frinzo_send")
# A read the company answered "no information" or "access denied" worked; only a read that got
# no usable answer (unavailable after retries, or data we cannot read) is bad.
COMPANY_BAD = ("temporarily_unavailable", "invalid_company_data")


def span_events(spans: list[dict]) -> dict[str, list[bool]]:
    """For each span-based target, one entry per event: True when it was bad."""
    events: dict[str, list[bool]] = {"reply": [], "model": [], "send": [], "company": []}
    by_id = {s["span_id"]: s for s in spans}
    for span in spans:
        failed = span["result"] in ("failed", "gave_up")
        if span["name"] in REPLY_TURNS and span["parent_id"] is None:
            events["reply"].append(_ms(span) > REPLY_LIMIT_MS)
        elif span["layer"] == "model_provider":
            # One model call is the outermost model step: its routes, calls and tries inside it
            # are the same call, and it fails only when every fallback and retry failed.
            parent = by_id.get(span["parent_id"] or "")
            if parent is None or parent["layer"] != "model_provider":
                events["model"].append(failed)
        elif span["name"] == "company_read":
            status = span["attributes"].get("wasel.read_status")
            events["company"].append(failed and (status is None or status in COMPANY_BAD))
        elif span["name"] in SENDS:
            parent = by_id.get(span["parent_id"] or "")
            if parent is not None and parent["name"] in SENDS:
                continue  # the Frinzo call inside a case message is the same send
            events["send"].append(failed)
    return events


def report_events(database_path, start: datetime, end: datetime) -> list[bool]:
    """Each first report made in the window: True when it came more than 15 min after the last
    answer attached to the case before it. Reports with no answer before them (the agent reported
    from company facts alone) are not counted."""
    if database_path is None:
        return []
    try:
        con = sqlite3.connect(Path(database_path).resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    with closing(con):
        try:
            rows = con.execute(
                "SELECT case_id, MIN(json_extract(payload,'$.created_at')) FROM "
                "coordination_proposals GROUP BY case_id"
            ).fetchall()
        except sqlite3.Error:
            return []
        found = []
        for case_id, first in rows:
            made = datetime.fromisoformat(first)
            if not (start <= made < end):
                continue
            answers = [
                datetime.fromisoformat(at)
                # Only replies saved as being about this case: a reply about another order on
                # the same thread is not this case's answer (review 2026-11-22, finding 7).
                for (at,) in con.execute(
                    "SELECT json_extract(m.payload,'$.received_at') FROM coordination_messages m "
                    "JOIN coordination_message_cases l ON l.message_id=m.message_id "
                    "WHERE l.case_id=? AND m.direction='inbound'",
                    (case_id,),
                )
                if at
            ]
            before = [at for at in answers if at <= made]
            if before:
                found.append(made - max(before) > REPORT_LIMIT)
    return found


def _window(events: dict[str, list[bool]]) -> dict[str, dict]:
    out = {}
    for target in TARGETS:
        found = events.get(target.key, [])
        bad = sum(found)
        row = {"events": len(found), "bad": bad, "enough": len(found) >= ENOUGH}
        if row["enough"]:
            row["share"] = bad / len(found)
            row["burn"] = round(row["share"] / target.budget, 2)
        out[target.key] = row
    return out


WINDOWS = (("1h", timedelta(hours=1)), ("6h", timedelta(hours=6)), ("24h", timedelta(hours=24)))


def windows(span_path, database_path, now: datetime) -> dict[str, dict[str, dict]]:
    """The last hour, 6 hours (the slower burn alert) and 24 hours, for every target."""
    result = {}
    for name, span in WINDOWS:
        start = now - span
        events = span_events(load_spans(span_path, start, now))
        events["report"] = report_events(database_path, start, now)
        result[name] = _window(events)
    return result


def missed_since(span_path, database_path, start: datetime, now: datetime) -> list[str]:
    """Targets over their allowance in [start, now), with enough events to judge (the release
    watch: only what happened after the release counts)."""
    events = span_events(load_spans(span_path, start, now))
    events["report"] = report_events(database_path, start, now)
    found = _window(events)
    return [t.reads for t in TARGETS if found[t.key]["enough"] and found[t.key]["burn"] > 1]


def status(span_path, database_path, now: datetime) -> list[dict]:
    """One line per target for the operations page: met, at risk (the last hour, or the last 6
    hours, is burning the budget fast), missed (the last 24 hours went over budget) or too few
    to judge."""
    found = windows(span_path, database_path, now)
    lines = []
    for target in TARGETS:
        day, hour = found["24h"][target.key], found["1h"][target.key]
        six = found["6h"][target.key]
        if not day["enough"]:
            state = "too few"
        elif day["burn"] > 1:
            state = "missed"
        elif (hour["enough"] and hour["burn"] > FAST_BURN) or (
            six["enough"] and six["burn"] > SLOW_BURN
        ):
            state = "at risk"
        else:
            state = "met"
        lines.append(
            {
                "key": target.key,
                "reads": target.reads,
                "allowed": f"{target.budget:.0%} may miss",
                "state": state,
                "events": day["events"],
                "bad": day["bad"],
            }
        )
    return lines


def for_service(service) -> list[dict] | None:
    """The page's lines for a running service; None when tracing is off."""
    if service.tracing is None:
        return None
    return status(
        service.settings.span_store, service.settings.application_database, service.clock()
    )
