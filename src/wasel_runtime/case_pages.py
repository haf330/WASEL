"""Server-rendered coordination views. The case list and timeline are read-only; the case page
has the staff actions (staff actions plan step 1, owner, 2026-11-22) and ends with the rating
forms (rating plan T1–T2, owner, 2026-11-22)."""

import re
from datetime import date, timedelta
from decimal import Decimal
from html import escape
from uuid import uuid4
from zoneinfo import ZoneInfo

from wasel_runtime import charts, metrics, tours
from wasel_runtime.case_views import event_anchors
from wasel_runtime.icons import icon
from wasel_runtime.ratings import MARK_READS, MARKS, PROBLEMS

BEIRUT = ZoneInfo("Asia/Beirut")
STYLE = """
.case-section,.case-detail{overflow-wrap:anywhere}
.case-filters{display:flex;gap:.5rem;margin:.8rem 0}
.case-filters a{padding:.35rem .75rem;border:1px solid var(--line);border-radius:4px;
color:var(--primary);text-decoration:none}
.case-filters a[aria-current]{background:var(--primary);color:white}
.case-list{table-layout:fixed}.case-list th:first-child{width:18%}
.case-list th:nth-child(2){width:5.5rem}
.checks ol{list-style:none;padding:0;border-top:1px solid var(--line)}
.checks li{display:grid;grid-template-columns:10rem 1fr;gap:.3rem 1rem;
padding:.7rem 0;border-bottom:1px solid var(--line)}
.checks li p{grid-column:2;margin:0;white-space:pre-wrap}
.case-section small,.case-detail time{color:var(--muted)}
.case-list a,.case-detail a{color:var(--link)}
.rate{border-top:1px solid var(--line);padding:.6rem 0}.rate p{white-space:pre-wrap;margin:.3rem 0}
.rate details{margin:.3rem 0}
.rate fieldset{border:1px solid var(--line);margin:.3rem 0;padding:.3rem .6rem;min-width:0}
.rate legend{font-weight:600;font-size:.9rem}.rate select{max-width:100%}
.rate label{margin-right:.8rem}
/* A pass has no fault: the list shows only once "fail" is picked (2026-12-04). */
.rate fieldset:not(:has(input[value='fail']:checked)) .fault{display:none}
.rate .given{font-size:.88rem;color:var(--muted)}.rate .fail{color:var(--red);font-weight:600}
.problems label{display:block;margin:.15rem 0}
.phone-only{display:none}
.handover{background:var(--primary-soft);border:0;border-radius:14px;box-shadow:var(--raised-sm);
padding:.5rem .9rem;margin:.6rem 0}.handover h2{font-size:1.05rem;margin:.3rem 0}
.handover p,.handover li{margin:.2rem 0;white-space:pre-wrap}
.staff-actions form{border-top:1px solid var(--line);padding:.5rem 0;margin:0}
.staff-actions label{display:inline-block;margin:.15rem .8rem .15rem 0}
.staff-actions input[type=text],.staff-actions textarea,.staff-actions select{max-width:100%}
.staff-actions textarea{width:100%;box-sizing:border-box}
.staff-actions .why{color:var(--muted);font-size:.88rem;margin:.1rem 0}
.count .icon{float:right;color:var(--label);opacity:.8}
.count.alert .icon{color:var(--red)}
.case-card dt .icon{margin-right:.3rem}
.topbar .brand{display:inline-flex;align-items:center;gap:.4rem}
.topbar .brand .icon{color:var(--accent)}
.case-tools{display:flex;flex-wrap:wrap;justify-content:space-between;gap:0 1rem}
.track{display:inline-flex;gap:3px;vertical-align:middle;margin-right:.3rem}
.track i{width:9px;height:9px;border-radius:50%;border:1.5px solid #92a590;background:var(--card)}
.track i.done{background:#92a590}
.track i.now{background:var(--accent);border-color:var(--accent);
box-shadow:0 0 0 2px var(--accent-soft)}
.needs-you .track i.now{background:var(--red);border-color:var(--red);
box-shadow:0 0 0 2px var(--red-soft)}
tr.needs-you td:first-child{box-shadow:inset 4px 0 0 var(--red)}
.case-cards{list-style:none;padding:0;margin:.6rem 0;display:grid;
grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.case-card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:.7rem .9rem;box-shadow:0 1px 2px rgba(20,40,50,.06)}
.case-card.needs-you{border-color:var(--red-soft);box-shadow:inset 5px 0 0 var(--red)}
.case-card h3{font-size:1rem;margin:0;overflow-wrap:anywhere}
.case-card p{margin:.2rem 0}.case-card .kind{color:var(--muted);font-size:.9rem}
.case-card .needs-label{display:inline-block;color:#fff;background:var(--red);border-radius:4px;
padding:0 .45rem;font-size:.8rem;font-weight:700}
.case-card dl{display:grid;grid-template-columns:auto 1fr;gap:.1rem .7rem;margin:.4rem 0;
font-size:.88rem}
.case-card dt{color:var(--muted)}.case-card dd{margin:0}
.view-auto .case-cards{display:none}
.case-card .latest{font-size:.82rem;color:var(--muted);border-top:1px dashed var(--line);
padding-top:.3rem;margin-top:.4rem}
.board{display:grid;grid-template-columns:minmax(0,1fr) 270px;gap:16px;align-items:start}
.feed{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:.1rem .8rem .5rem;margin-top:28px;position:sticky;top:12px}
.feed h2{margin:.6rem 0 .4rem;font-size:15px}
.feed ol{list-style:none;padding:0;margin:0}
.feed li{padding:.35rem 0 .35rem .55rem;border-top:1px solid var(--line);font-size:.86rem;
overflow-wrap:anywhere;box-shadow:inset 3px 0 0 #92a590}
.feed li:first-child{border-top:0}.feed li a{font-weight:600}
.feed .kind-closed{box-shadow:inset 3px 0 0 var(--green)}
.feed .kind-stage,.feed .kind-report,.feed .kind-decision{box-shadow:inset 3px 0 0 var(--accent)}
.feed .kind-release,.feed .kind-run{box-shadow:inset 3px 0 0 var(--accent)}
.feed small{color:var(--muted)}
.counts{list-style:none;padding:0;margin:.4rem 0 .8rem;display:flex;flex-wrap:wrap;gap:8px}
.count{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:.35rem .8rem;min-width:7rem}
.count .n{display:block;font-size:1.35rem;font-weight:700;font-variant-numeric:tabular-nums}
.count .what{font-size:.8rem;color:var(--muted)}
.count.alert{border-color:var(--red-soft);background:var(--red-soft)}
.count.alert .n{color:var(--red)}
.count.good .n{color:var(--green)}
@media(max-width:700px){
.view-auto .case-list{display:none}.view-auto .case-cards{display:grid}
.case-cards{grid-template-columns:1fr}
.board{grid-template-columns:1fr}.feed{position:static;margin-top:8px}
.count{min-width:0;flex:1 1 28%;padding:.3rem .6rem}.count .n{font-size:1.15rem}
.case-list tr.needs-you{box-shadow:inset 4px 0 0 var(--red);padding-left:.8rem}
.case-list tr.needs-you td:first-child{box-shadow:none}
.case-list,.case-list tbody,.case-list tr,.case-list td{display:block}
.case-list caption{display:block;text-align:left;width:auto}
.case-list thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.case-list tr{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:.25rem .8rem;
padding:.65rem .3rem;border-bottom:1px solid var(--line)}
.case-list td{border:0;padding:0;font-size:.88rem}
.case-list td::before{content:attr(data-label) ' ';color:var(--muted)}
.case-list td{display:none}
.case-list td:first-child,.case-list td:nth-child(4),.case-list td:nth-child(6){display:block}
.case-list td:first-child{grid-row:1;grid-column:1;font-weight:600}
.case-list td:nth-child(4){grid-column:1/-1;grid-row:2}
.case-list td:nth-child(4)::before{content:'Waiting on '}
.case-list td:nth-child(6){grid-column:2;grid-row:1;max-width:10rem}
.case-list td:first-child::before,.case-list td:nth-child(6)::before{content:''}
.case-list .desktop-only{display:none}.case-list .phone-only{display:inline}
.checks li{display:block}.checks li time{display:block}.checks li p{margin-top:.2rem}
}
/* Case page (owner, 2026-12-02): header, stage bar, a "Now" side card and a day-grouped
   timeline; every rule is under main.case-detail so the shared sidebar keeps its colours. */
.case-detail .hint{color:var(--muted);font-size:.84rem;margin:.2rem 0 0}
.case-back{display:inline-flex;align-items:center;gap:.35rem;margin:0 0 1rem;
padding:.3rem .9rem;border-radius:999px;box-shadow:var(--raised-sm);font-size:.9rem;
font-weight:650;text-decoration:none}
.case-back:hover{box-shadow:var(--raised)}
.case-head{display:flex;flex-wrap:wrap;align-items:flex-start;justify-content:space-between;
gap:.6rem 1.2rem}
.case-head .kind{margin:0;font-size:12px;font-weight:800;letter-spacing:.09em;
text-transform:uppercase;color:var(--label)}
.case-head h1{font-size:2.1rem;line-height:1.15;margin:.15rem 0 0;letter-spacing:-.01em;
font-variant-numeric:tabular-nums}
.case-head .order-number{margin:.2rem 0 0;color:var(--muted);font-size:.82rem}
.state{display:inline-flex;align-items:center;gap:.45rem;padding:.35rem .95rem;
border-radius:999px;font-weight:750;font-size:.92rem;background:var(--paper);
box-shadow:var(--raised-sm);color:var(--primary);white-space:nowrap}
.state.needs{background:var(--red-soft);color:#812e23;box-shadow:inset 0 0 0 2px var(--red)}
.state.closed{background:var(--green-soft);color:var(--green);box-shadow:none}
.state.held{background:#f1e4cf;color:#644023;box-shadow:none}
.stages{list-style:none;margin:1.3rem 0 1.4rem;padding:0;display:grid;
grid-template-columns:repeat(5,minmax(0,1fr))}
.stages li{position:relative;display:flex;flex-direction:column;align-items:center;gap:.4rem;
text-align:center;font-size:.8rem;font-weight:650;color:var(--muted)}
.stages li::before{content:"";position:absolute;top:14px;left:-50%;right:50%;height:3px;
background:#d4dacc}
.stages li:first-child::before{display:none}
.stages .dot{position:relative;z-index:1;width:30px;height:30px;border-radius:50%;display:grid;
place-items:center;background:var(--paper);box-shadow:var(--inset);font-size:.8rem;
font-weight:800}
.stages li.done::before,.stages li.now::before{background:#92a590}
.stages li.done .dot{background:#92a590;color:#fff;box-shadow:none}
.stages li.now{color:var(--ink);font-weight:800}
.stages li.now .dot{background:var(--accent);color:var(--ink);
box-shadow:0 0 0 5px var(--accent-soft)}
.needs-you .stages li.now .dot{background:var(--red);color:#fff;
box-shadow:0 0 0 5px var(--red-soft)}
.callout{display:flex;gap:.75rem;align-items:flex-start;margin:0 0 1.2rem;padding:.85rem 1.1rem;
border-radius:var(--radius);background:var(--red-soft);color:#812e23;
box-shadow:inset 4px 0 0 var(--red)}
.callout .icon{margin-top:.25rem}
.callout p{margin:0;white-space:pre-wrap}.callout strong{display:block;margin-bottom:.15rem}
.case-layout{display:grid;grid-template-columns:minmax(0,1fr) 290px;gap:22px;align-items:start}
.case-main{grid-column:1;grid-row:1;min-width:0;display:grid;gap:20px}
.case-side{grid-column:2;grid-row:1;display:grid;gap:18px;position:sticky;top:16px}
.case-detail .card{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:.95rem 1.15rem;min-width:0}
.case-detail .card h2{margin:0 0 .65rem}
.case-detail .card h3{font-size:11.5px;text-transform:uppercase;letter-spacing:.08em;
color:var(--label);margin:.9rem 0 .4rem}
.case-detail .handover{background:var(--primary-soft)}
.facts{display:grid;grid-template-columns:auto minmax(0,1fr);gap:.5rem .9rem;margin:0;
font-size:.92rem}
.facts dt{color:var(--label);font-size:11px;font-weight:800;letter-spacing:.07em;
text-transform:uppercase;padding-top:.22rem}
.facts dd{margin:0;font-weight:650;display:flex;flex-direction:column;gap:.15rem}
.facts dd small{font-weight:500;color:var(--muted)}
.facts dd .chip{align-self:flex-start;margin:0;font-weight:600}
.traces{display:flex;flex-wrap:wrap;gap:6px}
.traces a,.traces span{padding:.1rem .6rem;border-radius:999px;box-shadow:var(--raised-sm);
font:12.5px/1.6 ui-monospace,monospace;text-decoration:none}
.checks .ok{display:flex;gap:.5rem;align-items:center;margin:0;color:var(--green);
font-weight:650}
.acts{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-start;margin:.2rem 0 .4rem}
.act>summary{list-style:none;cursor:pointer;display:inline-flex;align-items:center;min-height:38px;
padding:0 16px;border-radius:999px;border:1px solid var(--edge);background:var(--paper);
color:var(--primary);font-weight:700;font-size:.9rem;box-shadow:var(--raised-sm)}
.act>summary::-webkit-details-marker{display:none}
.act>summary:focus-visible{outline:2px solid var(--accent-ink);outline-offset:2px}
.act[open]{flex-basis:100%;order:1}
.act[open]>summary{box-shadow:var(--inset);color:var(--accent-ink)}
.case-detail .staff-actions .act form{display:flex;flex-direction:column;gap:.45rem;
align-items:stretch;border:0;margin:.6rem 0 0;padding:.75rem .85rem;border-radius:14px;
box-shadow:var(--inset)}
.case-detail .staff-actions form .why{margin:0;color:var(--muted);font-size:.85rem}
.case-detail .staff-actions form button{align-self:flex-start}
.case-detail .staff-actions form br{display:none}
.case-detail .staff-actions>.why,.case-detail .staff-actions>.hint{margin:.3rem 0 0}
.behind{margin-top:.7rem;border-top:1px solid var(--line);padding-top:.55rem;font-size:.85rem}
.behind>summary{cursor:pointer;color:var(--muted)}
.behind .facts{margin-top:.5rem}
.ratings .fold>summary{cursor:pointer;list-style:none;display:flex;flex-wrap:wrap;
align-items:baseline;gap:.2rem .8rem}
.ratings .fold>summary::-webkit-details-marker{display:none}
.ratings .fold>summary h2{margin:0}
.ratings .fold>summary::after{content:"Open";margin-left:auto;color:var(--primary);
font-weight:700;font-size:.85rem}
.ratings .fold[open]>summary::after{content:"Close"}
.timeline .more{margin:.3rem 0 0}
.timeline .more>summary{list-style:none;cursor:pointer}
.timeline .more>summary::-webkit-details-marker{display:none}
.timeline .more .short{display:block;margin:0}
.timeline .more .clip{display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;
overflow:hidden}
.timeline .more .show{display:inline-block;margin:.3rem 0 0;color:var(--primary);
font-weight:700;font-size:.85rem}
.timeline .more[open] .short{display:none}
.timeline .more[open] .show{font-size:0}
.timeline .more[open] .show::after{content:"Show less";font-size:.85rem}
.tl-tools{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;
gap:.5rem 1rem}
.tl-tools h2{margin:0}
.tl-filter{display:inline-flex;flex-wrap:wrap;gap:4px;padding:4px;border-radius:18px;
box-shadow:var(--inset)}
.tl-filter[hidden]{display:none}
.tl-filter button{border:0;box-shadow:none;min-height:30px;padding:2px 12px;font-size:.82rem;
background:transparent;color:var(--ink)}
.tl-filter button:hover{box-shadow:none;transform:none;color:var(--primary)}
.tl-filter button[aria-pressed='true']{background:var(--paper);color:var(--primary);
box-shadow:var(--raised-sm);transform:none}
ol.timeline{list-style:none;margin:.5rem 0 0;padding:0}
ol.timeline ol{list-style:none;margin:0;padding:0}
.timeline .day h3{position:sticky;top:0;z-index:1;margin:.9rem 0 .25rem;padding:.3rem 0 .3rem 42px;
background:var(--paper)}
.timeline .ev{position:relative;display:grid;grid-template-columns:30px minmax(0,1fr);gap:12px;
padding:.4rem 0}
.timeline .ev::before{content:"";position:absolute;left:14px;top:0;bottom:0;width:2px;
background:var(--line)}
.timeline .day:first-child .ev:first-child::before{top:50%}
.timeline .day:last-child .ev:last-child::before{bottom:50%}
.timeline .mark{position:relative;width:30px;height:30px;border-radius:50%;display:grid;
place-items:center;background:var(--paper);box-shadow:var(--raised-sm);color:var(--label)}
.timeline .mark .icon{width:15px;height:15px}
.timeline .head{display:flex;flex-wrap:wrap;gap:.15rem .6rem;align-items:baseline;margin:.3rem 0 0;
font-size:.86rem}
.timeline .head strong{font-weight:750}
.timeline time{color:var(--muted);font-variant-numeric:tabular-nums;font-size:.8rem}
.timeline .body{margin:.3rem 0 0;white-space:pre-wrap;font-size:.93rem;max-width:44rem;
unicode-bidi:plaintext}
.timeline .msg .body{width:fit-content;padding:.55rem .85rem;border-radius:14px;
border-top-left-radius:4px}
.timeline .in .body{background:#e3ebe3}
.timeline .out .body{background:var(--paper);box-shadow:var(--raised-sm)}
.timeline .out .mark{color:var(--accent-ink)}
.timeline .in .mark{color:var(--green)}
.timeline .company .mark{color:var(--primary)}
.timeline .company .body,.timeline .agent .body,.timeline .note .body{color:var(--muted)}
.timeline .alert .mark{background:var(--red-soft);color:var(--red);box-shadow:none}
.timeline .alert .body{color:#812e23}
.timeline .decision .mark{background:var(--accent-soft);color:var(--accent-ink);box-shadow:none}
.timeline .staff .mark{background:#f1e4cf;color:#644023;box-shadow:none}
.timeline .milestone .mark{background:var(--primary);color:var(--paper);box-shadow:none}
.timeline .closed .mark{background:var(--green)}
.timeline .ev{scroll-margin-top:3rem}
.timeline .ev:target{display:grid!important;background:var(--accent-soft);border-radius:12px}
.checks{scroll-margin-top:1rem}.checks:target{box-shadow:0 0 0 3px var(--accent-soft)}
.tl[data-show='messages'] .ev:not([data-group='messages'],[data-group='milestone']),
.tl[data-show='company'] .ev:not([data-group='company'],[data-group='milestone']),
.tl[data-show='agent'] .ev:not([data-group='agent'],[data-group='milestone']){display:none}
.tl[data-show='messages'] .day:not(:has([data-group='messages'],[data-group='milestone'])),
.tl[data-show='company'] .day:not(:has([data-group='company'],[data-group='milestone'])),
.tl[data-show='agent'] .day:not(:has([data-group='agent'],[data-group='milestone'])){display:none}
.ratings .rate{border-top:1px solid var(--line)}
@media(max-width:1100px){
.case-layout{grid-template-columns:minmax(0,1fr)}
.case-main,.case-side{grid-column:1;grid-row:auto}
.case-side{position:static;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
}
@media(max-width:600px){
.case-head h1{font-size:1.6rem}
.stages li:not(.now) .name{position:absolute;width:1px;height:1px;overflow:hidden;
clip-path:inset(50%)}
.stages li.now .name{white-space:nowrap}
.timeline .day h3{padding-left:0}
.timeline .ev{grid-template-columns:24px minmax(0,1fr);gap:9px}
.timeline .mark{width:24px;height:24px}.timeline .ev::before{left:11px}
}
"""


