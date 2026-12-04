"""Which cases a signed-in viewer's pages show (owner, 2026-12-04).

On the hosted playground, staff see only real data: never a playground shop's cases or the
recorded history. A grader sees the recorded history (so the dashboards are not empty) and the
cases played in their own shop since their session was given it; when the session ends the shop
goes to someone else with a later start, so those cases drop out of view (they stay in the
database). Without the pretend company (a local run) every viewer sees everything.

The filter is applied below the pages: `wasel_core.memory.database.READ_VIEWS` makes every read
transaction of the request create temporary views named like the tables. A case is in view by
its merchant (and, for a grader's shop, its opening time); everything that belongs to a case
(messages, trace, reports, deadlines, ratings, staff actions on it) follows its case.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from wasel_core.memory.database import READ_VIEWS

HISTORY = "playground-history"  # the recorded test plays' shop (`history.py`)
HISTORY_VERSION = "Recorded test plays"  # how Outcomes names the history's agent version
_SCOPE: ContextVar["Scope | None"] = ContextVar("wasel_viewer_scope", default=None)

# Tables that hold a case id.
CASE_TABLES = (
    "coordination_participants",
    "coordination_message_cases",
    "coordination_claims",
    "coordination_deadlines",
    "coordination_proposals",
    "coordination_trace",
    "coordination_commitments",
    "coordination_evidence",
    "coordination_causes",
    "coordination_triggers",
)
# Tables that hold a merchant id (order intake, jobs, the company feed, change requests).
MERCHANT_TABLES = {
    "cases": "merchant_id",
    "conversations": "merchant_id",
    "messages": "merchant_id",
    "audit": "merchant_id",
    "journals": "merchant_id",
    "order_reviews": "merchant_id",
    "submission_executions": "merchant_id",
    "reconciliations": "merchant_id",
    "pickup_requests": "merchant_id",
    "order_history": "merchant_id",
    "change_requests": "merchant_id",
    "company_feed_positions": "merchant_id",
    "company_feed_events": "merchant_id",
    "company_feed_gaps": "merchant_id",
    "jobs": "merchant",
}


@dataclass(frozen=True)
class Scope:
    """`only`: the merchants in view, each with the earliest case opening time (or None).
    `hide`: merchants never in view. One of the two is used."""

    only: dict[str, str | None] | None = None
    hide: frozenset[str] = field(default_factory=frozenset)

    @property
    def grader(self) -> bool:
        return self.only is not None


def for_viewer(service, viewer) -> Scope | None:
    """None where everything is in view: a local run without the pretend company."""
    from wasel_runtime import playground

    data = playground.company_data(service)
    if data is None:
        return None
    if viewer.staff:
        shops = {item["id"] for item in data["shops"] if item["playground"]}
        return Scope(hide=frozenset(shops | {HISTORY}))
    only = {HISTORY: None}
    if viewer.shop:
        only[viewer.shop] = viewer.sim_since
    return Scope(only=only)


def statements(scope: Scope) -> tuple[tuple[str, tuple], ...]:
    """The temporary table and views that show only `scope` (see the module text)."""
    out = [
        (
            "CREATE TEMP TABLE viewer_scope (merchant_id TEXT PRIMARY KEY, since TEXT)",
            (),
        )
    ]
    rows = scope.only.items() if scope.grader else ((m, None) for m in sorted(scope.hide))
    for merchant, since in rows:
        out.append(("INSERT INTO temp.viewer_scope VALUES (?,?)", (merchant, since)))
    member = "EXISTS (SELECT 1 FROM temp.viewer_scope s WHERE s.merchant_id={col}{extra})"
    if scope.grader:
        since = (
            " AND (s.since IS NULL OR julianday(json_extract(c.payload,'$.opened_at'))"
            ">=julianday(s.since))"
        )
        case_rule = member.format(col="c.merchant_id", extra=since)
        merchant_rule = member.format(col="t.{col}", extra="")
    else:
        case_rule = "NOT " + member.format(col="c.merchant_id", extra="")
        merchant_rule = "NOT " + member.format(col="t.{col}", extra="")

    def view(table, where, alias="t"):
        # The row number stays readable: some queries keep insertion order with `rowid`.
        return (f"CREATE TEMP VIEW {table} AS SELECT {alias}.rowid AS rowid, {alias}.* "
                f"FROM main.{table} {alias} WHERE {where}", ())  # fmt: skip

    cases = "(SELECT case_id FROM temp.coordination_cases)"
    out.append(view("coordination_cases", case_rule, "c"))
    out += [view(table, f"t.case_id IN {cases}") for table in CASE_TABLES]
    messages = "(SELECT message_id FROM temp.coordination_message_cases)"
    if scope.grader:
        # A grader sees only messages of their cases (a driver's chat may carry other stories).
        out.append(view("coordination_messages", f"t.message_id IN {messages}"))
        out.append(
            view(
                "coordination_threads",
                "t.thread_id IN (SELECT thread_id FROM temp.coordination_participants)",
            )
        )
        out.append(
            view(
                "coordination_reply_holds",
                f"EXISTS (SELECT 1 FROM json_each(t.case_ids) j WHERE j.value IN {cases})",
            )
        )
        out.append(view("coordination_marked_sent", f"t.message_id IN {messages}"))
        out.append(view("operations_actions", f"t.target IN {cases}"))
        out.append(
            view(
                "ratings",
                f"(t.kind='case' AND t.subject IN {cases}) OR "
                f"(t.kind='message' AND t.subject IN {messages})",
            )
        )
        for table in ("insights_weekly", "staff_messages", "staff_inbound"):
            out.append(view(table, "0"))
    else:
        hidden = (
            "(SELECT mc.message_id FROM main.coordination_message_cases mc "
            "JOIN main.coordination_cases hc ON hc.case_id=mc.case_id "
            "WHERE hc.merchant_id IN (SELECT merchant_id FROM temp.viewer_scope))"
        )
        hidden_cases = (
            "(SELECT case_id FROM main.coordination_cases "
            "WHERE merchant_id IN (SELECT merchant_id FROM temp.viewer_scope))"
        )
        out.append(view("coordination_messages", f"t.message_id NOT IN {hidden}"))
        out.append(view("operations_actions", f"t.target NOT IN {hidden_cases}"))
        out.append(
            view(
                "ratings",
                f"NOT ((t.kind='case' AND t.subject IN {hidden_cases}) OR "
                f"(t.kind='message' AND t.subject IN {hidden}))",
            )
        )
    out += [view(table, merchant_rule.format(col=col)) for table, col in MERCHANT_TABLES.items()]
    return tuple(out)


@contextmanager
def viewing(scope: Scope | None):
    """Show only `scope` to the reads made inside (this request's pages)."""
    token = READ_VIEWS.set(statements(scope) if scope is not None else None)
    shown = _SCOPE.set(scope)
    try:
        yield
    finally:
        _SCOPE.reset(shown)
        READ_VIEWS.reset(token)


def current() -> Scope | None:
    """The scope of the request being answered, if any."""
    return _SCOPE.get()
