"""Switches on the operations page (owner, 2026-11-22, release plan R2).

A switch turns something off or narrows who it serves, and applies at once; anything that changes
how the agent behaves is a new version and goes through the release gate instead. Each switch is
an operations action recorded with the name typed, the time and an optional reason; the latest
recorded one decides, like the geography switch (TM3).

- **Coordination agent** (`agent_off`/`agent_on`, target `all`): off, the agent takes no step and
  sends nothing. Company events are still read and cases still opened, so staff see them; their
  pending work waits and runs when the agent is switched on again.
- **Per merchant** (same actions, target a merchant): the same, for one merchant.
- **Alerts** (`alerts_on`/`alerts_off`): Grafana alerts fire only while on; before any switch, the
  setting `service.monitoring_alerts` decides.
- With `service.release_gate` on, a version with no release keeps the agent off (plan R4).
- The graders' recorded history (`history.py`) is frozen: the agent never acts on its shop.
"""

ALL = "all"
AGENT = ("agent_on", "agent_off")
ALERTS = ("alerts_on", "alerts_off")
ACTIONS = AGENT + ALERTS


def _latest(service, actions: tuple[str, ...], target: str | None = None):
    query = (
        "SELECT action, actor, detail, at FROM operations_actions "
        "WHERE result='done' AND action IN (" + ",".join("?" for _ in actions) + ")"
    )
    args: list = list(actions)
    if target is not None:
        query += " AND target=?"
        args.append(target)
    with service.database.transaction() as con:
        return con.execute(query + " ORDER BY sequence DESC LIMIT 1", args).fetchone()


def switched_on(service, target: str = ALL) -> bool:
    """The agent switch for everyone (`all`) or one merchant; on until switched off."""
    row = _latest(service, AGENT, target)
    return row is None or row["action"] == "agent_on"


def agent_allowed(service, merchant: str) -> bool:
    """May the coordination agent act on this merchant's cases now?"""
    from wasel_runtime.viewer_scope import HISTORY

    if merchant == HISTORY:
        return False  # recorded plays are shown as they were; nothing wakes them
    if not switched_on(service) or not switched_on(service, merchant):
        return False
    if service.settings.service.release_gate:
        from wasel_runtime import releases

        return releases.released(service)
    return True


def why_off(service, merchant: str) -> str | None:
    """Why the agent is not acting for this merchant, for the case list."""
    if not switched_on(service):
        return "Agent switched off"
    if not switched_on(service, merchant):
        return "Agent switched off for this merchant"
    if service.settings.service.release_gate:
        from wasel_runtime import releases

        if not releases.released(service):
            return "Agent off: this version is not released"
    return None


def alerts_on(service) -> bool:
    row = _latest(service, ALERTS)
    if row is None:
        return service.settings.service.monitoring_alerts
    return row["action"] == "alerts_on"


def check(service, action: str, target: str) -> None:
    """Refuse a switch that does not apply; raises ValueError with the reason."""
    if action in AGENT:
        if service.coordinator is None:
            raise ValueError("this service has no coordination agent")
        merchants = service.settings.service.coordination_merchants
        if target != ALL and target not in merchants:
            raise ValueError("unknown merchant (use 'all' or one of: " + ", ".join(merchants) + ")")
        if (action == "agent_on") == switched_on(service, target):
            who = "the agent" if target == ALL else f"the agent for {target}"
            raise ValueError(f"{who} is already {action.removeprefix('agent_')}")
    elif action in ALERTS:
        if (action == "alerts_on") == alerts_on(service):
            raise ValueError("alerts are already " + action.removeprefix("alerts_"))


def state(service) -> dict:
    merchants = service.settings.service.coordination_merchants
    with service.database.transaction() as con:
        history = [
            dict(row)
            for row in con.execute(
                "SELECT action, target, actor, detail, at FROM operations_actions "
                "WHERE result='done' AND action IN ("
                + ",".join("?" for _ in ACTIONS + ("geography_on", "geography_off"))
                + ") ORDER BY sequence DESC LIMIT 10",
                ACTIONS + ("geography_on", "geography_off"),
            )
        ]
        # One read for every switch: the hosted shop list is long, and a query per merchant
        # made the operations page miss the release load bar (2026-12-04).
        latest: dict[str, str] = {}
        for row in con.execute(
            "SELECT target, action FROM operations_actions WHERE result='done' AND action IN "
            "(?, ?) ORDER BY sequence DESC",
            AGENT,
        ):
            latest.setdefault(row["target"], row["action"])
    return {
        "coordination": service.coordinator is not None,
        "agent": latest.get(ALL, "agent_on") == "agent_on",
        "merchants": {m: latest.get(m, "agent_on") == "agent_on" for m in merchants},
        "alerts": alerts_on(service),
        "history": history,
    }