# Design refresh D3 (owner, 2026-11-22): short times, the full time on hover; empty values
# stay blank instead of "—".
def _time(value):
    return value.astimezone(BEIRUT).strftime("%d %b %H:%M") if value else ""


def _full(value):
    return value.astimezone(BEIRUT).strftime("%A %d %B %Y, %H:%M:%S Beirut")


def _cost(row):
    if row["cost_usd"] is None:
        return ""
    return "USD " + row["cost_usd"] + (" (partial)" if row["partial_cost"] else "")


# Lively plan step A (owner, 2026-11-22): the stage track. Each saved stage label sits on one
# of five steps; an unknown label stays on the first step and is still shown in words.
TRACK = ("Investigating", "Report", "Agreed step", "Following up", "Closed")
_ON_TRACK = {
    "Investigating": 0,
    "Report prepared": 1,
    "Report with manager": 1,
    "Decided": 2,
    "Watching agreed step": 2,
    "Following up": 3,
    "Closed": 4,
}
VIEWS = ("rows", "cards")


def stage_step(stage: str) -> int:
    return _ON_TRACK.get(stage, 0)


def stage_track(stage: str) -> str:
    at = stage_step(stage)
    dots = "".join(
        f"<i class='{'done' if n < at else 'now' if n == at else ''}'></i>"
        for n in range(len(TRACK))
    )
    return (
        f"<span class='track' role='img' aria-label='Step {at + 1} of {len(TRACK)}: "
        f"{escape(TRACK[at])}'>{dots}</span>"
    )


