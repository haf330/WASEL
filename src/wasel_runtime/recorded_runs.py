"""Recorded runs for the playground (Moustafa, 2026-12-03): two saved tuning plays of the case
agent, one passed and one failed, opened from the playground and read-only.

The records in `recorded_runs.json` come from the workspace's reviewed course-trace exports
(`final-state.json` only: messages, the case record and the company record). Opening one reads
that file: no model call, no live case, no database. Invented people and orders.
"""

import json
import re
from datetime import datetime
from functools import cache
from html import escape
from pathlib import Path

from wasel_runtime import case_pages

FILE = Path(__file__).with_name("recorded_runs.json")
ORDER = re.compile(r"SIM-[0-9a-f]+-(\d+)")

STYLE = """
.rr{max-width:880px}
.rr-tags{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 6px;font-size:13px;
color:var(--muted)}
.rr-tag{font-weight:800;color:var(--ink);background:var(--soft,#efe7da);border-radius:999px;
padding:3px 10px}
.rr-note{color:var(--muted)}
.rr-look{border:1px solid var(--line,#e3d8c6);border-radius:14px;padding:12px 16px;margin:14px 0}
.rr-look h2{margin:0 0 6px;font-size:16px}
.rr-look ol{margin:0;padding-left:20px}
.rr-look li{margin:4px 0}
.rr-msgs{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:8px}
.rr-msgs li{border:1px solid var(--line,#e3d8c6);border-radius:12px;padding:8px 12px;
scroll-margin-top:16px}
.rr-msgs li.out{background:var(--soft,#f6efe4)}
.rr-msgs li.key{border-color:var(--accent,#c4553f);box-shadow:0 0 0 2px var(--accent,#c4553f) inset}
.rr-msgs li:target,#handoff:target,#changes:target,#final:target{outline:3px solid
var(--accent,#c4553f);outline-offset:3px}
.rr-msgs time{display:block;font-size:12.5px;color:var(--muted)}
.rr-msgs p{margin:4px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}
.rr-key{font-size:12px;font-weight:800;color:var(--accent-ink,#9b3b28);margin-left:6px}
.rr-final dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;margin:0 0 12px}
.rr-final dt{font-weight:700}
.rr-final dd{margin:0}
.rr-final table{border-collapse:collapse;width:100%;font-size:14px}
.rr-final th,.rr-final td{text-align:left;padding:5px 8px;border-bottom:1px solid
var(--line,#e3d8c6)}
#handoff,#changes{scroll-margin-top:16px}
@media(max-width:600px){.rr-final dl{grid-template-columns:1fr}}
"""


@cache
def _records() -> dict[str, dict]:
    data = json.loads(FILE.read_text(encoding="utf-8"))
    return {case["key"]: case for case in data["cases"]}


def cases() -> list[tuple[str, str]]:
    """The recordings offered on the playground: (key, title)."""
    return [(key, case["title"]) for key, case in _records().items()]


def find(key: str) -> dict | None:
    return _records().get(key)


def href(key: str) -> str:
    return f"/operations/playground/recorded/{key}"


def _t(value) -> str:
    return escape(ORDER.sub(r"#\1", str(value)))


def _when(value: str) -> str:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%d %b %H:%M UTC")


def _ended(case: dict) -> str:
    if case["closed_at"]:
        return f"Closed: {_t(case['closure_reason'])} ({_when(case['closed_at'])})"
    if case["handed_to_staff"]:
        return f"Open, handed to staff ({_when(case['handoff_at'])})"
    return "Open"


