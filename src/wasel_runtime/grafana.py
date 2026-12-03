"""Loading WASEL's Grafana dashboard and alert rules from `deploy/grafana/monitoring.toml`
(owner, 2026-11-22, monitoring plan M6), so they can be rebuilt and reviewed like code.

    python -m wasel_runtime.monitoring grafana-load [--file deploy/grafana/monitoring.toml]
        [--credentials .env] [--dry-run]

Needs `GRAFANA_URL` (the stack, e.g. https://example.grafana.net), `GRAFANA_SERVICE_TOKEN` (a
service account token with editor rights) and `GRAFANA_ALERT_EMAIL` (where alerts go; kept out of
the repository). `--dry-run` prints what would be sent and calls nothing.

Loading replaces the stack's notification policy tree with WASEL's (a stack used only by WASEL).
"""

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

import httpx

from wasel_runtime import metrics

DEFAULT_FILE = Path(__file__).resolve().parents[2] / "deploy" / "grafana" / "monitoring.toml"
NAMES = ("GRAFANA_URL", "GRAFANA_SERVICE_TOKEN", "GRAFANA_ALERT_EMAIL")
# The latest switch value sent in the last day: off stops alerts at the next send (a minute), and
# a service that stopped sending keeps its last value, so "service stopped" can still fire.
GATE = "last_over_time(wasel_alerts_on[1d]) == 1"
CONTACT = "wasel-email"
MORNING = "wasel-morning"  # the daily summary is sent only in this window
RULE_GROUP = "wasel"
FOLDER_UID = "wasel"


def load(path: Path = DEFAULT_FILE) -> dict:
    with open(path, "rb") as handle:
        found = tomllib.load(handle)
    keys = [alert["key"] for alert in found.get("alert", [])]
    if len(keys) != len(set(keys)):
        raise ValueError("Each alert needs its own key.")
    for alert in found.get("alert", []):
        if alert["when"] not in ("now", "daily"):
            raise ValueError(f"Alert {alert['key']}: when must be 'now' or 'daily'.")
    return found


def gated(expr: str) -> str:
    """Every alert waits until the service says it is really hosted (plan M4)."""
    return f"({expr}) and on() ({GATE})"