def order_label(number) -> str:
    """An order number as people say it. The simulator's "SIM-<run>-000001" is "#000001", as in
    the playground (Moustafa, 2026-12-01: it filled four lines of the case list); every other
    number, such as the company's own, is shown as it is."""
    found = re.fullmatch(r"SIM-[0-9a-f]+-(\d+)", str(number or ""))
    return f"#{found.group(1)}" if found else str(number or "")


def _order_title(number) -> str:
    """The full number on hover, only when the label shortens it."""
    return f" title='{escape(number)}'" if number and order_label(number) != number else ""


def _chips(flags, reason=None):
    """Flag chips; a handoff in the agent's words is the first chip, with its reason on hover
    (the case page shows it in full)."""
    if not flags:
        return ""
    hover = f" title='{escape(reason)}'" if reason else ""
    return "".join(
        f"<span class='chip'{hover if n == 0 else ''}>{escape(flag)}</span>"
        for n, flag in enumerate(flags)
    )


def _stamp(at, rel, *, waiting=False):
    """A time the script can keep live ("5 min ago", "in 12 min"); plain text without it."""
    marker = " data-wait" if waiting else ""
    return (
        f"<time datetime='{at.isoformat()}' data-rel='{rel}'{marker} "
        f"title='{_full(at)}'>{_time(at)}</time>"
    )


