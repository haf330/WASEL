"""The parts every evaluation and operations page opens with (design round, owner, 2026-11-30):
a header that asks the page's one question and answers it with a status pill, and a tile for a
number against its target. A status always shows an icon and a word, never colour alone."""

from html import escape

STYLE = """
.sp-top{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;
 gap:10px 18px;margin:0 0 4px}
.sp-top h1{font-size:1.5rem;margin:0}
.sp-ask{margin:2px 0 0;color:var(--muted);font-size:15px}
.sp-pill{display:inline-flex;align-items:center;gap:8px;padding:7px 15px 7px 8px;
 border-radius:999px;box-shadow:var(--raised-sm);background:var(--paper);font-weight:700;
 font-size:14px;white-space:nowrap}
.sp-ico{display:inline-grid;place-items:center;width:20px;height:20px;border-radius:50%;
 font-size:12px;font-style:normal;color:#fff;background:var(--muted);flex:none}
.met .sp-ico{background:var(--green)}.missed .sp-ico,.risk .sp-ico{background:var(--amber)}
details.sp-how{margin:4px 0 18px;font-size:14px;color:var(--muted);max-width:78ch}
details.sp-how>summary{cursor:pointer;color:var(--primary);font-weight:700;
 width:max-content;padding:4px 0}
.sp-how p{margin:6px 0}
.sp-tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:16px;
 margin:0 0 18px}
.sp-tile{margin:0;padding:16px 18px;background:var(--paper);border-radius:var(--radius);
 box-shadow:var(--raised);display:flex;flex-direction:column;gap:6px;min-width:0}
.sp-tile figcaption{font-size:12px;letter-spacing:.08em;text-transform:uppercase;
 color:var(--label);font-weight:700}
.sp-num{font-size:34px;font-weight:800;line-height:1.05;font-variant-numeric:tabular-nums}
.sp-num small{font-size:15px;font-weight:700;color:var(--muted);margin-left:4px}
.sp-tile.few .sp-num,.sp-tile.none .sp-num{font-size:20px;color:var(--muted);padding:7px 0}
.sp-bar{position:relative;height:12px;border-radius:999px;box-shadow:var(--inset);margin:4px 0}
.sp-bar>span{position:absolute;left:0;top:0;bottom:0;border-radius:999px;
 background:var(--primary)}
.met .sp-bar>span{background:var(--green)}
.missed .sp-bar>span,.risk .sp-bar>span{background:var(--amber)}
.sp-bar .aim{position:absolute;top:-5px;bottom:-5px;width:3px;margin-left:-1.5px;
 border-radius:2px;background:var(--ink)}
.sp-bar .was,.sp-key{width:12px;height:12px;border-radius:50%;background:var(--paper);
 border:3px solid var(--accent);box-sizing:border-box}
.sp-bar .was{position:absolute;top:50%;margin:-6px 0 0 -6px}
.sp-key{display:inline-block;vertical-align:-1px;margin-right:5px}
.sp-tile p{margin:0;font-size:13px;color:var(--muted)}
.sp-tile p.sp-state{margin-top:auto;padding-top:4px;font-size:14px;font-weight:700;
 color:var(--ink);display:flex;align-items:center;gap:7px}
.sp-tile.met .sp-state{color:var(--green)}
.sp-tile.missed .sp-state,.sp-tile.risk .sp-state{color:var(--amber)}
"""


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


STATES = {
    "met": ("✓", "Met"),
    "risk": ("!", "At risk"),
    "missed": ("✗", "Missed"),
    "few": ("–", "Too few to judge yet"),
    "none": ("–", "Not measured yet"),
}


def status(state: str, word: str = "") -> str:
    icon, default = STATES[state]
    return f"<i class='sp-ico' aria-hidden='true'>{icon}</i>{_t(word or default)}"


def top(title: str, question: str, state: str, verdict: str, how: list[str]) -> str:
    """Every space page opens the same way: its name, the one question it answers, the answer
    as a status pill, and the reading rules folded away."""
    rules = "".join(f"<p>{line}</p>" for line in how)
    return (
        f"<div class='sp-top'><div><h1>{_t(title)}</h1><p class='sp-ask'>{_t(question)}</p></div>"
        f"<p class='sp-pill {state}' role='status'>{status(state, verdict)}</p></div>"
        f"<details class='sp-how'><summary>How to read this</summary>{rules}</details>"
    )