def dashboard(spec: dict, datasource: str) -> dict:
    panels = []
    for number, panel in enumerate(spec.get("panel", [])):
        panels.append(
            {
                "id": number + 1,
                "type": "stat" if panel.get("kind") == "stat" else "timeseries",
                "title": panel["title"],
                "datasource": {"type": "prometheus", "uid": datasource},
                "gridPos": {"x": 12 * (number % 2), "y": 8 * (number // 2), "w": 12, "h": 8},
                "fieldConfig": {"defaults": {"unit": panel.get("unit", "short")}, "overrides": []},
                "targets": [
                    {
                        "refId": chr(ord("A") + index),
                        "datasource": {"type": "prometheus", "uid": datasource},
                        "expr": query["expr"],
                        "legendFormat": query.get("legend", ""),
                    }
                    for index, query in enumerate(panel["queries"])
                ],
            }
        )
    board = spec["dashboard"]
    return {
        "uid": board["uid"],
        "title": board["title"],
        "tags": ["wasel"],
        "timezone": "Asia/Beirut",
        "time": {"from": "now-24h", "to": "now"},
        "refresh": "1m",
        "schemaVersion": 39,
        "panels": panels,
    }


def rule(alert: dict, datasource: str) -> dict:
    return {
        "uid": f"wasel-{alert['key']}",
        "title": alert["summary"],
        "folderUID": FOLDER_UID,
        "ruleGroup": RULE_GROUP,
        "condition": "B",
        "for": alert.get("for", "0m"),
        "noDataState": "OK",
        "execErrState": "Error",
        "labels": {"service": "wasel", "when": alert["when"]},
        # The metric registry's words for what the alert means and what to do first.
        "annotations": {"summary": alert["summary"]}
        | ({"description": words} if (words := metrics.alert_description(alert["key"])) else {}),
        "data": [
            {
                "refId": "A",
                "datasourceUid": datasource,
                "relativeTimeRange": {"from": 600, "to": 0},
                "model": {"refId": "A", "expr": gated(alert["expr"]), "instant": True},
            },
            {
                "refId": "B",
                "datasourceUid": "__expr__",
                "relativeTimeRange": {"from": 0, "to": 0},
                "model": {
                    "refId": "B",
                    "type": "threshold",
                    "expression": "A",
                    "conditions": [{"evaluator": {"type": "gt", "params": [alert["above"]]}}],
                },
            },
        ],
    }


def contact_point(email: str) -> dict:
    return {
        "uid": CONTACT,
        "name": CONTACT,
        "type": "email",
        "settings": {"addresses": email, "singleEmail": True},
    }


def morning() -> dict:
    return {
        "name": MORNING,
        "time_intervals": [
            {"times": [{"start_time": "08:00", "end_time": "08:30"}], "location": "Asia/Beirut"}
        ],
    }


def policies() -> dict:
    return {
        "receiver": CONTACT,
        "group_by": ["alertname"],
        "routes": [
            {
                "receiver": CONTACT,
                "object_matchers": [["when", "=", "now"]],
                "group_wait": "30s",
                "group_interval": "5m",
                "repeat_interval": "4h",
            },
            {
                "receiver": CONTACT,
                "object_matchers": [["when", "=", "daily"]],
                "active_time_intervals": [MORNING],
                "group_by": ["service"],
                "group_wait": "1m",
                "group_interval": "5m",
                "repeat_interval": "24h",
            },
        ],
    }


def requests(spec: dict, datasource: str, email: str) -> list[tuple[str, str, dict]]:
    """Everything sent to Grafana, in order: (method, path, body)."""
    return [
        ("POST", "/api/folders", {"uid": FOLDER_UID, "title": spec["dashboard"]["folder"]}),
        (
            "POST",
            "/api/dashboards/db",
            {"dashboard": dashboard(spec, datasource), "folderUid": FOLDER_UID, "overwrite": True},
        ),
        ("PUT", f"/api/v1/provisioning/contact-points/{CONTACT}", contact_point(email)),
        ("PUT", f"/api/v1/provisioning/mute-timings/{MORNING}", morning()),
        ("PUT", "/api/v1/provisioning/policies", policies()),
        (
            "PUT",
            f"/api/v1/provisioning/folder/{FOLDER_UID}/rule-groups/{RULE_GROUP}",
            {
                "title": RULE_GROUP,
                "interval": 60,
                "rules": [rule(alert, datasource) for alert in spec.get("alert", [])],
            },
        ),
    ]


def prometheus_uid(client: httpx.Client) -> str:
    """The stack's own Prometheus data source (Grafana Cloud names it `grafanacloud-…-prom`)."""
    found = client.get("/api/datasources")
    found.raise_for_status()
    sources = [s for s in found.json() if s.get("type") == "prometheus"]
    cloud = [s for s in sources if str(s.get("name", "")).endswith("-prom")]
    chosen = (cloud or sources)[:1]
    if not chosen:
        raise RuntimeError("No Prometheus data source in this Grafana stack.")
    return chosen[0]["uid"]


def send(client: httpx.Client, spec: dict, email: str) -> list[str]:
    datasource = prometheus_uid(client)
    done = []
    for method, path, body in requests(spec, datasource, email):
        answer = client.request(method, path, json=body)
        if method == "POST" and path == "/api/folders" and answer.status_code in (409, 412):
            done.append(f"{path}: already there")
            continue
        if path.startswith("/api/v1/provisioning/") and answer.status_code == 404:
            # PUT updates only; the first load creates the contact point and the time window.
            collection = path.rsplit("/", 1)[0]
            answer = client.post(collection, json=body)
        answer.raise_for_status()
        done.append(f"{path}: {answer.status_code}")
    return done


def _credentials(path: Path | None) -> None:
    if path is None or not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and name.strip() in NAMES and value.strip():
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m wasel_runtime.monitoring")
    commands = parser.add_subparsers(dest="command", required=True)
    loading = commands.add_parser("grafana-load", help="Load the dashboard and alert rules.")
    loading.add_argument("--file", type=Path, default=DEFAULT_FILE)
    loading.add_argument("--credentials", type=Path, default=Path(".env"))
    loading.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    spec = load(args.file)
    if args.dry_run:
        for method, path, body in requests(spec, "PROMETHEUS_UID", "ALERT_EMAIL"):
            print(method, path)
            print(json.dumps(body, indent=2))
        return 0
    _credentials(args.credentials)
    missing = [name for name in NAMES if not os.environ.get(name)]
    if missing:
        print(f"Missing: {', '.join(missing)}", file=sys.stderr)
        return 2
    with httpx.Client(
        base_url=os.environ["GRAFANA_URL"].rstrip("/"),
        headers={
            "Authorization": f"Bearer {os.environ['GRAFANA_SERVICE_TOKEN']}",
            "X-Disable-Provenance": "true",  # stays editable in Grafana's screens
        },
        timeout=20,
    ) as client:
        for line in send(client, spec, os.environ["GRAFANA_ALERT_EMAIL"]):
            print(line)
    return 0