def _wait(row):
    return (
        "<br>".join(
            f"{escape(who)} <small>· {_stamp(at, 'since', waiting=True)}</small>"
            for who, at in row["waiting_since"].items()
        )
        or ""
    )


def _next(row, now=None):
    if not row["next_check"]:
        return ""
    late = now is not None and row["next_check"] < now
    return ("<span class='overdue'>Overdue</span> " if late else "") + _stamp(
        row["next_check"], "until"
    )


def _ids(row):
    return f" data-case='{escape(row['id'])}' data-step='{stage_step(row['stage'])}'"


def _table(visible, now=None):
    headers = ("Order", "Kind", "Stage", "Waiting on · since", "Next check", "Flags")
    parts = [
        "<table class='case-list'><caption>Times in Beirut</caption><thead><tr>",
        "".join(f"<th scope='col'>{h}</th>" for h in headers),
        "</tr></thead><tbody>",
    ]
    for row in visible:
        order, shown = escape(row["order"]), order_label(row["order"])
        short = shown if len(shown) < 23 else shown[:6] + "…" + shown[-8:]
        link = (
            f"<a href='/operations/cases/{escape(row['id'])}' aria-label='{order}'"
            f"{_order_title(row['order'])}>"
            f"<span class='desktop-only'>{escape(shown)}</span><span class='phone-only'>"
            f"{escape(short)}</span></a>"
        )
        if row["needs_you"]:
            link += "<span class='needs-label'>Needs you</span>"
        values = (
            link,
            escape(row["kind"]),
            stage_track(row["stage"]) + " " + escape(row["stage"]),
            _wait(row),
            _next(row, now),
            _chips(row["flags"], row.get("flag_reason")),
        )
        marked = " class='needs-you'" if row["needs_you"] else ""
        parts.append(
            f"<tr{marked}{_ids(row)}>"
            + "".join(
                f"<td data-label='{h}'>{v}</td>" for h, v in zip(headers, values, strict=True)
            )
            + "</tr>"
        )
    return "".join(parts) + "</tbody></table>"


def _cards(visible, latest, now=None):
    parts = ["<ul class='case-cards' aria-label='Open cases'>"]
    for row in visible:
        needs = "<p class='needs-label'>Needs you</p>" if row["needs_you"] else ""
        details = (
            (f"{icon('user-round')}Waiting on", _wait(row)),
            (f"{icon('clock')}Next check", _next(row, now)),
        )
        facts = "".join(f"<dt>{name}</dt><dd>{value}</dd>" for name, value in details if value)
        flags = _chips(row["flags"], row.get("flag_reason"))
        parts.append(
            f"<li class='case-card{' needs-you' if row['needs_you'] else ''}'{_ids(row)}>"
            f"<h3><a href='/operations/cases/{escape(row['id'])}'{_order_title(row['order'])}>"
            f"{escape(order_label(row['order']))}</a></h3>"
            f"{needs}<p class='kind'>{escape(row['kind'])}</p>"
            f"<p class='stage'>{stage_track(row['stage'])} {escape(row['stage'])}</p>"
            + (f"<dl>{facts}</dl>" if facts else "")
            + (f"<p class='chips'>{flags}</p>" if flags else "")
            + (
                f"<p class='latest'>Latest: {escape(latest[row['id']]['text'])} · "
                f"{_stamp(latest[row['id']]['at'], 'since')}</p>"
                if row["id"] in latest
                else ""
            )
            + "</li>"
        )
    return "".join(parts) + "</ul>"


def case_list(rows, needs_you, view: str | None = None, events=(), now=None):
    """The open cases as rows, cards, or (no choice made) rows on a wide screen and cards on a
    phone. "Needs you" cases come first in every view and never move by themselves."""
    mode = view if view in VIEWS else "auto"
    query = "needs_you=1&" if needs_you else ""
    parts = [
        f"<section class='case-section view-{mode}' id='cases' tabindex='-1'><h2>Open cases</h2>",
        "<div class='case-tools'><nav class='case-filters' aria-label='Case filters'>",
    ]
    for active, title, count, href in (
        (not needs_you, "All open", len(rows), "/operations#cases"),
        (
            needs_you,
            "Needs you",
            sum(r["needs_you"] for r in rows),
            "/operations?needs_you=1#cases",
        ),
    ):
        selected = " aria-current='page'" if active else ""
        parts.append(f"<a href='{href}'{selected}>{title} ({count})</a>")
    parts.append("</nav><nav class='case-filters view-switch' aria-label='Show cases as'>")
    for name, title in (("rows", "Rows"), ("cards", "Cards")):
        selected = " aria-current='true'" if mode == name else ""
        parts.append(f"<a href='/operations?{query}view={name}#cases'{selected}>{title}</a>")
    parts.append("</nav></div>")
    visible = [r for r in rows if r["needs_you"] or not needs_you]
    if not visible:
        message = "No open cases need you." if needs_you else "No open coordination cases."
        return "".join(parts) + f"<p>{message}</p></section>"
    if mode != "cards":
        parts.append(_table(visible, now))
    if mode != "rows":
        latest = {}
        for event in events:  # newest first
            latest.setdefault(event.get("case_id"), event)
        parts.append(_cards(visible, latest, now))
    return "".join(parts) + "</section>"


def counts(pulse) -> str:
    """The Overview's top row: what needs a person, what is late, how much is open, and the
    share of the last 7 days' closed cases handled without staff, with a small daily trend.
    Needs you is first and the only red; overdue checks are amber."""
    if pulse is None:
        return ""
    needs, overdue = pulse["needs_you"], pulse["overdue"]
    items = [
        ("Needs you", needs, " alert" if needs else "", "hand", ""),
        ("Overdue checks", overdue, " late" if overdue else "", "clock", ""),
        ("Open cases", pulse["open"], "", "package", ""),
    ]
    parts = ["<ul class='counts' aria-label='Now'>"]
    for name, value, extra, glyph, sub in items:
        parts.append(
            f"<li class='count{extra}' data-count='{name}'>{icon(glyph)}"
            f"<span class='n' data-value='{value}'>{value}</span>"
            f"<span class='what'>{name}</span>{sub}</li>"
        )
    closed, handled = pulse["closed_week"], pulse["handled_alone_week"]
    shown = f"{round(100 * handled / closed)}%" if closed else "No closures"
    sub = f"{handled} of {closed} closed cases" if closed else "None closed yet"
    parts.append(
        f"<li class='count share{' good' if closed else ''}'>{icon('route')}"
        f"<span class='n'>{shown}</span>"
        f"<span class='what'>Handled without staff · 7 days</span>"
        f"<span class='sub'>{sub}</span>{_spark(pulse.get('closure_trend', []))}</li>"
    )
    return "".join(parts) + "</ul>"


AGES = (
    ("Under 4 h", timedelta(hours=4), "green"),
    ("4–24 h", timedelta(hours=24), "primary"),
    ("1–3 days", timedelta(days=3), "accent"),
    ("Over 3 days", None, "amber"),
)


def age_bar(rows, now) -> str:
    """Open cases by age (operations monitoring plan, step 3): one small bar under the top row.
    Old cases are amber, not red: red stays for "needs you"."""
    if not rows:
        return ""
    found = [0] * len(AGES)
    for row in rows:
        age = now - row["opened_at"]
        found[next(n for n, (_, upto, _) in enumerate(AGES) if upto is None or age < upto)] += 1
    old = found[-1]
    return (
        "<section class='ages' aria-labelledby='ages-title'>"
        + charts.segments(
            "Open cases by age",
            [(name, n, tone) for (name, _, tone), n in zip(AGES, found, strict=True)],
            note=(f"{old} open more than 3 days: read their timelines." if old else ""),
        )
        .replace("<figcaption>", "<figcaption id='ages-title'>", 1)
        .replace("</figcaption>", f"{metrics.help_html('open_age')}</figcaption>", 1)
        + "</section>"
    )