def tile(
    title: str,
    shown: str,
    *,
    unit: str = "",
    state: str = "",
    word: str = "",
    fill: float | None = None,
    aim: float | None = None,
    aim_text: str = "",
    mark: float | None = None,
    mark_text: str = "",
    sub: str = "",
) -> str:
    """One number against its target: the number, an optional bar (filled to `fill`, 0–1, never
    drawn past full) with the target as a line at `aim` and a comparison dot at `mark`, the target
    in words, and a status word. No `state` means the number has no target."""
    bar = ""
    if fill is not None or aim is not None or mark is not None:
        clip = lambda v: f"{100 * min(max(v, 0), 1):.1f}%"  # noqa: E731
        bar = (
            "<div class='sp-bar' aria-hidden='true'>"
            + (f"<span style='width:{clip(fill)}'></span>" if fill else "")
            + (f"<i class='aim' style='left:{clip(aim)}'></i>" if aim is not None else "")
            + (f"<b class='was' style='left:{clip(mark)}'></b>" if mark is not None else "")
            + "</div>"
        )
    return (
        f"<figure class='sp-tile {state}'><figcaption>{_t(title)}</figcaption>"
        f"<div class='sp-num'>{_t(shown)}" + (f"<small>{_t(unit)}</small>" if unit else "")
        + f"</div>{bar}"
        + (f"<p>{_t(sub)}</p>" if sub else "")
        + (f"<p>{_t(aim_text)}</p>" if aim_text else "")
        + (f"<p><span class='sp-key' aria-hidden='true'></span>{_t(mark_text)}</p>"
           if mark_text else "")
        + (f"<p class='sp-state'>{status(state, word)}</p>" if state else "")
        + "</figure>"
    )  # fmt: skip


# The shared page layout's headline row (operations monitoring plan step 2; owner, 2026-12-03):
# at most four numbers, each with its target, a comparison and a seven-point sparkline, each
# linking to what is behind it and explained by the metric registry's "?".

HEADLINE_STYLE = """
.hl-row{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin:0 0 22px}
.hl-row:has(>:nth-child(2):last-child){grid-template-columns:repeat(2,minmax(0,1fr))}
.hl-card{margin:0;padding:14px 16px;background:var(--paper);border-radius:var(--radius);
 box-shadow:var(--raised);display:flex;flex-direction:column;gap:5px;min-width:0}
.hl-card figcaption{font-size:12px;letter-spacing:.08em;text-transform:uppercase;
 color:var(--label);font-weight:700;display:flex;align-items:center;gap:2px}
.hl-line{display:flex;align-items:flex-end;justify-content:space-between;gap:10px}
.hl-card .sp-num{color:var(--ink);text-decoration:none;white-space:nowrap}
.hl-card a.sp-num:hover,.hl-card a.sp-num:focus-visible{text-decoration:underline}
.hl-card.few .sp-num,.hl-card.none .sp-num{font-size:20px;color:var(--muted);padding:7px 0}
.hl-spark{flex:none;width:92px;height:30px}
.hl-spark polyline{fill:none;stroke:var(--primary);stroke-width:2.5;stroke-linejoin:round}
.hl-spark circle{fill:var(--accent)}
.hl-card p{margin:0;font-size:13px;color:var(--muted)}
.hl-card p.hl-vs{color:var(--ink);font-weight:600}
.hl-card p.sp-state{margin-top:auto;padding-top:4px;font-size:14px;font-weight:700;
 color:var(--ink);display:flex;align-items:center;gap:7px}
.hl-card.met .sp-state{color:var(--green)}
.hl-card.missed .sp-state,.hl-card.risk .sp-state{color:var(--amber)}
.hl-card.met .sp-bar>span{background:var(--green)}
.hl-card.missed .sp-bar>span,.hl-card.risk .sp-bar>span{background:var(--amber)}
.hl-more{font-size:13px;font-weight:700}
@media(max-width:1250px){.hl-row{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:700px){.hl-row{gap:12px}
 .hl-card{box-shadow:var(--raised-sm);padding:12px}.hl-card .sp-num{font-size:26px}
 .hl-spark{width:64px}}
@media(max-width:420px){.hl-row,.hl-row:has(>:nth-child(2):last-child){grid-template-columns:1fr}}
"""