def page(case: dict, base_style: str) -> str:
    """One recorded run, read-only: where to look, every message, and the final records."""
    start = datetime.fromisoformat(case["messages"][0]["at"].replace("Z", "+00:00"))
    items = []
    for m in case["messages"]:
        at = datetime.fromisoformat(m["at"].replace("Z", "+00:00"))
        hours = (at - start).total_seconds() / 3600
        key = m["n"] in case["decisive"]
        items.append(
            f"<li id='m{m['n']}' class='{'out' if m['from'] == 'WASEL' else 'in'}"
            f"{' key' if key else ''}'><time>Message {m['n']} · +{hours:.1f} h · "
            f"{_t(m['from'])} → {_t(m['to'])}"
            + ("<span class='rr-key'>Decisive</span>" if key else "")
            + f"</time><p>{_t(m['text'])}</p></li>"
        )
    others = "".join(
        f" <a href='{href(key)}'>{_t(title)}</a>" for key, title in cases() if key != case["key"]
    )
    look = "".join(
        f"<li><a href='#{anchor}'>{_t(text)}</a></li>" for anchor, text in case["look_for"]
    )
    steps = "".join(
        f"<tr><td>{s['sequence']}</td><td>{_t(s['status'])}</td><td>{_t(s['reason'] or '')}</td>"
        f"<td>{_when(s['at'])}</td></tr>"
        for s in case["steps"]
    )
    changes = (
        "<ul>"
        + "".join(f"<li>{_t(json.dumps(c, ensure_ascii=False))}</li>" for c in case["changes"])
        + "</ul>"
        if case["changes"]
        else "<p><strong>None.</strong> No change (cancel, refund, address or anything else) was "
        "entered on the company record.</p>"
    )
    handoff = ""
    if case["handed_to_staff"]:
        reason = case["handoff_reason"] or ""
        cut = reason and not reason.rstrip().endswith((".", "!", "?"))
        handoff = (
            "<div id='handoff'><h3>Handed to staff</h3><p>The reason WASEL gave, as saved"
            + (" (the record keeps only its start)" if cut else "")
            + f": “{_t(reason)}{'…' if cut else ''}”</p></div>"
        )
    decision = "Recorded" if case["decided"] else "None: the plan was never decided"
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>Recorded run: {_t(case['title'])} · WASEL</title><style>{base_style}{STYLE}"
        f"</style></head><body>{case_pages.nav('playground')}<main class='rr'>"
        "<p><a href='/operations/playground'>← Back to the playground</a></p>"
        "<p class='rr-tags'><span class='rr-tag'>Recorded tuning case</span>"
        f"<span>Recorded agent: the case agent at app <code>{_t(case['app'])}</code>, tuning run "
        f"<code>{_t(case['run'])}</code> ({_t(case['on'])})</span></p>"
        f"<h1>{_t(case['title'])}</h1>"
        f"<p>{_t(case['summary'])}</p>"
        f"<p class='rr-note'>A saved play of the tuning story <code>{_t(case['story'])}</code> "
        "with simulated people and an invented company. Scorecard result: "
        f"<strong>{_t(case['result'])}</strong>. Opening it makes no model call and starts no "
        f"case. The live playground runs a later version of the case agent, so it may "
        "act differently.</p>"
        f"<p>Other recording:{others}</p>"
        "<section class='rr-look' aria-labelledby='rr-look'><h2 id='rr-look'>Where to look</h2>"
        f"<ol>{look}</ol></section>"
        f"<section aria-labelledby='rr-msgs'><h2 id='rr-msgs'>Messages ({len(case['messages'])})"
        f"</h2><ol class='rr-msgs'>{''.join(items)}</ol></section>"
        "<section class='rr-final' id='final' aria-labelledby='rr-final'>"
        "<h2 id='rr-final'>Final state</h2><dl>"
        f"<dt>Case</dt><dd>{_ended(case)}</dd>"
        f"<dt>Reports to the manager</dt><dd>{case['reports']}</dd>"
        f"<dt>Manager decision</dt><dd>{decision}</dd>"
        f"<dt>Story clock</dt><dd>{case['hours']} h</dd>"
        f"<dt>WASEL model cost</dt><dd>USD {float(case['agent_usd']):.4f}</dd></dl>"
        f"{handoff}<h3>Company record</h3><table><thead><tr><th>Step</th><th>Status</th>"
        f"<th>Reason</th><th>When</th></tr></thead><tbody>{steps}</tbody></table>"
        f"<h3 id='changes'>Company changes</h3>{changes}</section></main></body></html>"
    )