def _spark(trend) -> str:
    """Seven small daily bars: closed cases, the part handled without staff filled."""
    if not trend:
        return ""
    peak = max(1, *(entry["closed"] for entry in trend))
    bars = "".join(
        f"<i title='{date.fromisoformat(entry['day']):%a %d %b}: {entry['handled']} of "
        f"{entry['closed']} without staff' style='--all:{100 * entry['closed'] / peak:.0f}%;"
        f"--alone:{100 * entry['handled'] / max(1, entry['closed']):.0f}%'></i>"
        for entry in trend
    )
    return f"<span class='spark' aria-hidden='true'>{bars}</span>"


def needs_list(rows, queues=()) -> str:
    """What needs a person, right under the top row: each case with why and how long it has
    waited, then the System queues that hold items (count, anchor, label). Kept still (no
    motion on needs you); hidden when nothing needs a person."""
    waiting = [row for row in rows if row["needs_you"]]
    if not waiting and not queues:
        return "<section id='needs-you' class='needs-you needs-panel' hidden></section>"
    parts = [
        "<section id='needs-you' class='needs-you needs-panel' aria-labelledby='needs-title'>",
        "<h2 id='needs-title'>Needs you</h2><ul>",
    ]
    for row in waiting:
        since = row["waiting_since"].get("Staff") or row["since"] or row["opened_at"]
        why = row.get("flag_reason") or ", ".join(row["flags"])
        parts.append(
            f"<li><a href='/operations/cases/{escape(row['id'])}'{_order_title(row['order'])}>"
            f"{escape(order_label(row['order']))}</a>"
            f"<span class='kind'>{escape(row['kind'])}</span>"
            f"<span class='why'>{escape(why)}</span>"
            f"<span class='waited'>waiting since {_stamp(since, 'since')}</span></li>"
        )
    for count, anchor, label in queues:
        parts.append(
            f"<li><a href='/operations/system#{escape(anchor)}'>{escape(label)}</a>"
            f"<span class='kind'>{count} waiting</span>"
            "<span class='why'>System queue</span></li>"
        )
    return "".join(parts) + "</ul></section>"


def nav(current: str) -> str:
    """The shared admin navigation and status bar."""
    # EV19 (owner, 2026-11-25): daily operations, the three evaluation spaces, administration.
    # Operations monitoring plan (owner, 2026-12-03): pages by question, in the order a person
    # uses them: now, is it working, is a change safe, what to improve.
    groups = (
        (
            "Now",
            (
                ("operations", "/operations", "Overview", "layout-dashboard"),
                ("playground", "/operations/playground", "Playground", "message-square"),
            ),
        ),
        (
            "Is it working?",
            (
                ("outcomes", "/operations/outcomes", "Outcomes", "chart-column"),
                ("quality", "/operations/quality", "Agent quality", "star"),
                ("health", "/operations/health", "Service health", "server"),
            ),
        ),
        (
            "Is a change safe?",
            (("testing", "/operations/testing", "Testing and releases", "activity"),),
        ),
        (
            "Improve",
            (("weekly", "/operations/insights/weekly", "Weekly review", "calendar-range"),),
        ),
        (
            "Administration",
            (("system", "/operations/system", "System", "pause"),),
        ),
    )
    sections = {
        "operations": (("cases", "Open cases"),),
        "system": (
            ("staff-queues", "Staff queues"),
            ("release-controls", "Release controls"),
            ("company-connection", "Company connection"),
            ("spending-and-audit", "Spending and audit"),
        ),
    }
    current = "operations" if current == "home" else current
    group_html = []
    for label, links in groups:
        items = []
        for key, href, title, glyph in links:
            selected = " aria-current='page'" if key == current else ""
            items.append(f"<li><a href='{href}'{selected}>{icon(glyph)}{title}</a>")
            if key in sections:
                items.append("<ul class='admin-sections'>")
                for anchor, name in sections[key]:
                    active = " aria-current='location'" if anchor == current else ""
                    items.append(f"<li><a href='{href}#{anchor}'{active}>{name}</a></li>")
                items.append("</ul>")
            items.append("</li>")
        group_html.append(
            f"<div class='admin-group' role='group' aria-label='{label}'>"
            f"<p aria-hidden='true'>{label}</p><ul class='admin-pages'>{''.join(items)}</ul></div>"
        )
    return (
        "<aside class='admin-sidebar'><div class='admin-sidebar-head'>"
        f"<a class='admin-brand' href='/operations'>{icon('route')}WASEL</a>"
        "<button class='admin-menu' type='button' aria-expanded='false' "
        "aria-controls='admin-links' hidden>Menu</button></div>"
        "<nav class='admin-links' id='admin-links' aria-label='Operations navigation'>"
        f"{''.join(group_html)}</nav></aside><header class='topbar'></header>"
        "<script src='/operations/lively.js' defer></script>"
        "<script src='/operations/assets/buttons.js' defer></script>" + tours.block(current)
    )


def feed(events) -> str:
    """What is happening: the latest real events, newest first, apart from "needs you"."""
    parts = [
        "<aside class='feed' id='activity' aria-labelledby='activity-title'>",
        "<h2 id='activity-title'>Activity</h2>",
    ]
    if not events:
        return "".join(parts) + "<p class='empty'>No recent activity.</p></aside>"
    parts.append("<ol aria-live='polite'>")
    for event in events:
        order = event.get("order")
        subject = (
            f"<a href='/operations/cases/{escape(event['case_id'])}'{_order_title(order)}>"
            f"{escape(order_label(order))}</a> · "
            if order
            else ""
        )
        parts.append(
            f"<li data-event='{escape(event['id'])}' class='kind-{escape(event['kind'])}'>"
            f"{subject}{escape(event['text'])} "
            f"<small>{_stamp(event['at'], 'since')}</small></li>"
        )
    return "".join(parts) + "</ol></aside>"


def _checks(checked):
    """Step 5 (owner, 2026-11-22): the scorecard's message rules and question limits on this
    case, with each message that broke a rule."""
    if checked is None:
        return ""
    parts = ["<section class='card checks' id='checks' aria-labelledby='checks-title'>"
             "<h2 id='checks-title'>Checks</h2>"]  # fmt: skip
    if not checked["broken"]:
        parts.append(
            f"<p class='ok'>{icon('circle-check')}No message rule broken; questions within "
            "their limits.</p>"
        )
    for broken in checked["broken"]:
        state = "needs you" if broken["needs_you"] else "shown and counted"
        if (
            broken["needs_you"]
            and checked["reviewed_at"]
            and broken["last_at"] <= checked["reviewed_at"]
        ):
            state = f"reviewed {_time(checked['reviewed_at'])}"
        parts.append(f"<p><strong>{escape(broken['reads'].capitalize())}</strong> · {state}</p>")
        if broken.get("detail"):
            parts.append(f"<p>{escape(broken['detail'])}</p>")
        if broken["messages"]:
            parts.append("<ol>")
            for message in broken["messages"]:
                parts.append(
                    f"<li><time>{_time(message['at'])}</time>"
                    f"<strong>To {escape(str(message['to']).replace('_', ' '))}</strong>"
                    f"<p dir='auto'>{escape(message['text'])}</p></li>"
                )
            parts.append("</ol>")
    if checked["questions"]:
        counts = ", ".join(
            f"{escape(role.replace('_', ' '))} {q['asked']} of {q['limit']}"
            for role, q in checked["questions"].items()
        )
        parts.append(f"<p>Questions before the first report: {counts}.</p>")
    return "".join(parts) + "</section>"


