"""The hosted playground's recorded history (owner, 2026-12-04).

A grader's dashboards show the cases they play and this history, so Overview, Outcomes and
Quality are never empty. `history_plays.json.gz` holds 55 tuning stories played by the live case
agent on 2026-12-02 (invented people; generated in the workspace by
`experiments/playground-records/export_history.py`), under their own shop, `playground-history`,
which only graders see (`viewer_scope`).

Once a day the history is loaded again with its times moved so the plays end across the last
four weeks, oldest first: the dashboards' 7- and 30-day windows always hold it. Its case rows are
replaced in one transaction. Pending timers and held replies are left out, so a recorded case
never wakes the agent; no model call is made.
"""

import gzip
import json
import re
from datetime import UTC, datetime, timedelta, timezone
from functools import cache
from pathlib import Path
from uuid import uuid4

from wasel_runtime.viewer_scope import HISTORY

FILE = Path(__file__).with_name("history_plays.json.gz")
LOADED = "playground_history_loaded"
SPAN = timedelta(days=28)
EVERY = timedelta(hours=24)
ISO = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})?")
# Children first, for removal; inserted in the file's order (parents first).
REMOVE = (
    "coordination_marked_sent",
    "coordination_reply_holds",
    "coordination_trace",
    "coordination_causes",
    "coordination_evidence",
    "coordination_deadlines",
    "coordination_commitments",
    "coordination_proposals",
    "coordination_claims",
    "coordination_message_cases",
)


@cache
def plays() -> tuple[dict, ...]:
    return tuple(json.loads(gzip.decompress(FILE.read_bytes()))["plays"])


def _instant(match) -> datetime:
    found = datetime.fromisoformat(match.group(1) + (match.group(3) or "")).replace(
        microsecond=int(((match.group(2) or ".0")[1:] + "000000")[:6])
    )
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _moved(text: str, by: timedelta) -> str:
    """Every ISO time in `text` moved by `by`, written as it was (precision, zone)."""

    def one(match):
        zone, fraction = match.group(3), match.group(2)
        at = _instant(match) + by
        if zone and zone != "Z":
            sign = 1 if zone[0] == "+" else -1
            offset = timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6])) * sign
            at = at.astimezone(timezone(offset))
        body = at.strftime("%Y-%m-%dT%H:%M:%S")
        if fraction:
            body += "." + f"{at.microsecond:06d}"[: len(fraction) - 1].ljust(len(fraction) - 1, "0")
        return body + (zone or "")

    return ISO.sub(one, text)


def _span(play: dict) -> tuple[datetime, datetime]:
    """When the play's case opened and its last recorded moment (close, or latest trace)."""
    (case,) = play["tables"]["coordination_cases"]
    payload = json.loads(case["payload"])
    opened = _instant(ISO.match(payload["opened_at"]))
    times = [
        m for row in play["tables"]["coordination_trace"] for m in ISO.finditer(row["payload"])
    ]
    last = max([_instant(m) for m in times] + [opened])
    if payload.get("closed_at"):
        last = _instant(ISO.match(payload["closed_at"]))
    return opened, last


def _signed(payload: str) -> str:
    """A sent message's send record checks its request; the export renamed the recipient and
    the order, so the check is made again. Its time becomes the story clock's (`claimed_at`):
    the run saved it on the computer's clock, days apart from the story's."""
    from wasel_core.domain.messaging import TextMessage

    data = json.loads(payload)
    if data.get("send_result") and data.get("request"):
        request = TextMessage.model_validate(data["request"])
        data["send_result"]["input_fingerprint"] = request.fingerprint()
        data["send_result"]["recorded_at"] = (
            data.get("claimed_at") or data["send_result"]["recorded_at"]
        )
        return json.dumps(data, ensure_ascii=False)
    return payload


def _remove(con) -> None:
    cases = "(SELECT case_id FROM coordination_cases WHERE merchant_id=?)"
    threads = "(SELECT thread_id FROM coordination_threads WHERE recipient_reference LIKE ?)"
    marked = (
        "DELETE FROM coordination_marked_sent WHERE message_id IN "
        f"(SELECT message_id FROM coordination_messages WHERE thread_id IN {threads})"
    )
    con.execute(marked, ("history-%",))
    con.execute(
        f"DELETE FROM coordination_reply_holds WHERE thread_id IN {threads}", ("history-%",)
    )
    for table in REMOVE[2:]:
        con.execute(f"DELETE FROM {table} WHERE case_id IN {cases}", (HISTORY,))
    for table in ("coordination_participants", "coordination_triggers"):
        con.execute(f"DELETE FROM {table} WHERE case_id IN {cases}", (HISTORY,))
    con.execute(f"DELETE FROM coordination_messages WHERE thread_id IN {threads}", ("history-%",))
    con.execute("DELETE FROM coordination_cases WHERE merchant_id=?", (HISTORY,))
    con.execute("DELETE FROM coordination_threads WHERE recipient_reference LIKE ?", ("history-%",))


def load(service, now: datetime | None = None) -> int:
    """Replace the history with one whose plays end across the last four weeks of the service's
    clock (the simulator's, which the dashboards count by)."""
    now = now or service.clock()
    found = plays()
    step = SPAN / max(len(found), 1)
    with service.database.transaction(write=True) as con:
        _remove(con)
        for n, play in enumerate(found):
            opened, last = _span(play)
            end = now - SPAN + step * (n + 1) - timedelta(hours=1)
            by = end - last
            for table, rows in play["tables"].items():
                for row in rows:
                    if table == "coordination_deadlines" and row["state"] == "pending":
                        continue  # a recorded case never wakes the agent
                    if table == "coordination_reply_holds" and row["state"] == "pending":
                        continue
                    if table == "coordination_messages":
                        row = row | {"payload": _signed(row["payload"])}
                    values = {
                        k: _moved(v, by) if isinstance(v, str) else v
                        for k, v in row.items()
                        if k != "sequence"  # numbered again after the live rows
                    }
                    names = ",".join(values)
                    marks = ",".join("?" * len(values))
                    con.execute(
                        f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(values.values())
                    )
        con.execute(
            "INSERT INTO operations_actions (action_id, actor, action, target, result, detail, at) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(uuid4()), "playground", LOADED, HISTORY, "done", str(len(found)), now.isoformat()),
        )
    return len(found)


def refresh(service, now: datetime | None = None) -> bool:
    """Load the history when the pretend company is on and the last load is a day old."""
    from wasel_runtime import playground

    if playground.company_data(service) is None:
        return False
    now = now or service.clock()
    with service.database.transaction() as con:
        row = con.execute(
            "SELECT MAX(at) FROM operations_actions WHERE action=?", (LOADED,)
        ).fetchone()
    if row[0] and now - datetime.fromisoformat(row[0]) < EVERY:
        return False
    load(service, now)
    return True