def spark(values: list[float | None] | None) -> str:
    """Seven small points (or however many), oldest first; nothing when there is no value."""
    found = [(n, v) for n, v in enumerate(values or []) if v is not None]
    if len(found) < 2:
        return ""
    low = min(v for _, v in found)
    high = max(v for _, v in found)
    spread = (high - low) or 1
    width, height = 92, 30
    step = (width - 8) / max(len(values) - 1, 1)
    points = [(4 + step * n, height - 5 - (height - 10) * (v - low) / spread) for n, v in found]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    x, y = points[-1]
    return (
        f"<svg class='hl-spark' viewBox='0 0 {width} {height}' aria-hidden='true'>"
        f"<polyline points='{line}'/><circle cx='{x:.1f}' cy='{y:.1f}' r='3.5'/></svg>"
    )


def compare(now: float | None, before: float | None, words: str, *, kind: str = "share") -> str:
    """The change against an earlier period or release, with an arrow and in words. The arrow
    only says up or down: whether that is good is said by the status word, not by colour."""
    if now is None or before is None:
        return f"No figure for {words} to compare"
    change = now - before
    if kind == "share":
        size = round(100 * abs(change))
        amount = f"{size} pts" if size else "no change"
    elif kind == "usd":
        amount = f"${abs(change):.2f}" if round(abs(change), 2) else "no change"
    elif kind == "seconds":
        amount = f"{abs(change):.1f} s" if round(abs(change), 1) else "no change"
    elif kind == "hours":
        amount = f"{abs(change):.1f} h" if round(abs(change), 1) else "no change"
    else:
        amount = f"{abs(change):g}" if change else "no change"
    if amount == "no change":
        return f"■ no change vs {words}"
    arrow = "▲" if change > 0 else "▼"
    return f"{arrow} {amount} vs {words}"


def stat(
    title: str,
    shown: str,
    *,
    unit: str = "",
    help_html: str = "",
    href: str = "",
    link_text: str = "",
    state: str = "",
    word: str = "",
    target: str = "",
    versus: str = "",
    sparkline: list[float | None] | None = None,
    fill: float | None = None,
    aim: float | None = None,
    sub: str = "",
) -> str:
    """One headline number: its name and "?", the number (a link to what is behind it), a
    sparkline, a bullet bar against the target, the comparison, the target in words and a
    status word. Status colour appears only when the number meets or misses its target."""
    number = f"{_t(shown)}" + (f"<small>{_t(unit)}</small>" if unit else "")
    label = link_text or f"See what is behind {title}"
    shown_html = (
        f"<a class='sp-num' href='{_t(href)}' aria-label='{_t(shown)} {_t(unit)}: {_t(label)}'>"
        f"{number}</a>"
        if href
        else f"<div class='sp-num'>{number}</div>"
    )
    bar = ""
    if fill is not None or aim is not None:
        clip = lambda v: f"{100 * min(max(v, 0), 1):.1f}%"  # noqa: E731
        bar = (
            "<div class='sp-bar' aria-hidden='true'>"
            + (f"<span style='width:{clip(fill)}'></span>" if fill else "")
            + (f"<i class='aim' style='left:{clip(aim)}'></i>" if aim is not None else "")
            + "</div>"
        )
    return (
        f"<figure class='hl-card {state}'><figcaption>{_t(title)}{help_html}</figcaption>"
        f"<div class='hl-line'>{shown_html}{spark(sparkline)}</div>{bar}"
        + (f"<p>{_t(sub)}</p>" if sub else "")
        + (f"<p class='hl-vs'>{_t(versus)}</p>" if versus else "")
        + (f"<p>Target: {_t(target)}</p>" if target else "")
        + (f"<p class='sp-state'>{status(state, word)}</p>" if state else "")
        + "</figure>"
    )


def headline(cards: list[str]) -> str:
    """The headline row: at most four numbers."""
    if len(cards) > 4:
        raise ValueError("a headline row holds at most four numbers")
    return f"<div class='hl-row'>{''.join(cards)}</div>"