def _given(rating) -> str:
    marks = " · ".join(
        f"{escape(MARK_READS[m])}: "
        + ("pass" if rating["marks"][m] else "<span class='fail'>fail</span>")
        + (f" ({escape(rating['faults'][m])})" if m in rating.get("faults", {}) else "")
        for m in MARKS
    )
    note = f" — {escape(rating['note'])}" if rating.get("note") else ""
    return (
        f"<div class='given'><strong>{escape(rating['rater'])}</strong>, "
        f"{_time(_parse(rating['at']))}: {marks}{note}</div>"
    )


def _parse(value):
    from datetime import datetime

    return datetime.fromisoformat(value)


def _hidden(token, kind, subject, case_id) -> str:
    return (
        f"<input type='hidden' name='token' value='{escape(token)}'>"
        f"<input type='hidden' name='kind' value='{escape(kind)}'>"
        f"<input type='hidden' name='subject' value='{escape(subject)}'>"
        f"<input type='hidden' name='case' value='{escape(case_id)}'>"
    )


def rating_section(rating, case_id: str, token: str | None) -> str:
    """Rating plan T1–T2 (owner, 2026-11-22): each agent message's marks and the case's ticks."""
    from wasel_runtime.ratings import fault_codes, fault_labels

    if rating is None:
        return ""
    codes, meanings = fault_codes(), fault_labels()
    rated = sum(len(m["ratings"]) for m in rating["messages"]) + len(rating["problems"])
    said = f"{len(rating['messages'])} agent message{'' if len(rating['messages']) == 1 else 's'}"
    said += f" · {rated} rating{'' if rated == 1 else 's'} given" if rated else " · not rated yet"
    parts = ["<section class='card ratings' aria-labelledby='rating'>"
             "<details class='fold' data-keep='rating'><summary>"
             f"<h2 id='rating'>Rate the agent</h2><span class='hint'>{said}</span></summary>",
             "<!--staff--><p class='hint'>Pass or fail on the grader's four marks; a fail "
             "needs its fault code, a note is optional. Rating again replaces your earlier "
             "rating in the counts."
             "</p><!--/staff-->"]  # fmt: skip
    if not rating["messages"]:
        parts.append("<p class='hint'>No agent message on this case yet.</p>")
    for message in rating["messages"]:
        to = escape(message["role"].replace("_", " "))
        parts.append(
            f"<div class='rate'><strong>To {to}</strong> · <time>{_time(message['at'])}</time>"
            f"<p dir='auto'>{escape(message['text'])}</p>"
            + "".join(_given(r) for r in message["ratings"])
        )
        if token:
            fields = []
            for mark in MARKS:
                options = "".join(
                    f"<option value='{escape(c)}'>{escape(c)}: {escape(meanings.get(c, ''))}"
                    "</option>"
                    for c in codes[mark]
                )
                fields.append(
                    f"<fieldset><legend>{escape(MARK_READS[mark])}</legend>"
                    f"<label><input type='radio' name='mark_{mark}' value='pass' required> pass"
                    f"</label><label><input type='radio' name='mark_{mark}' value='fail'> fail"
                    f"</label><label class='fault'>fault <select name='fault_{mark}'>"
                    "<option value=''>choose the fault"
                    f"</option>{options}</select></label></fieldset>"
                )
            parts.append(
                "<!--staff--><details><summary>Rate this message</summary>"
                "<form method='post' action='/operations/rate'>"
                + _hidden(token, "message", message["id"], case_id)
                + "".join(fields)
                + "<input type='text' name='note' placeholder='Note (optional)' maxlength='500'>"
                " <input type='text' name='actor' placeholder='Your name' required maxlength='80'"
                " aria-label='Your name' autocomplete='name'> <button>Save rating</button></form>"
                "</details>"
                "<!--/staff-->"
            )
        parts.append("</div>")
    heading = "<h3>What went wrong on this case</h3>"
    parts.append(heading if rating["problems"] else f"<!--staff-->{heading}<!--/staff-->")
    for given in rating["problems"]:
        ticks = ", ".join(escape(PROBLEMS[p]) for p in given["problems"]) or "nothing"
        note = f" — {escape(given['note'])}" if given.get("note") else ""
        parts.append(
            f"<div class='given'><strong>{escape(given['rater'])}</strong>, "
            f"{_time(_parse(given['at']))}: {ticks}{note}</div>"
        )
    if token:
        boxes = "".join(
            f"<label><input type='checkbox' name='problem' value='{escape(key)}'> "
            f"{escape(reads)}</label>"
            for key, reads in PROBLEMS.items()
        )
        parts.append(
            "<form class='problems' method='post' action='/operations/rate'>"
            + _hidden(token, "case", case_id, case_id)
            + boxes
            + "<input type='text' name='note' placeholder='Note (needed for something else)'"
            " maxlength='500'> <input type='text' name='actor' placeholder='Your name' required"
            " maxlength='80' aria-label='Your name' autocomplete='name'> <button>Save</button>"
            "</form>"
        )
    return "".join(parts) + "</details></section>"


def _quote(event) -> str:
    if event is None:
        return "none yet"
    at, who, text = event
    text = text if len(text) <= 280 else text[:279].rstrip() + "…"
    return f"{escape(who)}, {_time(at)}: “{escape(text)}”"


def handover_summary(handover) -> str:
    """Staff actions plan S9: shown at the top while staff hold the case. Saved records only."""
    if not handover:
        return ""
    waits = ", ".join(
        f"{escape(who)} since {_time(at)}" for who, at in handover["waiting_since"].items()
    )
    questions = "".join(f"<li>{escape(q)}</li>" for q in handover["open_questions"])
    report = "none"
    if handover["report"]:
        report = f"{escape(handover['report_state'])}"
        if handover["decision"]:
            report += f" — “{escape(handover['decision'])}”"
    next_check = _time(handover["next_check"]) + " Beirut" if handover["next_check"] else "none"
    return (
        "<section class='card handover' aria-label='Handover summary'>"
        f"<h2>Held by {escape(handover['by'])} since {_time(handover['since'])} Beirut</h2>"
        "<p>The agent takes no step on this case until it is handed back.</p>"
        f"<p><strong>Stage:</strong> {escape(handover['stage'])}</p>"
        f"<p><strong>Waiting on:</strong> {waits or 'nobody'}</p>"
        f"<p><strong>Last message in:</strong> {_quote(handover['last_in'])}</p>"
        f"<p><strong>Last message out:</strong> {_quote(handover['last_out'])}</p>"
        "<p><strong>Open questions:</strong></p>"
        + (f"<ul>{questions}</ul>" if questions else "<p>none</p>")
        + f"<p><strong>Report:</strong> {report}</p>"
        f"<p><strong>Next check:</strong> {next_check} (it does nothing while held)</p>"
        "</section>"
    )


def _form(token, case_id, action, body, button, why="", *, open_=False) -> str:
    """One staff action as a button that opens its own small form (case page cleanup, owner
    2026-12-03: the forms stood before the conversation, each with its own name box)."""
    shown = " open" if open_ else ""
    return (
        f"<details class='act' data-keep='act-{escape(action)}'{shown}>"
        f"<summary>{escape(button)}</summary>"
        f"<form method='post' action='/operations/cases/{escape(case_id)}/act'>"
        f"<input type='hidden' name='token' value='{escape(token)}'>"
        f"<input type='hidden' name='action_id' value='{uuid4()}'>"
        f"<input type='hidden' name='action' value='{escape(action)}'>"
        + (f"<p class='why'>{why}</p>" if why else "")
        + body
        + " <input type='text' name='actor' placeholder='Your name' required maxlength='80'"
        f" aria-label='Your name' autocomplete='name'> <button>{escape(button)}</button></form>"
        "</details>"
    )


