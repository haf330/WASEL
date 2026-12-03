"""The Ratings page (owner, 2026-11-22, rating plan T4): agreement with the grader and between
people, per mark, with the disagreements. Read-only and local-only; all text escaped."""

from html import escape

from wasel_runtime import case_pages
from wasel_runtime.ratings import MARK_READS, PROBLEMS

STYLE = """
.rt-page{max-width:1100px;overflow-wrap:break-word}.rt-page th{overflow-wrap:normal}
.rt-page h1{font-size:1.3rem}.rt-page h2{margin-top:1.8rem}.rt-page a{color:var(--link)}
.rt-how{margin:0 0 1rem;font-size:14px;color:var(--muted);max-width:78ch}
.rt-how>summary{cursor:pointer;color:var(--primary);font-weight:700;width:max-content}
.rt-few{color:var(--muted);font-style:italic}.rt-page p.msg{white-space:pre-wrap;margin:.2rem 0}
@media(max-width:700px){.rt-page table{display:block;overflow-x:auto}}
"""
FEW = 5


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _table(headers, rows, empty) -> str:
    if not rows:
        return f"<p class='empty'>{_t(empty)}</p>"
    head = "".join(f"<th scope='col'>{_t(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _cell(summary, compared=True) -> str:
    if not compared:
        return "<span class='rt-few'>people only on real cases</span>"
    if not summary["pairs"]:
        return ""
    kappa = "" if summary["kappa"] is None else _t(summary["kappa"])
    text = f"{_t(summary['agree'])} of {_t(summary['pairs'])} ({_t(summary['share'])}%), κ {kappa}"
    if summary["pairs"] < FEW:
        text += " · <span class='rt-few'>too few to judge</span>"
    return text


def _agreement(found, title, empty) -> list[str]:
    parts = [f"<h2>{_t(title)}</h2>", f"<p>{_t(found['messages'])} messages rated.</p>"]
    if not found["messages"]:
        return parts + [f"<p class='empty'>{_t(empty)}</p>"]
    parts.append(
        _table(
            ("Mark", "People and the grader agree", "People agree with each other"),
            [
                (
                    _t(MARK_READS[m["mark"]]),
                    _cell(m["with_grader"], m["grader_compared"]),
                    _cell(m["between_people"]),
                )
                for m in found["marks"]
            ],
            empty,
        )
    )
    if found["disagreements"]:
        parts.append("<h3>Where they disagree</h3>")
        parts.append(
            _table(
                ("Message", "Mark", "Person", "Grader"),
                [
                    (
                        f"<p class='msg' dir='auto'>{_t((d['text'] or d['subject'])[:400])}</p>",
                        _t(MARK_READS[d["mark"]]),
                        f"{_t(d['who'])}: {'pass' if d['person'] else 'fail'}",
                        "pass" if d["other_says"] else "fail",
                    )
                    for d in found["disagreements"][:40]
                ],
                "",
            )
        )
    return parts


def page(view: dict, base_style: str) -> str:
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>Ratings · WASEL</title><style>{base_style}{STYLE}</style></head>",
        "<body>",
        case_pages.nav("ratings"),
        "<main class='rt-page'>",
        "<h1>Ratings</h1>",
        "<details class='rt-how'><summary>How to read this</summary>"
        "<p>Agreement counts each person's latest rating. κ (kappa) is agreement "
        "beyond chance: 1 is perfect, 0 is no better than chance. Under 5 pairs is too few to "
        "judge. The grader runs on rated real messages only on demand (paid).</p></details>",
    ]
    parts += body(view)
    parts.append("</main></body></html>")
    return "".join(parts)


def body(view: dict) -> list[str]:
    """Agreement, the latest ratings and what went wrong: on Agent quality since 2026-12-03."""
    parts = _agreement(view["live"], "Real cases", "No real message rated yet.")
    parts += _agreement(
        view["calibration"], "Calibration set (test-story messages)", "Not imported yet."
    )
    parts.append("<h2>Latest ratings on real cases</h2>")
    parts.append(
        _table(
            ("When (UTC)", "Who", "Case", "Failed marks", "Note"),
            [
                (
                    _t(r["at"][:16].replace("T", " ")),
                    _t(r["rater"]),
                    f"<a href='/operations/cases/{_t(r.get('case_id'))}#rating'>case</a>",
                    _t(", ".join(MARK_READS[m] for m, ok in r["marks"].items() if not ok) or ""),
                    _t(r.get("note") or ""),
                )
                for r in view["recent"]
            ],
            "No ratings yet.",
        )
    )
    parts.append("<h2>What went wrong, as marked on cases</h2>")
    parts.append(
        _table(
            ("When (UTC)", "Who", "Case", "Marked", "Note"),
            [
                (
                    _t(c["at"][:16].replace("T", " ")),
                    _t(c["rater"]),
                    f"<a href='/operations/cases/{_t(c['subject'])}#rating'>case</a>",
                    _t(", ".join(PROBLEMS[p] for p in c["problems"]) or "nothing"),
                    _t(c.get("note") or ""),
                )
                for c in view["cases"]
            ],
            "Nothing marked yet.",
        )
    )
    return parts
