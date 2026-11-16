"""Server-rendered history evidence. All stored text is escaped, including technical JSON."""

import json
from html import escape
from urllib.parse import urlencode


def text(value):
    return escape(str(value), quote=True)


def stamp(value):
    if value is None:
        return "Unknown time"
    return value.strftime("%Y-%m-%d %H:%M:%S UTC")


def block(value):
    return f'<pre dir="auto">{text(value)}</pre>'


def technical(label, value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return (
        f"<details><summary>{text(label)}</summary>"
        + block(
            json.dumps(
                value,
                ensure_ascii=False,
                indent=2,
                default=lambda v: v.model_dump(mode="json") if hasattr(v, "model_dump") else str(v),
            )
        )
        + "</details>"
    )


def value_text(value):
    return "Not set" if value is None else json.dumps(value, ensure_ascii=False)


def initial_status(item):
    submission = item["submission"]
    if submission is None:
        return "No submission evidence"
    if submission.result:
        return "Initial submission: " + submission.result.submission.status.value
    return (
        "Initial submission: interrupted"
        if submission.interrupted_at
        else "Initial outcome unknown"
    )


def reconciliation_status(record):
    if record.result:
        return record.result.status.value
    if record.interrupted_at:
        return "interrupted"
    if record.account_result and record.account_result.status != "ready":
        return record.account_result.status.value
    return "unfinished"


def evidence_events(item):
    events, changes, summaries = [], set(), {}
    for history in item["histories"]:
        sources = {source.message_id: source for source in history.sources}
        for change in history.changes:
            identity = (str(history.conversation_id), change.model_dump_json())
            if identity in changes:
                continue
            changes.add(identity)
            field = change.field.replace("_", " ")
            content = (
                '<div class="change"><div><span>Previous value</span>'
                + block(value_text(change.before))
                + "</div><div><span>Accepted value</span>"
                + block(value_text(change.after))
                + "</div></div>"
            )
            if not change.evidence:
                content += '<p class="notice">Supporting merchant message unavailable.</p>'
            for quote in change.evidence:
                source = sources[quote.message_id]
                content += (
                    "<details><summary>Supporting merchant message · "
                    + text(stamp(source.received_at))
                    + "</summary>"
                    + block(source.text)
                    + "<p>Recorded excerpt</p>"
                    + block(quote.excerpt)
                    + technical("Message identifier", source.message_id)
                    + "</details>"
                )
            events.append(
                (
                    change.applied_at,
                    "Field changed · " + field,
                    content,
                    f"Revision {change.revision} · application time",
                    None,
                )
            )
        for summary in history.summaries:
            summaries[(str(history.conversation_id), str(summary.message.message_reference))] = (
                summary
            )
        source = sources[history.approval_message_id]
        content = (
            block(source.text)
            + "<p>Approved the exact summary shown below.</p>"
            + "<details><summary>Approved summary</summary>"
            + block(history.summaries[-1].message.text)
            + "</details>"
            + technical(
                "Approval correlation",
                {
                    "archive_reference": history.reference,
                    "actor_id": history.actor_id,
                    "message_id": history.approval_message_id,
                    "summary_reference": history.reply.message_reference,
                    "summary_fingerprint": history.reply.message_fingerprint,
                    "confirmation": history.confirmation.model_dump(mode="json"),
                },
            )
        )
        events.append(
            (
                history.confirmation.confirmed_at,
                "Merchant approval",
                content,
                "Recorded approval time · host-supplied actor",
                "approval-" + history.reference,
            )
        )
    for summary in summaries.values():
        content = "<details><summary>Exact recorded summary</summary>" + block(summary.message.text)
        content += "</details>" + technical("Summary and send evidence", summary)
        send = summary.send_result
        content += (
            '<p class="muted">'
            + (
                "Send evidence unavailable."
                if send is None
                else "Recorded send evidence is local; it does not prove real message delivery."
            )
            + "</p>"
        )
        events.append(
            (
                summary.prepared_at,
                "Order summary recorded",
                content,
                "Summary preparation time",
                None,
            )
        )
    submission = item["submission"]
    if submission:
        reference = item["submission_history_reference"]
        correlation = (
            f'<p><a href="#approval-{text(reference)}">Matching archived approval</a></p>'
            if reference
            else '<p class="notice">Matching confirmation archive unavailable.</p>'
        )
        events.append(
            (
                submission.journal.recorded_at,
                "Initial submission recorded",
                correlation
                + technical("Exact creation request and translated parameters", submission.journal),
                "Local claim time · does not prove network delivery",
                None,
            )
        )
        if submission.result:
            result = submission.result
            events.append(
                (
                    result.submission.recorded_at,
                    "Initial submission outcome · " + result.submission.status.value,
                    technical("Recorded initial result", result),
                    "Recorded result time",
                    None,
                )
            )
        elif submission.interrupted_at:
            events.append(
                (
                    submission.interrupted_at,
                    "Initial submission interrupted",
                    "<p>No saved result. The company outcome is unknown.</p>",
                    "Recorded interruption time",
                    None,
                )
            )
    reconciliation = item["reconciliation"]
    if reconciliation:
        outcome = reconciliation_status(reconciliation)
        application = (
            "applied" if reconciliation.saved_found_application else reconciliation.case_application
        )
        content = (
            "<p>This is a later recorded lookup. "
            "The original submission result stays unchanged.</p>"
            f"<p>Application to local case: {text(application)}.</p>"
            + technical(
                "Saved reconciliation evidence",
                {
                    "claimed_at": reconciliation.claimed_at,
                    "account_recorded_at": reconciliation.account_recorded_at,
                    "lookup_prepared_at": reconciliation.lookup_prepared_at,
                    "lookup_request": reconciliation.lookup_request,
                    "account_result": reconciliation.account_result,
                    "result": reconciliation.result,
                    "interrupted_at": reconciliation.interrupted_at,
                    "case_application": reconciliation.case_application,
                    "applied_revision": reconciliation.applied_revision,
                    "saved_found_application": reconciliation.saved_found_application,
                },
            )
        )
        # Convert nested records before serializing technical content.
        at = (
            reconciliation.result.evaluated_at
            if reconciliation.result
            else reconciliation.interrupted_at
            or reconciliation.account_recorded_at
            or reconciliation.claimed_at
        )
        events.append(
            (
                at,
                "Later reconciliation · " + outcome,
                content,
                "Saved reconciliation evidence · no new company call",
                None,
            )
        )
    # Unknown times remain a separate group, never assigned a fabricated position.
    events.sort(key=lambda event: (event[0] is None, event[0].isoformat() if event[0] else ""))
    return events


def detail(item):
    if item is None:
        return (
            "<h2>Select a confirmed order</h2>"
            "<p>Choose an order to inspect its recorded evidence.</p>"
        )
    histories = item["histories"]
    output = '<h2 dir="auto">' + text(item["order"].customer_name) + "</h2>"
    output += "<p>" + text(initial_status(item)) + "</p>"
    if item["reconciliation"]:
        output += (
            "<p>Later reconciliation: "
            + text(reconciliation_status(item["reconciliation"]))
            + ". See its separate recorded evidence in the timeline.</p>"
        )
    output += '<p class="muted">Company number: ' + text(
        item["company_order_number"] or "Unavailable"
    )
    output += " · Confirmed " + text(stamp(item["confirmation"].confirmed_at)) + "</p>"
    if not histories:
        output += (
            '<p class="notice">Confirmation archive unavailable. This legacy record does not '
            "establish field changes, earlier summaries or the exact approving message.</p>"
        )
    elif any(not h.complete for h in histories):
        output += (
            '<p class="notice">Incomplete legacy history. Some earlier summaries, changes or '
            "timestamps may be missing. Available evidence is shown as recorded.</p>"
        )
    else:
        output += (
            '<p class="muted">Retained confirmation history. Selected supporting messages are '
            "included; this is not the full chat or delivery history.</p>"
        )
    output += technical(
        "Order identifiers and confirmed snapshot",
        {
            "draft_id": str(item["key"].draft_id),
            "merchant_id": item["key"].merchant_id,
            "confirmation": item["confirmation"].model_dump(mode="json"),
            "order": item["order"].model_dump(mode="json"),
        },
    )
    output += '<h3>Evidence timeline</h3><ol class="timeline">'
    events = evidence_events(item)
    for at, title, content, meaning, anchor in events:
        identity = f' id="{text(anchor)}"' if anchor else ""
        output += (
            f'<li{identity}><div class="event-meta">{text(stamp(at))}<br>{text(meaning)}</div>'
            f"<h4>{text(title)}</h4>{content}</li>"
        )
    output += "</ol>"
    if not events:
        output += "<p>No archived timeline evidence is available.</p>"
    if not item["submission"]:
        output += (
            '<p class="notice">Submission evidence unavailable. Confirmation alone does not '
            "prove submission, success or failure.</p>"
        )
    else:
        output += "<h3>Submission attempt records</h3>"
        for attempt in item["attempts"]:
            output += technical(
                attempt.kind.replace("_", " ") + " · " + stamp(attempt.recorded_at), attempt
            )
        if not item["attempts"]:
            output += '<p class="notice">Attempt records unavailable.</p>'
    if not item["reconciliation"]:
        output += '<p class="muted">No later reconciliation evidence recorded.</p>'
    return output


STYLE = """
:root { color-scheme: light;
--paper:#fff;
--ground:#f2f5f7;
--ink:#172d3b;
--muted:#4f6472;
--line:#c9d5dc;
--accent:#145d75;
--selected:#e1eef3;
--warning:#754610;
--warning-bg:#fff2d9;
}
* { box-sizing:border-box;
}
body { margin:0;
color:var(--ink);
background:var(--ground);
font:16px/1.6 system-ui,sans-serif;
}
a { color:var(--accent);
text-underline-offset:3px;
}
a:hover { text-decoration-thickness:2px;
}
:focus-visible { outline:3px solid var(--accent);
outline-offset:4px;
}
.skip { position:absolute;
left:12px;
top:-100px;
padding:10px;
background:var(--paper);
}
.skip:focus { top:8px;
}
header { background:var(--ink);
color:var(--paper);
padding:24px max(24px,calc((100vw - 1320px)/2));
}
header p { margin:4px 0 0;
max-width:75ch;
}
h1 { font-size:25px;
letter-spacing:-.02em;
margin:0;
}
h2 { font-size:26px;
line-height:1.25;
margin:0 0 12px;
overflow-wrap:anywhere;
}
h3 { margin:32px 0 12px;
font-size:20px;
}
h4 { margin:4px 0 12px;
font-size:17px;
}
p { max-width:75ch;
margin:8px 0 16px;
}
.layout { display:grid;
grid-template-columns:340px minmax(0,1fr);
max-width:1320px;
margin:auto;
}
nav { padding:28px 20px 40px;
}
nav h2 { font-size:18px;
}
main { min-width:0;
background:var(--paper);
padding:36px 40px 64px;
min-height:80vh;
}
label { display:block;
font-size:14px;
font-weight:600;
margin-bottom:6px;
}
.search { display:flex;
gap:8px;
}
input { width:100%;
min-width:0;
font:inherit;
border:1px solid var(--line);
padding:9px;
border-radius:6px;
}
button { font:inherit;
color:var(--paper);
background:var(--accent);
border:0;
border-radius:6px;
padding:9px 12px;
cursor:pointer;
}
button:hover { background:var(--ink);
}
.orders { list-style:none;
padding:0;
margin:20px 0;
}
.orders li { border-bottom:1px solid var(--line);
}
.orders a { display:block;
padding:16px 12px;
color:var(--ink);
text-decoration:none;
overflow-wrap:anywhere;
}
.orders a:hover, .orders a[aria-current] { background:var(--selected);
}
.orders a[aria-current] { outline:1px solid var(--accent);
border-radius:6px;
}
.orders strong,.orders small { display:block;
}
.orders small { font-size:13px;
color:var(--muted);
}
.muted,.event-meta { color:var(--muted);
}
.event-meta { font-size:13px;
font-variant-numeric:tabular-nums;
}
.notice { color:var(--warning);
background:var(--warning-bg);
padding:14px 16px;
border-radius:6px;
}
.timeline { list-style:none;
padding:0;
margin:0;
}
.timeline li { border-top:1px solid var(--line);
padding:22px 0 26px;
scroll-margin-top:16px;
}
.change { display:grid;
grid-template-columns:1fr 1fr;
gap:16px;
}
.change>div { min-width:0;
}
.change span { color:var(--muted);
font-size:13px;
}
pre { font:14px/1.6 ui-monospace,monospace;
white-space:pre-wrap;
overflow-wrap:anywhere;
background:var(--ground);
padding:14px;
border-radius:6px;
margin:8px 0 16px;
}
details { margin:10px 0;
}
summary { cursor:pointer;
color:var(--accent);
padding:6px 0;
}
summary:hover { text-decoration:underline;
}
footer { color:var(--muted);
padding:20px 24px;
max-width:1320px;
margin:auto;
font-size:13px;
}
@media(max-width:760px) {
.layout { display:block;
} nav { padding:24px 20px;
} main { padding:28px 20px 48px;
}
.orders { max-height:320px;
overflow:auto;
padding:4px;
} .change { grid-template-columns:1fr;
gap:0;
}
}
@media print { header,nav,footer,.skip { display:none;
} .layout { display:block;
} main { padding:0;
} }
"""


def page(merchant_id, orders=(), selected=None, *, query="", error=None):
    links = ""
    for item in orders:
        current = ' aria-current="page"' if selected and selected["key"] == item["key"] else ""
        href = "/?" + urlencode({"order": str(item["key"].draft_id), "q": query})
        links += (
            f'<li><a href="{text(href)}"{current}><strong dir="auto">'
            + text(item["order"].customer_name)
            + "</strong><small>"
            + text(stamp(item["confirmation"].confirmed_at))
            + "</small><small>"
            + text(item["company_order_number"] or "Company number unavailable")
            + "</small><small>Draft "
            + text(item["key"].draft_id)
            + "</small></a></li>"
        )
    if not links:
        links = "<li><p>No matching confirmed orders. Drafts are not included.</p></li>"
    content = (
        ('<h2>History unavailable</h2><p role="alert">' + text(error) + "</p>")
        if error
        else detail(selected)
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>WASEL · Order history</title><link rel="stylesheet" href="/style.css"></head><body>'
        '<a class="skip" href="#evidence">Skip to order evidence</a>'
        "<header><h1>WASEL · Order history</h1><p>Read-only · Local synthetic data</p></header>"
        '<div class="layout"><nav aria-label="Confirmed orders"><h2>Confirmed orders</h2>'
        '<p class="muted">Merchant: ' + text(merchant_id) + "</p>"
        '<form method="get" action="/"><label for="q">Find by customer, date or reference</label>'
        '<div class="search"><input id="q" name="q" maxlength="200" value="'
        + text(query)
        + '"><button type="submit">Find</button></div></form>'
        f'<ul class="orders">{links}</ul></nav><main id="evidence">{content}</main></div>'
        "<footer>Each page uses one database snapshot. Reload to read newer saved evidence. "
        "Times are UTC. Actor identity is supplied by the host; this viewer provides no login "
        "or production access control.</footer></body></html>"
    )