def _send_form(token, case_id, people) -> str:
    """Step 2 (S3, S10): staff write to one person on the case while they hold it."""
    options = "".join(
        f"<option value='{escape(p['thread'])}'>{escape(p['who'])}</option>" for p in people
    )
    return _form(
        token,
        case_id,
        "case_send",
        f"<label>To <select name='to' required>{options}</select></label><br>"
        "<label>Message <textarea name='text' maxlength='1000' rows='3' required"
        " dir='auto'></textarea></label><br>",
        "Send as staff",
        "Sent as you type it and shown on the case with your name. No reply reminder starts. "
        "A merchant placing an order gets it when they finish.",
        open_=True,
    )


def staff_actions(row, token: str | None) -> str:
    """Staff actions plan steps 1 and 2. Only Send as staff, Re-send the report and Check now
    send anything or wake the agent themselves (hand back and a recorded decision wake it)."""
    if not token:
        return ""
    case_id = row["id"]
    # A grader's copy drops the whole part (it would be a heading over removed forms).
    parts = ["<!--staff--><section class='card staff-actions' id='actions'><h2>Staff actions</h2>"]
    if not row.get("is_open", True):
        return "".join(parts) + "<p>The case is closed.</p></section><!--/staff-->"
    parts.append("<div class='acts'>")
    if row.get("held") and row.get("people"):
        parts.append(_send_form(token, case_id, row["people"]))
    if not row.get("held") and not row.get("agent_off"):
        parts.append(
            _form(
                token,
                case_id,
                "case_check_now",
                "",
                "Check now",
                "The agent looks at the case once, right away (a paid model call; it may send "
                "messages). At most once every 10 minutes.",
            )
        )
    if not row.get("held") and row.get("report_sent"):
        parts.append(
            _form(
                token,
                case_id,
                "case_resend_report",
                "",
                "Re-send the report",
                "Sends the waiting report to the manager again, at most once an hour. Refused "
                "if a reply or company step came after it; use Check now then. The manager's "
                "reminder starts again.",
            )
        )
    if row.get("held"):
        parts.append(
            _form(
                token,
                case_id,
                "case_hand_back",
                "<label>Note for the agent (optional) <input type='text' name='detail'"
                " maxlength='500' placeholder='What you learned or did'></label>",
                "Hand back",
                "Missed reminders are dropped; other missed checks run as usual. Then the agent "
                "looks at the case once, right away (a paid model call; it may send messages).",
            )
        )
    else:
        parts.append(
            _form(
                token,
                case_id,
                "case_take_over",
                "",
                "Take over",
                "The agent takes no step on this case until you hand it back. Replies are "
                "still saved here.",
            )
        )
    if row.get("flagged"):
        parts.append(_form(token, case_id, "case_clear_flag", "", "Clear the flag"))
    if row.get("next_check"):
        current = row["next_check"].astimezone(BEIRUT).strftime("%Y-%m-%dT%H:%M")
        parts.append(
            _form(
                token,
                case_id,
                "case_next_check",
                "<label>New time, Beirut <input type='datetime-local' name='detail'"
                f" value='{current}' required></label>",
                "Move the next check",
                "Any future time within 7 days.",
            )
        )
    later = []
    choices = row.get("decision_choices")
    if choices is not None:
        if not choices["sent"]:
            later.append("<p class='why'>A report is prepared but has not reached the manager "
                         "yet, so no decision can be recorded.</p>")  # fmt: skip
        else:
            options = "".join(
                f"<option value='{escape(m['id'])}'>{_time(m['at'])}: {escape(m['text'][:90])}"
                "</option>"
                for m in choices["messages"]
            )
            pick = (
                "<label><input type='radio' name='how' value='message' required> The manager's "
                f"message <select name='message'>{options}</select></label>"
                if options
                else ""
            )
            parts.append(
                _form(
                    token,
                    case_id,
                    "case_decide",
                    "<label>Decision <select name='decision' required>"
                    "<option value='approve'>Approve</option>"
                    "<option value='change'>Approve with a change</option>"
                    "<option value='decline'>Decline</option></select></label><br>"
                    + pick
                    + "<label><input type='radio' name='how' value='phone'"
                    + ("" if options else " required checked")
                    + "> Said by phone: <input type='text' name='words' maxlength='500'"
                    ' placeholder="The manager\'s words"></label>',
                    "Record the decision",
                    "Shown as “said by phone, recorded by (your name)” when typed. The agent then "
                    "tells people (a paid model call), or at hand back if the case is held.",
                )
            )
    parts.append(
        _form(
            token,
            case_id,
            "case_close",
            "<label>Reason <textarea name='detail' minlength='10' maxlength='500' rows='2'"
            " required></textarea></label>",
            "Close the case",
            "Nothing is sent to anyone; tell people yourself. Pending checks are cancelled.",
        )
    )
    parts.append("</div>")
    parts.extend(later)
    parts.append("<p class='hint'>Each action is recorded with your name and the time.</p>")
    return "".join(parts) + "</section><!--/staff-->"


# Case page redesign (owner, 2026-12-02: "make the experience in this page much much better").
# The page's own styles sit under <main class='case-detail'>, never <body>, so they cannot
# recolour the shared sidebar (it showed dark links on the dark sidebar).
TIMELINE_GROUPS = (
    ("all", "All"),
    ("messages", "Messages"),
    ("company", "Company steps"),
    ("agent", "Agent and staff"),
)


# Timeline rows that show something stopped: a handoff, a refused or blocked action, a held
# draft, a failed wake or a postponed check (blocked actions shown 2026-12-03).
ALERTS = (
    "Handoff",
    "Action refused",
    "Action blocked",
    "Draft blocked",
    "Draft held",
    "Wake failed",
    "Check postponed",
    "Missed check",
)


def _look(kind: str) -> tuple[str, str, str]:
    """(filter group, look, icon) for a timeline entry, read from its saved kind label."""
    if kind.endswith("→ WASEL"):
        return "messages", "msg in", "message-square"
    if kind.startswith(("WASEL →", "Staff (")):
        return "messages", "msg out", "route" if kind.startswith("WASEL") else "user-round"
    if kind == "Message released":
        return "messages", "note", "route"
    if kind.startswith("Company"):
        return "company", "company", "truck"
    if kind == "Case opened":
        return "milestone", "milestone", "play"
    if kind == "Case closed" or kind.startswith("Closed by staff"):
        return "milestone", "milestone closed", "circle-check"
    if "by staff" in kind or kind.startswith("Handed back"):
        return "agent", "staff", "hand"
    if kind == "Flag" or kind.startswith(ALERTS):
        return "agent", "alert", "triangle-alert"
    if kind.startswith("Recovered"):
        return "agent", "agent", "rotate-ccw"
    if kind.startswith("Manager"):
        return "agent", "decision", "flag"
    return "agent", "agent", "activity"


SIM_NUMBER = re.compile(r"(?<![\w-])SIM-[0-9a-f]+-\d+(?![\w-])")
LONG = 320  # characters; a longer message shows its start and "Show all"


