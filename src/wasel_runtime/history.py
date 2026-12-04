"""The hosted playground's recorded history (owner, 2026-12-04).

A grader's dashboards show the cases they play and this history, so Overview, Outcomes and
Quality are never empty. `history_plays.json.gz` holds 55 tuning stories played by the live case
agent on 2026-12-02 (invented people; generated in the workspace by
`experiments/playground-records/export_history.py`), under their own shop, `playground-history`,
which only graders see (`viewer_scope`).

Every hour the history is loaded again with its times moved, as a snapshot frozen at "now"
(owner, 2026-12-04): the finished plays end across the four weeks before the last half day, so
the dashboards' 7- and 30-day windows always hold them, and the plays that never finished are
still in progress, with their last step in the last hours and their recorded next check still
ahead (it stays ahead until the next load). Its case rows are replaced in one transaction. Held
replies are left out, and the agent never acts on the recorded shop (`controls.agent_allowed`),
so a recorded case never wakes and no model call is made. A grader's own cases add to it.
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
EVERY = timedelta(hours=1)
FINISHED_BY = timedelta(hours=12)  # the newest finished play ends this long before now
LATEST_OPEN = timedelta(hours=18)  # the oldest unfinished play's last step, at most
AHEAD = timedelta(minutes=10)  # an open case's next check stays this far past the next load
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


def _pending(play: dict) -> datetime | None:
    due = [
        _instant(ISO.match(row["due_at"]))
        for row in play["tables"]["coordination_deadlines"]
        if row["state"] == "pending"
    ]
    return min(due, default=None)


def _finished(play: dict) -> bool:
    (case,) = play["tables"]["coordination_cases"]
    return bool(json.loads(case["payload"]).get("closed_at"))


def shifts(found, now: datetime) -> list[timedelta]:
    """How far each play's times move. Finished plays end across the four weeks before
    `FINISHED_BY`, in the file's order; unfinished ones end in the last `LATEST_OPEN`, staggered,
    yet late enough that their next check is still ahead when the next load comes."""
    done = [n for n, play in enumerate(found) if _finished(play)]
    still = [n for n, play in enumerate(found) if not _finished(play)]
    by = [timedelta(0)] * len(found)
    step = (SPAN - FINISHED_BY) / max(len(done), 1)
    for k, n in enumerate(done):
        by[n] = now - SPAN + step * (k + 1) - _span(found[n])[1]
    for k, n in enumerate(still):
        _, last = _span(found[n])
        share = (k + 1) / len(still)  # staggered, so no two show the same time
        gap = LATEST_OPEN * share
        due = _pending(found[n])
        if due is not None:  # the check must still be ahead after the next load
            gap = min(gap, (due - last - EVERY - AHEAD) * share)
        by[n] = now - max(gap, timedelta(minutes=1)) - last
    return by


def load(service, now: datetime | None = None) -> int:
    """Replace the history with a snapshot frozen at the service's clock (the simulator's,
    which the dashboards count by)."""
    now = now or service.clock()
    found = plays()
    moves = shifts(found, now)
    with service.database.transaction(write=True) as con:
        _remove(con)
        for play, by in zip(found, moves, strict=True):
            for table, rows in play["tables"].items():
                for row in rows:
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
    """Load the history when the pretend company is on and the last load is an hour old."""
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