def _body(text: str, anchor: str) -> str:
    """A timeline entry's words. A long one (most messages carry English and Arabic) shows its
    first lines; "Show all" opens the rest without a script. A simulator order number in the
    words reads as its short label, as in the Playground (owner, 2026-12-04: "Order
    SIM-15a0...-000012" filled the message)."""
    if not text:
        return ""
    text = SIM_NUMBER.sub(lambda found: order_label(found.group(0)), text)
    if len(text) <= LONG and text.count("\n") < 7:
        return f"<p class='body' dir='auto'>{escape(text)}</p>"
    start = text[:LONG]
    if text.count("\n") >= 7:
        start = "\n".join(start.split("\n")[:6])
    return (
        f"<details class='more' data-keep='more-{escape(anchor)}'><summary>"
        f"<span class='body short' dir='auto'><span class='clip'>{escape(start.rstrip())}…"
        "</span></span>"
        "<span class='show'>Show all</span></summary>"
        f"<p class='body' dir='auto'>{escape(text)}</p></details>"
    )


def _timeline(events) -> str:
    """The case's story, oldest first, grouped by Beirut day. The filter (in lively.js) sets
    `data-show` on the section, so it survives the live refresh that swaps the list."""
    buttons = "".join(
        f"<button type='button' data-show='{key}' aria-pressed='{str(key == 'all').lower()}'>"
        f"{title}</button>"
        for key, title in TIMELINE_GROUPS
    )
    parts = [
        "<section class='card tl' id='timeline' data-show='all' aria-labelledby='tl-title'>"
        "<div class='tl-tools'><h2 id='tl-title'>Timeline</h2>"
        f"<div class='tl-filter' role='group' aria-label='Show' hidden>{buttons}</div></div>"
        "<p class='hint'>Times in Beirut, oldest first.</p><ol class='timeline'>"
    ]
    if not events:
        parts.append("<li class='day'><p class='empty'>Nothing recorded yet.</p></li>")
    day = None
    for (at, kind, text), anchor in zip(events, event_anchors(events), strict=True):
        local = at.astimezone(BEIRUT)
        if local.date() != day:
            if day is not None:
                parts.append("</ol></li>")
            day = local.date()
            parts.append(f"<li class='day'><h3>{local.strftime('%A %d %B')}</h3><ol>")
        group, look, glyph = _look(kind)
        body = _body(text, anchor)
        parts.append(
            f"<li class='ev {look}' data-group='{group}' id='{anchor}'>"
            f"<span class='mark'>{icon(glyph)}</span>"
            f"<div><p class='head'><strong>{escape(kind)}</strong> <time "
            f"datetime='{at.isoformat()}' title='{_full(at)}'>{local.strftime('%H:%M')}</time>"
            f"</p>{body}</div></li>"
        )
    if day is not None:
        parts.append("</ol></li>")
    return "".join(parts) + "</ol></section>"


def _state(row) -> str:
    if not row.get("is_open", True) or row["stage"] == "Closed":
        return f"<span class='state closed'>{icon('circle-check')}Closed</span>"
    if row.get("held"):
        return f"<span class='state held'>{icon('hand')}Held by staff</span>"
    if row["needs_you"]:
        return f"<span class='state needs'>{icon('triangle-alert')}Needs a person</span>"
    return f"<span class='state'>{icon('activity')}With the agent</span>"


def stage_steps(stage: str) -> str:
    """The five-step stage bar with words, for the case page."""
    at, closed = stage_step(stage), stage == "Closed"
    items = []
    for n, name in enumerate(TRACK):
        state = "done" if n < at or closed else "now" if n == at else "next"
        mark = "✓" if state == "done" else str(n + 1)
        current = " aria-current='step'" if n == at else ""
        items.append(
            f"<li class='{state}'{current}><span class='dot' aria-hidden='true'>{mark}</span>"
            f"<span class='name'>{escape(name)}</span></li>"
        )
    label = f"Step {at + 1} of {len(TRACK)}: {TRACK[at]}"
    return f"<ol class='stages' aria-label='{escape(label)}'>{''.join(items)}</ol>"


def _now(row) -> str:
    """What is true now: the saved stage, who the case waits on, the next check and the flags."""
    facts = [("Stage", escape(row["stage"]))]
    if not row.get("handover"):  # the held summary says who and the next check
        waits = "".join(
            f"<span>{escape(who)} <small>since {_time(at)}</small></span>"
            for who, at in row["waiting_since"].items()
        )
        facts.append(("Waiting on", waits or "Nobody"))
        if row.get("step_owners"):
            facts.append(("Next to act", escape(", ".join(row["step_owners"]))))
        facts.append(("Next check", _time(row["next_check"]) if row["next_check"] else "None"))
    chips = "".join(f"<span class='chip'>{escape(flag)}</span>" for flag in row["flags"])
    facts.append(("Flags", chips or "None"))
    if row.get("opened_at"):
        facts.append(("Opened", _time(row["opened_at"])))
    rows = "".join(f"<dt>{name}</dt><dd>{value}</dd>" for name, value in facts)
    return (
        "<section class='card' aria-labelledby='now-title'><h2 id='now-title'>Now</h2>"
        f"<dl class='facts'>{rows}</dl><p class='hint'>Times in Beirut.</p>{_behind(row)}"
        "</section>"
    )


def _behind(row) -> str:
    """Model cost and the case's traces: one folded line under Now (for debugging, not
    watching)."""
    cost = escape(_cost(row)) or "None recorded"
    short = "no model cost"
    if row["cost_usd"] is not None:
        short = f"USD {Decimal(row['cost_usd']):.3f}" + (" partial" if row["partial_cost"] else "")
    count = len(row["traces"])
    short += f" · {count} trace{'' if count == 1 else 's'}"
    if row["traces"]:
        links = "".join(
            f"<a href='{escape(url)}' rel='noreferrer' title='Langfuse trace {escape(tid)}'>"
            f"{escape(tid[:8])}</a>"
            if url
            else f"<span title='Local trace'>{escape(tid[:8])}</span>"
            for tid, url in row["traces"]
        )
        traces = f"<div class='traces'>{links}</div>"
    else:
        traces = "<p class='hint'>No trace recorded.</p>"
    return (
        f"<details class='behind' data-keep='behind'><summary>Behind the scenes: {short}"
        f"</summary><dl class='facts'><dt>Model cost</dt><dd>{cost}</dd></dl>"
        f"<h3>Langfuse traces</h3>{traces}</details>"
    )


def case_page(row, base_style, *, token: str | None = None, flash: str | None = None):
    order = escape(order_label(row["order"]))
    number = (
        f"<p class='order-number'>Company number {escape(row['order'])}</p>"
        if order_label(row["order"]) != row["order"]
        else ""
    )
    marked = " needs-you" if row["needs_you"] else ""
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{order} · WASEL</title><style>{base_style}{STYLE}</style></head>",
        "<body class='case-page'>",
        nav("cases"),
        f"<main class='case-detail{marked}'>",
        "<a class='case-back' href='/operations#cases'>← Open cases</a>",
        "<header class='case-head'><div>",
        f"<p class='kind'>{escape(row['kind'])}</p><h1>{order}</h1>{number}</div>",
        f"{_state(row)}</header>",
        stage_steps(row["stage"]),
    ]
    why = row.get("flag_reason") or (
        "; ".join(row["flags"]) if row["needs_you"] and not row.get("held") else ""
    )
    if why:
        parts.append(
            f"<div class='callout'>{icon('triangle-alert')}<p><strong>Why it needs a "
            f"person</strong>{escape(why)}</p></div>"
        )
    if flash:
        parts.append(f"<div class='flash' role='status'>{escape(flash)}</div>")
    parts.append("<div class='case-layout'><div class='case-side'>")
    parts.append(_now(row) + "</div><div class='case-main'>")
    parts.append(handover_summary(row.get("handover")))
    parts.append(staff_actions(row, token))
    parts.append(_timeline(row["events"]))
    parts.append(_checks(row.get("checks")))
    parts.append(rating_section(row.get("rating"), row["id"], token))
    return "".join(parts) + "</div></div></main></body></html>"
