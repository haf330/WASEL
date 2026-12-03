"""Small server-drawn charts for the operations pages (owner, 2026-11-25, ST4).

Plain SVG in the soft UI style (`page_style.py` tokens): no chart library, nothing loaded from
outside, works offline. Every chart is a `<figure>` whose SVG has a title and a description that
says the numbers in words, and every bar, point or cell carries its value as text, so colour is
never the only signal. Red is not used here: it belongs to "needs you" alone; a part that means
"needs you" passes `tone="needs"` and is still named in words.
"""

from html import escape

W = 460  # drawing width, close to a card's width so text stays readable
TONES = {
    "primary": "var(--primary)",
    "accent": "var(--accent)",
    "green": "var(--green)",
    "amber": "var(--amber)",
    "muted": "var(--edge)",
    "needs": "var(--red)",
}
SERIES = ("primary", "accent", "green", "amber", "muted")
_count = [0]


def _t(value) -> str:
    return escape(str(value), quote=True)


def _id(prefix: str) -> str:
    _count[0] += 1
    return f"{prefix}-{_count[0]}"


def _figure(
    title: str, words: str, svg_body: str, height: int, *, note: str = "", width: int = W
) -> str:
    ident = _id("chart")
    return (
        f"<figure class='chart'><figcaption id='{ident}-t'>{_t(title)}</figcaption>"
        f"<svg viewBox='0 0 {width} {height}' role='img' aria-labelledby='{ident}-t {ident}-d' "
        f"preserveAspectRatio='xMidYMid meet'><title>{_t(title)}</title>"
        f"<desc id='{ident}-d'>{_t(words)}</desc>{svg_body}</svg>"
        + (f"<p class='chart-note'>{_t(note)}</p>" if note else "")
        + "</figure>"
    )


def empty(title: str, why: str) -> str:
    return (
        f"<figure class='chart chart-empty'><figcaption>{_t(title)}</figcaption>"
        f"<p>{_t(why)}</p></figure>"
    )


def bars(
    title: str,
    points: list[tuple[str, float, str]],
    *,
    tone="primary",
    note="",
    limit: tuple[float, str] | None = None,
) -> str:
    """Vertical bars: `(label, value, shown value)` in order (time buckets, versions). `limit`
    draws a dashed line at a value with its words (a spending limit)."""
    if not any(v for _, v, _ in points):
        return empty(title, "None in this period.")
    height, base, top, left = 220, 180, 22, 8
    top_value = max([v for _, v, _ in points] + ([limit[0]] if limit else [])) or 1
    step = (W - 2 * left) / len(points)
    width = min(56, step * 0.62)
    peak = max(v for _, v, _ in points)
    label_every = max(1, -(-len(points) // 7))  # at most 7 labels, so dates never overlap
    body = [f"<line x1='{left}' y1='{base}' x2='{W - left}' y2='{base}' class='axis'/>"]
    if limit:
        y = base - (base - top) * (limit[0] / top_value)
        body.append(
            f"<line x1='{left}' y1='{y:.1f}' x2='{W - left}' y2='{y:.1f}' stroke='var(--amber)' "
            f"stroke-width='2' stroke-dasharray='6 4'/><text x='{W - left}' y='{y - 6:.1f}' "
            f"class='lab' style='text-anchor:end;fill:var(--amber)'>{_t(limit[1])}</text>"
        )
    for n, (label, value, shown) in enumerate(points):
        x = left + step * n + (step - width) / 2
        h = (base - top) * (value / top_value)
        body.append(
            f"<rect x='{x:.1f}' y='{base - h:.1f}' width='{width:.1f}' height='{max(h, 0):.1f}' "
            f"rx='5' fill='{TONES[tone]}'><title>{_t(label)}: {_t(shown)}</title></rect>"
        )
        if value and (len(points) <= 12 or value == peak):  # many bars: only the highest
            body.append(
                f"<text x='{x + width / 2:.1f}' y='{base - h - 6:.1f}' class='val'>"
                f"{_t(shown)}</text>"
            )
        if n % label_every == 0:
            first = n == 0 and len(points) > 7  # keeps the first date inside the box
            body.append(
                f"<text x='{(x if first else x + width / 2):.1f}' y='{base + 18}' class='lab'"
                + (" style='text-anchor:start'" if first else "")
                + f">{_t(label)}</text>"
            )
    words = "; ".join(f"{label}: {shown}" for label, _, shown in points)
    words += f"; {limit[1]}" if limit else ""
    return _figure(title, words, "".join(body), height, note=note)


def line(
    title: str,
    points: list[tuple[str, float, str]],
    *,
    top: float | None = None,
    tone="primary",
    note="",
) -> str:
    """A line with a dot and value per point; `top` fixes the scale (100 for percentages)."""
    if not points:
        return empty(title, "Nothing in this period.")
    height, base, ceiling, left = 220, 180, 28, 24
    top_value = top or max(v for _, v, _ in points) or 1
    step = (W - 2 * left) / max(len(points) - 1, 1)
    coords = [
        (left + step * n if len(points) > 1 else W / 2, base - (base - ceiling) * (v / top_value))
        for n, (_, v, _) in enumerate(points)
    ]
    body = [f"<line x1='{left}' y1='{base}' x2='{W - left}' y2='{base}' class='axis'/>"]
    if top:
        y = ceiling
        body.append(f"<line x1='{left}' y1='{y}' x2='{W - left}' y2='{y}' class='grid'/>")
    body.append(
        "<polyline fill='none' stroke-width='3' stroke-linejoin='round' "
        f"stroke='{TONES[tone]}' points='" + " ".join(f"{x:.1f},{y:.1f}" for x, y in coords) + "'/>"
    )
    label_every = max(1, -(-len(points) // 6))
    for n, ((label, _, shown), (x, y)) in enumerate(zip(points, coords, strict=True)):
        body.append(
            f"<circle cx='{x:.1f}' cy='{y:.1f}' r='6' fill='var(--paper)' stroke-width='3' "
            f"stroke='{TONES[tone]}'><title>{_t(label)}: {_t(shown)}</title></circle>"
            f"<text x='{x:.1f}' y='{y - 12:.1f}' class='val'>{_t(shown)}</text>"
        )
        if n % label_every == 0 or n == len(points) - 1:
            body.append(f"<text x='{x:.1f}' y='{base + 18}' class='lab'>{_t(label)}</text>")
    words = "; ".join(f"{label}: {shown}" for label, _, shown in points)
    return _figure(title, words, "".join(body), height, note=note)


def hbars(title: str, rows: list[tuple[str, float, str]], *, tone="primary", note="") -> str:
    """Horizontal bars, largest first as given: `(label, value, shown value)`."""
    if not rows:
        return empty(title, "Nothing in this period.")
    row_h, left, right = 34, 150, 64
    height = row_h * len(rows) + 10
    top_value = max(v for _, v, _ in rows) or 1
    body = []
    for n, (label, value, shown) in enumerate(rows):
        y = 6 + row_h * n
        w = (W - left - right) * (value / top_value)
        body.append(
            f"<text x='{left - 10}' y='{y + 19}' class='name'>{_t(_short(label, 22))}"
            f"<title>{_t(label)}</title></text>"
            f"<rect x='{left}' y='{y + 5}' width='{W - left - right}' height='20' rx='10' "
            "class='track'/>"
            f"<rect x='{left}' y='{y + 5}' width='{max(w, 4 if value else 0):.1f}' height='20' "
            f"rx='10' fill='{TONES[tone]}'/>"
            f"<text x='{W - right + 8}' y='{y + 20}' class='num'>{_t(shown)}</text>"
        )
    words = "; ".join(f"{label}: {shown}" for label, _, shown in rows)
    return _figure(title, words, "".join(body), height, note=note)


def stacked(
    title: str,
    rows: list[tuple[str, dict[str, float]]],
    parts: list[tuple[str, str]],
    *,
    note="",
) -> str:
    """Horizontal stacked bars: each row `(label, {part: count})`; `parts` is `(name, tone)` in
    legend order. Counts are written in each piece that is wide enough and in the legend."""
    rows = [(label, counts) for label, counts in rows if sum(counts.values())]
    if not rows:
        return empty(title, "Nothing in this period.")
    row_h, left, right = 36, 130, 40
    legend, x, y = [], 8, 18
    totals = {name: sum(counts.get(name, 0) for _, counts in rows) for name, _ in parts}
    for name, tone in parts:
        if not totals[name]:
            continue
        shown = f"{name} ({_num(totals[name])})"
        width = 30 + 7.2 * len(shown)
        if x + width > W and x > 8:
            x, y = 8, y + 22
        legend.append(
            f"<rect x='{x}' y='{y - 12}' width='14' height='14' rx='4' fill='{TONES[tone]}'/>"
            f"<text x='{x + 20}' y='{y}' class='legend'>{_t(shown)}</text>"
        )
        x += width
    legend_h = y + 12
    height = legend_h + row_h * len(rows) + 8
    widest = max(sum(c.values()) for _, c in rows) or 1
    body = legend
    for n, (label, counts) in enumerate(rows):
        y = legend_h + row_h * n
        body.append(
            f"<text x='{left - 10}' y='{y + 21}' class='name'>{_t(_short(label, 22))}</text>"
        )
        offset = left
        for name, tone in parts:
            value = counts.get(name, 0)
            if not value:
                continue
            w = (W - left - right) * value / widest
            body.append(
                f"<rect x='{offset:.1f}' y='{y + 6}' width='{w:.1f}' height='22' "
                f"fill='{TONES[tone]}'><title>{_t(label)}, {_t(name)}: {_t(value)}</title></rect>"
            )
            if w > 22 and tone not in ("accent", "muted"):  # white text only where it reads
                body.append(
                    f"<text x='{offset + w / 2:.1f}' y='{y + 22}' class='in'>{_t(value)}</text>"
                )
            offset += w
        body.append(
            f"<text x='{offset + 8:.1f}' y='{y + 22}' class='num'>{_t(sum(counts.values()))}</text>"
        )
    words = "; ".join(
        f"{label}: " + ", ".join(f"{k} {v}" for k, v in counts.items() if v)
        for label, counts in rows
    )
    return _figure(title, words, "".join(body), height, note=note)


def donut(title: str, parts: list[tuple[str, float, str]], *, center: str = "", note="") -> str:
    """Shares of a whole: `(name, count, tone)`, named with count and share beside the ring."""
    parts = [p for p in parts if p[1]]
    total = sum(p[1] for p in parts)
    if not total:
        return empty(title, "Nothing in this period.")
    import math

    cx, cy, r, ring = 78, 100, 62, 22
    height = max(220, 34 * len(parts) + 30)
    body = [f"<circle cx='{cx}' cy='{cy}' r='{r}' fill='none' stroke-width='{ring}' class='ring'/>"]
    angle = -math.pi / 2
    for name, count, tone in parts:
        share = count / total
        end = angle + 2 * math.pi * share
        if share >= 0.999:
            body.append(
                f"<circle cx='{cx}' cy='{cy}' r='{r}' fill='none' stroke-width='{ring}' "
                f"stroke='{TONES[tone]}'/>"
            )
        else:
            x1, y1 = cx + r * math.cos(angle), cy + r * math.sin(angle)
            x2, y2 = cx + r * math.cos(end), cy + r * math.sin(end)
            large = 1 if share > 0.5 else 0
            body.append(
                f"<path d='M{x1:.1f},{y1:.1f} A{r},{r} 0 {large} 1 {x2:.1f},{y2:.1f}' fill='none' "
                f"stroke-width='{ring}' stroke='{TONES[tone]}'><title>{_t(name)}: {_t(count)}"
                "</title></path>"
            )
        angle = end
    if center:
        body.append(f"<text x='{cx}' y='{cy + 8}' class='big'>{_t(center)}</text>")
    for n, (name, count, tone) in enumerate(parts):
        y = 30 + 34 * n
        body.append(
            f"<rect x='160' y='{y - 13}' width='16' height='16' rx='5' fill='{TONES[tone]}'/>"
            f"<text x='183' y='{y}' class='legend'>{_t(name)}: {_t(_num(count))} "
            f"({round(100 * count / total)}%)</text>"
        )
    words = "; ".join(f"{name}: {_num(count)} of {_num(total)}" for name, count, _ in parts)
    return _figure(title, words, "".join(body), height, note=note)


def grid(
    title: str,
    rows: list[str],
    columns: list[str],
    cells: dict[tuple[str, str], bool | None],
    *,
    note="",
) -> str:
    """Pass/fail cells: a tick on green for a pass, a cross on amber for a fail, blank when the
    story was not played in that version."""
    if not rows or not columns:
        return empty(title, "Nothing in this period.")
    left, cell, head = 250, 46, 36
    width = left + cell * len(columns) + 10
    height = head + 26 * len(rows) + 6
    body = []
    for c, column in enumerate(columns):
        x = left + cell * c + cell / 2
        body.append(f"<text x='{x}' y='24' class='colhead'>{_t(column)}</text>")
    for r, row in enumerate(rows):
        y = head + 26 * r
        body.append(f"<text x='{left - 10}' y='{y + 17}' class='name'>{_t(_short(row, 34))}</text>")
        for c, column in enumerate(columns):
            value = cells.get((row, column))
            x = left + cell * c + 6
            if value is None:
                body.append(
                    f"<rect x='{x}' y='{y + 2}' width='{cell - 12}' height='20' rx='6' "
                    "class='track'/>"
                )
                continue
            tone, mark, word = ("green", "✓", "passes") if value else ("amber", "✗", "fails")
            body.append(
                f"<rect x='{x}' y='{y + 2}' width='{cell - 12}' height='20' rx='6' "
                f"fill='{TONES[tone]}'><title>{_t(row)}, {_t(column)}: {word}</title></rect>"
                f"<text x='{x + (cell - 12) / 2}' y='{y + 17}' class='mark'>{mark}</text>"
            )
    words = "; ".join(
        f"{row}: "
        + ", ".join(
            f"{column} {'passes' if cells[(row, column)] else 'fails'}"
            for column in columns
            if cells.get((row, column)) is not None
        )
        for row in rows
    )
    ident = _id("chart")
    return (
        f"<figure class='chart chart-wide'><figcaption id='{ident}-t'>{_t(title)}</figcaption>"
        f"<svg viewBox='0 0 {width} {height}' role='img' aria-labelledby='{ident}-t {ident}-d' "
        f"style='max-width:{width}px'>"
        f"<title>{_t(title)}</title><desc id='{ident}-d'>{_t(words)}</desc>{''.join(body)}</svg>"
        + (f"<p class='chart-note'>{_t(note)}</p>" if note else "")
        + "</figure>"
    )


# Space pages (EV19, owner, 2026-11-25): gauges, timelines and strips. Each says its numbers in
# words; a number that is not measured yet is drawn as an empty track and says so.

NOT_MEASURED = "not measured yet"


def _card(title: str, words: str, body: str, width: int, height: int, *, note="", cls="") -> str:
    ident = _id("chart")
    return (
        f"<figure class='chart {cls}'><figcaption id='{ident}-t'>{_t(title)}</figcaption>"
        f"<svg viewBox='0 0 {width} {height}' role='img' aria-labelledby='{ident}-t {ident}-d'>"
        f"<title>{_t(title)}</title><desc id='{ident}-d'>{_t(words)}</desc>{body}</svg>"
        + (f"<p class='chart-note'>{_t(note)}</p>" if note else "")
        + "</figure>"
    )


def _arc(cx, cy, r, start, end) -> str:
    """An SVG arc path from angle `start` to `end` (radians, clockwise, 0 = 3 o'clock)."""
    import math

    x1, y1 = cx + r * math.cos(start), cy + r * math.sin(start)
    x2, y2 = cx + r * math.cos(end), cy + r * math.sin(end)
    large = 1 if end - start > math.pi else 0
    return f"M{x1:.1f},{y1:.1f} A{r},{r} 0 {large} 1 {x2:.1f},{y2:.1f}"


def ring(
    title: str,
    share: float | None,
    shown: str,
    caption: str,
    *,
    tone="green",
    inside: str = "",
    mark: float | None = None,
    mark_label: str = "",
    note="",
) -> str:
    """A ring gauge filled to `share` (0–1): the value and `inside` in the middle, `caption`
    under the ring. `mark` puts a small
    dot at another share (production beside the version in testing). `share=None` is an empty
    ring that says why."""
    import math

    cx, cy, r, width = 100, 82, 60, 16
    body = [
        f"<circle cx='{cx}' cy='{cy}' r='{r}' fill='none' stroke-width='{width}' class='ring'/>"
    ]
    if share is not None and share > 0:
        part = min(share, 1)
        if part >= 0.999:
            body.append(
                f"<circle cx='{cx}' cy='{cy}' r='{r}' fill='none' stroke-width='{width}' "
                f"stroke='{TONES[tone]}'/>"
            )
        else:
            start = -math.pi / 2
            body.append(
                f"<path d='{_arc(cx, cy, r, start, start + 2 * math.pi * part)}' fill='none' "
                f"stroke-width='{width}' stroke-linecap='round' stroke='{TONES[tone]}'/>"
            )
    if mark is not None:
        angle = -math.pi / 2 + 2 * math.pi * min(max(mark, 0), 1)
        x, y = cx + r * math.cos(angle), cy + r * math.sin(angle)
        body.append(
            f"<circle cx='{x:.1f}' cy='{y:.1f}' r='9' fill='var(--paper)' stroke='var(--accent)' "
            f"stroke-width='4'><title>{_t(mark_label)}</title></circle>"
        )
    big = "gauge-big" if share is not None else "gauge-none"
    body.append(f"<text x='{cx}' y='{cy + (4 if inside else 9)}' class='{big}'>{_t(shown)}</text>")
    if inside:
        body.append(f"<text x='{cx}' y='{cy + 24}' class='gauge-sub'>{_t(inside)}</text>")
    body.append(f"<text x='{cx}' y='{cy + r + 32}' class='gauge-cap'>{_t(caption)}</text>")
    words = " ".join(w for w in (shown, inside, caption) if w)
    words += f"; {mark_label}" if mark_label else ""
    return _card(title, words, "".join(body), 200, 186, note=note, cls="gauge")


def dial(
    title: str,
    value: float | None,
    shown: str,
    *,
    top: float,
    target: float | None = None,
    higher_is_better: bool = True,
    mark: float | None = None,
    mark_label: str = "",
    caption: str = "",
    note: str = "",
) -> str:
    """A half-circle dial from 0 to `top`. With a `target`, the good side of it is a green zone
    and the needle's tone says whether the value is in it. `mark` is a comparison tick (the
    previous release). `value=None` draws no needle and says why in `shown`."""
    import math

    cx, cy, r, width = 110, 100, 78, 18
    body = [f"<path d='{_arc(cx, cy, r, math.pi, 2 * math.pi)}' fill='none' "
            f"stroke-width='{width}' class='ring'/>"]  # fmt: skip

    def angle(v: float) -> float:
        return math.pi + math.pi * min(max(v / top, 0), 1) if top else math.pi

    good = None
    if target is not None:
        a, b = (angle(target), 2 * math.pi) if higher_is_better else (math.pi, angle(target))
        if b - a > 0.01:
            body.append(
                f"<path d='{_arc(cx, cy, r, a, b)}' fill='none' stroke-width='{width}' "
                "stroke='var(--green)' opacity='.35'/>"
            )
        t = angle(target)
        body.append(
            f"<line x1='{cx + (r - 14) * math.cos(t):.1f}' y1='{cy + (r - 14) * math.sin(t):.1f}' "
            f"x2='{cx + (r + 14) * math.cos(t):.1f}' y2='{cy + (r + 14) * math.sin(t):.1f}' "
            "stroke='var(--green)' stroke-width='3'/>"
        )
        if value is not None:
            good = value >= target if higher_is_better else value <= target
    if mark is not None:
        m = angle(mark)
        body.append(
            f"<circle cx='{cx + r * math.cos(m):.1f}' cy='{cy + r * math.sin(m):.1f}' r='7' "
            "fill='var(--paper)' stroke='var(--accent)' stroke-width='3'>"
            f"<title>{_t(mark_label)}</title></circle>"
        )
    if value is not None:
        a = angle(value)
        tone = "var(--ink)" if good is None else ("var(--green)" if good else "var(--amber)")
        body.append(
            f"<line x1='{cx}' y1='{cy}' x2='{cx + (r - 6) * math.cos(a):.1f}' "
            f"y2='{cy + (r - 6) * math.sin(a):.1f}' stroke='{tone}' stroke-width='5' "
            f"stroke-linecap='round'/><circle cx='{cx}' cy='{cy}' r='8' fill='{tone}'/>"
        )
    big = "gauge-big" if value is not None else "gauge-none"
    body.append(f"<text x='{cx}' y='{cy + 34}' class='{big}'>{_t(shown)}</text>")
    if caption:
        body.append(f"<text x='{cx}' y='{cy + 54}' class='gauge-sub'>{_t(caption)}</text>")
    state = "" if good is None else (" (in the target zone)" if good else " (outside the target)")
    words = f"{shown}{state}" + (f"; {caption}" if caption else "")
    words += f"; {mark_label}" if mark_label else ""
    return _card(title, words, "".join(body), 220, 164, note=note, cls="gauge")


def timeline(title: str, points: list[tuple[str, str, str]], *, note="") -> str:
    """Releases along a line, oldest first: `(label, date, kind)`; kind is "release",
    "production" (the live one, orange) or "testing" (a hollow dot, not released)."""
    if not points:
        return empty(title, "No release yet.")
    height, y, left = 120, 52, 30
    step = (W - 2 * left) / max(len(points) - 1, 1)
    body = [f"<line x1='{left}' y1='{y}' x2='{W - left}' y2='{y}' stroke-width='6' "
            "stroke-linecap='round' class='track-line'/>"]  # fmt: skip
    for n, (label, when, kind) in enumerate(points):
        x = left + step * n if len(points) > 1 else W / 2
        if kind == "testing":
            dot = f"<circle cx='{x:.1f}' cy='{y}' r='11' fill='var(--paper)' stroke='var(--primary)' stroke-width='3' stroke-dasharray='4 3'/>"  # noqa: E501
        elif kind == "production":
            dot = f"<circle cx='{x:.1f}' cy='{y}' r='14' fill='var(--accent)'/><circle cx='{x:.1f}' cy='{y}' r='5' fill='var(--paper)'/>"  # noqa: E501
        else:
            dot = f"<circle cx='{x:.1f}' cy='{y}' r='10' fill='var(--primary)'/>"
        word = {"production": "in production", "testing": "in testing"}.get(kind, "")
        body.append(
            dot + f"<text x='{x:.1f}' y='{y - 22}' class='val'>{_t(label)}</text>"
            f"<text x='{x:.1f}' y='{y + 32}' class='lab'>{_t(when)}</text>"
            + (f"<text x='{x:.1f}' y='{y + 50}' class='lab tl-word'>{word}</text>" if word else "")
        )
    words = "; ".join(f"{label} {when} {kind}" for label, when, kind in points)
    return _figure(title, words, "".join(body), height, note=note)


def matrix(
    title: str,
    rows: list[str],
    columns: list[str],
    counts: dict[tuple[str, str], int],
    match: dict[str, str],
    *,
    note="",
) -> str:
    """Expected (rows) against actual (columns): a count per cell, green where they match,
    amber where they differ, a pressed-in blank for none."""
    if not any(counts.values()):
        return empty(title, "No tries for this version yet.")
    left, cell, head = 214, 72, 52
    width = left + cell * len(columns) + 8
    height = head + 40 * len(rows) + 6
    body = []
    for c, column in enumerate(columns):
        x = left + cell * c + cell / 2
        for k, part in enumerate(_wrap(column, 12)[:3]):
            body.append(f"<text x='{x}' y='{14 + 13 * k}' class='colhead'>{_t(part)}</text>")
    for r, row in enumerate(rows):
        y = head + 40 * r
        body.append(f"<text x='{left - 10}' y='{y + 23}' class='name'>{_t(row)}</text>")
        for c, column in enumerate(columns):
            n = counts.get((row, column), 0)
            x = left + cell * c + 5
            if not n:
                body.append(
                    f"<rect x='{x}' y='{y + 3}' width='{cell - 10}' height='32' rx='9' "
                    "class='track'/>"
                )
                continue
            tone = "green" if match.get(row) == column else "amber"
            body.append(
                f"<rect x='{x}' y='{y + 3}' width='{cell - 10}' height='32' rx='9' "
                f"fill='{TONES[tone]}'><title>expected {_t(row)}, got {_t(column)}: {n}</title>"
                f"</rect><text x='{x + (cell - 10) / 2}' y='{y + 24}' class='mark'>{n}</text>"
            )
    words = "; ".join(
        f"expected {row}, got {column}: {n}" for (row, column), n in counts.items() if n
    )
    ident = _id("chart")
    return (
        f"<figure class='chart chart-wide'><figcaption id='{ident}-t'>{_t(title)}</figcaption>"
        f"<svg viewBox='0 0 {width} {height}' role='img' aria-labelledby='{ident}-t {ident}-d' "
        f"style='max-width:{width}px'><title>{_t(title)}</title><desc id='{ident}-d'>{_t(words)}"
        f"</desc>{''.join(body)}</svg>"
        + (f"<p class='chart-note'>{_t(note)}</p>" if note else "")
        + "</figure>"
    )


def lanes(
    title: str,
    rows: list[tuple[str, float, float | None, float, str, str]],
    ticks: list[tuple[float, str]],
    *,
    note="",
) -> str:
    """A case timeline: each row `(label, start, report, end, tone, ending)` on a 0–1 scale,
    with a diamond where the first report went out and a round end when the case closed."""
    if not rows:
        return empty(title, "No cases in this period.")
    left, right, row_h, head = 110, 16, 28, 22
    span = W - left - right
    height = head + row_h * len(rows) + 8
    body = []
    for at, label in ticks:
        x = left + span * at
        body.append(
            f"<line x1='{x:.1f}' y1='{head - 6}' x2='{x:.1f}' y2='{height - 4}' class='grid'/>"
            f"<text x='{x:.1f}' y='{head - 10}' class='lab'>{_t(label)}</text>"
        )
    for n, (label, start, report, end, tone, ending) in enumerate(rows):
        y = head + row_h * n
        x1, x2 = left + span * start, left + span * max(end, start + 0.006)
        body.append(
            f"<text x='{left - 8}' y='{y + 17}' class='name'>{_t(_short(label, 14))}</text>"
            f"<rect x='{x1:.1f}' y='{y + 6}' width='{x2 - x1:.1f}' height='14' rx='7' "
            f"fill='{TONES[tone]}'><title>{_t(label)}: {_t(ending)}</title></rect>"
        )
        if report is not None:
            xr = left + span * report
            body.append(
                f"<rect x='{xr - 6:.1f}' y='{y + 7:.1f}' width='12' height='12' "
                f"transform='rotate(45 {xr:.1f} {y + 13})' fill='var(--paper)' "
                "stroke='var(--ink)' stroke-width='2'><title>first report</title></rect>"
            )
    words = "; ".join(f"{label}: {ending}" for label, _, _, _, _, ending in rows)
    return _figure(title, words, "".join(body), height, note=note)


def spark(title: str, values: list[float] | None, shown: str, *, note="") -> str:
    """A small line of daily counts, its latest value beside it; None says not measured."""
    width, height = 220, 70
    if values is None:
        body = (
            f"<line x1='8' y1='{height - 22}' x2='{width - 8}' y2='{height - 22}' "
            "stroke-width='6' stroke-linecap='round' class='track-line'/>"
            f"<text x='{width / 2}' y='{height - 34}' class='gauge-none'>{_t(shown)}</text>"
        )
        return _card(title, shown, body, width, height, note=note, cls="spark")
    top = max(values) or 1
    step = (width - 70) / max(len(values) - 1, 1)
    coords = [(8 + step * n, height - 12 - (height - 30) * v / top) for n, v in enumerate(values)]
    line_ = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    last = coords[-1]
    body = (
        f"<polyline points='{line_}' fill='none' stroke='var(--primary)' stroke-width='3' "
        "stroke-linejoin='round'/>"
        f"<circle cx='{last[0]:.1f}' cy='{last[1]:.1f}' r='5' fill='var(--accent)'/>"
        f"<text x='{width - 8}' y='{height / 2 + 8}' class='spark-num'>{_t(shown)}</text>"
    )
    words = f"{shown}; by day: " + ", ".join(_num(v) for v in values)
    return _card(title, words, body, width, height, note=note, cls="spark")


def band(
    title: str,
    points: list[tuple[str, float | None]],
    low: float | None,
    high: float | None,
    *,
    unit="s",
    note="",
) -> str:
    """A line of values (gaps where None) over a shaded normal band from `low` to `high`."""
    values = [v for _, v in points if v is not None]
    if not values:
        return empty(title, "No replies in this period.")
    height, base, ceiling, left = 220, 180, 24, 30
    top = max(values + [high or 0]) * 1.15 or 1
    step = (W - 2 * left) / max(len(points) - 1, 1)

    def y(v: float) -> float:
        return base - (base - ceiling) * v / top

    body = [f"<line x1='{left}' y1='{base}' x2='{W - left}' y2='{base}' class='axis'/>"]
    if low is not None and high is not None:
        body.append(
            f"<rect x='{left}' y='{y(high):.1f}' width='{W - 2 * left}' "
            f"height='{max(y(low) - y(high), 2):.1f}' rx='6' fill='var(--green)' opacity='.16'/>"
            f"<text x='{left + 6}' y='{ceiling - 8}' class='lab' style='text-anchor:start'>"
            f"Green band: 7-day normal, {low:.1f}–{high:.1f} {unit}</text>"
        )
    path, words = [], []
    for n, (label, v) in enumerate(points):
        if v is None:
            continue
        x = left + step * n
        path.append(f"{x:.1f},{y(v):.1f}")
        outside = high is not None and v > high
        body.append(
            f"<circle cx='{x:.1f}' cy='{y(v):.1f}' r='{5 if outside else 3.5}' "
            f"fill='{'var(--amber)' if outside else 'var(--primary)'}'>"
            f"<title>{_t(label)}: {v:.1f} {unit}</title></circle>"
        )
        words.append(f"{label}: {v:.1f} {unit}" + (" (above normal)" if outside else ""))
    body.insert(
        1 if low is None else 2,
        f"<polyline points='{' '.join(path)}' fill='none' stroke='var(--primary)' "
        "stroke-width='2.5' stroke-linejoin='round'/>",
    )
    label_every = max(1, -(-len(points) // 6))
    for n, (label, _) in enumerate(points):
        if n % label_every == 0:
            body.append(
                f"<text x='{left + step * n:.1f}' y='{base + 18}' class='lab'>{_t(label)}</text>"
            )  # noqa: E501
    return _figure(title, "; ".join(words), "".join(body), height, note=note)


def strips(
    title: str, rows: list[tuple[str, list[float | None], str]], labels: list[str], *, note=""
) -> str:
    """One strip per provider: a cell per hour, green when every call worked, amber when some
    failed, a pressed-in blank with no calls; the summary in words at the end."""
    if not rows:
        return empty(title, "No model calls in this period.")
    left, right, row_h = 120, 120, 34
    cells = len(labels)
    cell = (W - left - right) / max(cells, 1)
    height = row_h * len(rows) + 26
    body = []
    for n, (name, shares, summary) in enumerate(rows):
        y = 4 + row_h * n
        body.append(
            f"<text x='{left - 10}' y='{y + 18}' class='name'>{_t(_short(name, 16))}</text>"
        )
        for c, share in enumerate(shares):
            x = left + cell * c
            if share is None:
                cls, fill = " class='track'", ""
            else:
                cls, fill = "", f" fill='{TONES['green' if share == 0 else 'amber']}'"
            tip = "no calls" if share is None else f"{round(100 * share)}% failed"
            body.append(
                f"<rect x='{x + 1:.1f}' y='{y + 4}' width='{max(cell - 2, 1):.1f}' height='20' "
                f"rx='3'{cls}{fill}><title>{_t(name)} {_t(labels[c])}: {tip}</title></rect>"
            )
        body.append(f"<text x='{W - right + 8}' y='{y + 18}' class='legend'>{_t(summary)}</text>")
    body.append(
        f"<text x='{left}' y='{height - 4}' class='lab' style='text-anchor:start'>"
        f"{_t(labels[0])}</text><text x='{W - right}' y='{height - 4}' class='lab' "
        f"style='text-anchor:end'>{_t(labels[-1])}</text>"
    )
    words = "; ".join(f"{name}: {summary}" for name, _, summary in rows)
    return _figure(title, words, "".join(body), height, note=note)


def meter(title: str, share: float | None, target: float, *, shown: str, note="") -> str:
    """A trust meter: a pressed-in track with the target line; filled to `share` when known."""
    width, height, left, right = W, 92, 16, 16
    span = width - left - right
    body = [f"<rect x='{left}' y='30' width='{span}' height='22' rx='11' class='track'/>"]
    if share is not None:
        tone = "green" if share >= target else "amber"
        body.append(
            f"<rect x='{left}' y='30' width='{span * min(share, 1):.1f}' height='22' rx='11' "
            f"fill='{TONES[tone]}'/>"
        )
    x = left + span * target
    body.append(
        f"<line x1='{x:.1f}' y1='22' x2='{x:.1f}' y2='60' stroke='var(--green)' stroke-width='3'/>"
        f"<text x='{x:.1f}' y='76' class='lab'>trusted from {round(100 * target)}%</text>"
        f"<text x='{left}' y='18' class='{'num' if share is not None else 'gauge-none'}' "
        f"style='text-anchor:start'>{_t(shown)}</text>"
    )
    return _card(title, f"{shown}; trusted from {round(100 * target)}%", "".join(body), width,
                 height, note=note)  # fmt: skip


def _wrap(text: str, n: int) -> list[str]:
    lines, line_ = [], ""
    for word in text.split():
        if line_ and len(line_) + 1 + len(word) > n:
            lines.append(line_)
            line_ = word
        else:
            line_ = f"{line_} {word}".strip()
    return lines + ([line_] if line_ else [])


def _short(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def _num(value) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


STYLE = """
.charts{display:grid;grid-template-columns:repeat(auto-fill,minmax(420px,1fr));gap:18px}
.chart{margin:0;padding:16px 18px;background:var(--paper);border-radius:var(--radius);
 box-shadow:var(--raised)}
.chart-wide{grid-column:1/-1;overflow-x:auto}
.chart figcaption{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--label);
 font-weight:700;margin-bottom:8px}
.chart svg{width:100%;height:auto;display:block}
.chart-wide svg{min-width:0}
.chart-empty p,.chart-note{color:var(--muted);font-size:14px;margin:6px 0 0}
.chart .axis{stroke:var(--edge);stroke-width:1}
.chart .grid{stroke:var(--lo);stroke-width:1;stroke-dasharray:4 4}
.chart .track,.chart .ring{fill:var(--lo);stroke:var(--lo);opacity:.55}
.chart .ring{fill:none}
.chart text{font-family:inherit;fill:var(--ink)}
.chart .val{font-size:13px;font-weight:700;text-anchor:middle}
.chart .lab,.chart .colhead{font-size:12px;fill:var(--muted);text-anchor:middle}
.chart .name{font-size:13px;text-anchor:end}
.chart .num{font-size:13px;font-weight:700}
.chart .legend{font-size:13px}
.chart .in{font-size:12px;font-weight:700;fill:#fff;text-anchor:middle}
.chart .mark{font-size:14px;font-weight:800;fill:#fff;text-anchor:middle}
.chart .big{font-size:26px;font-weight:800;text-anchor:middle}
.range{display:inline-flex;gap:6px;padding:5px;border-radius:999px;box-shadow:var(--inset);
 margin:6px 0 18px}
.range a{padding:7px 16px;border-radius:999px;text-decoration:none;color:var(--primary);
 font-weight:700;box-shadow:var(--raised-sm);border:1px solid var(--edge)}
.range a[aria-current='page']{box-shadow:var(--inset);color:var(--accent-ink)}
.stat-group{margin:0 0 30px}
.stat-group>h2{margin:0 0 4px}
.stat-group>p{margin:0 0 12px;color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;
 margin:0 0 16px}
.kpi{padding:14px 16px;background:var(--paper);border-radius:14px;box-shadow:var(--raised-sm)}
.kpi strong{display:block;font-size:28px;font-variant-numeric:tabular-nums}
.kpi span{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--label)}
.gauges{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:18px;
 margin:0 0 18px}
.gauge svg{max-width:240px;margin:0 auto}
.chart .gauge-big{font-size:26px;font-weight:800;text-anchor:middle;
 font-variant-numeric:tabular-nums}
.chart .gauge-none{font-size:14px;font-weight:700;text-anchor:middle;fill:var(--muted)}
.chart .gauge-sub{font-size:12px;text-anchor:middle;fill:var(--muted)}
.chart .gauge-cap{font-size:13px;font-weight:700;text-anchor:middle;fill:var(--muted)}
.chart .track-line{stroke:var(--lo)}
.chart .tl-word{font-weight:700;fill:var(--accent-ink)}
.chart .spark-num{font-size:20px;font-weight:800;text-anchor:end}
.sparks{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:18px}
.spark svg{max-width:260px}
@media (prefers-reduced-motion:no-preference){
 .gauge path,.gauge circle{transition:stroke-dasharray .6s ease}}
@media (max-width:700px){.charts{grid-template-columns:1fr}.chart{box-shadow:var(--raised-sm)}
 .gauges{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.chart{padding:12px}}
"""


# The shared page layout (operations monitoring plan step 2; owner, 2026-12-03): trends with a
# dashed target, a faint previous period and release markers; a case flow; paired bars.


def _legend(items: list[tuple[str, str]]) -> str:
    """HTML legend: `(words, css class)`; the swatch repeats the line's look, the words say it."""
    return (
        "<ul class='chart-key'>"
        + "".join(f"<li><i class='{cls}' aria-hidden='true'></i>{_t(w)}</li>" for w, cls in items)
        + "</ul>"
    )


def trend(
    title: str,
    labels: list[str],
    series: list[tuple[str, str, list[float | None]]],
    *,
    shown=None,
    top: float | None = None,
    target: tuple[float, str] | None = None,
    previous: tuple[list[float | None], str] | None = None,
    markers: list[tuple[float, str]] = (),
    band: tuple[float, float, str] | None = None,
    note: str = "",
) -> str:
    """Time along the bottom; one line per series `(name, tone, values)`, None where there is no
    value. `target` draws a dashed line with its words, `previous` a faint line of the period
    before, `markers` a dotted upright line at a position (index into labels) with its words,
    `band` a shaded strip `(low, high, words)` such as a release's score and its allowance."""
    say = shown or (lambda v: _num(round(v, 2)))
    values = [v for _, _, vs in series for v in vs if v is not None]
    if not values:
        return empty(title, "Nothing in this period.")
    others = [target[0]] if target else []
    others += [band[0], band[1]] if band else []
    others += [v for v in (previous[0] if previous else []) if v is not None]
    height, base, ceiling, left, right = 230, 186, 34, 18, 18
    top_value = top or max(values + others) or 1
    step = (W - left - right) / max(len(labels) - 1, 1)

    def x(n: float) -> float:
        return left + step * n if len(labels) > 1 else W / 2

    def y(v: float) -> float:
        return base - (base - ceiling) * min(v / top_value, 1.05)

    body = [f"<line x1='{left}' y1='{base}' x2='{W - right}' y2='{base}' class='axis'/>"]
    key = []
    if band:
        body.append(
            f"<rect x='{left}' y='{y(band[1]):.1f}' width='{W - left - right}' "
            f"height='{max(y(band[0]) - y(band[1]), 2):.1f}' class='range-band'/>"
        )
        key.append((band[2], "k-band"))
    for at, words in markers:
        body.append(
            f"<line x1='{x(at):.1f}' y1='{ceiling - 14}' x2='{x(at):.1f}' y2='{base}' "
            "class='marker'/>"
            f"<text x='{x(at):.1f}' y='{ceiling - 18}' class='marker-lab'>{_t(_short(words, 18))}"
            f"<title>{_t(words)}</title></text>"
        )
    if markers:
        key.append(("release", "k-marker"))
    if previous:
        dots = [(x(n), y(v)) for n, v in enumerate(previous[0]) if v is not None]
        if len(dots) > 1:
            body.append(
                "<polyline class='previous' points='"
                + " ".join(f"{a:.1f},{b:.1f}" for a, b in dots)
                + "'/>"
            )
            key.append((previous[1], "k-previous"))
    if target:
        ty = y(target[0])
        body.append(
            f"<line x1='{left}' y1='{ty:.1f}' x2='{W - right}' y2='{ty:.1f}' class='target'/>"
            f"<text x='{left + 4}' y='{ty + 16:.1f}' class='target-lab'>{_t(target[1])}</text>"
        )
        key.append((target[1], "k-target"))
    for name, tone, vs in series:
        run: list[tuple[float, float]] = []
        runs = [run]
        for n, v in enumerate(vs):
            if v is None:
                run = []
                runs.append(run)
            else:
                run.append((x(n), y(v)))
        for part in runs:
            if len(part) > 1:
                body.append(
                    f"<polyline fill='none' stroke='{TONES[tone]}' stroke-width='3' "
                    "stroke-linejoin='round' points='"
                    + " ".join(f"{a:.1f},{b:.1f}" for a, b in part)
                    + "'/>"
                )
        last = max((n for n, v in enumerate(vs) if v is not None), default=None)
        for n, v in enumerate(vs):
            if v is None:
                continue
            body.append(
                f"<circle cx='{x(n):.1f}' cy='{y(v):.1f}' r='{5 if n == last else 3.5}' "
                f"fill='var(--paper)' stroke='{TONES[tone]}' stroke-width='3'>"
                f"<title>{_t(name)}, {_t(labels[n])}: {_t(say(v))}</title></circle>"
            )
        if last is not None:
            body.append(
                f"<text x='{min(x(last), W - right - 4):.1f}' y='{y(vs[last]) - 11:.1f}' "
                f"class='val' style='text-anchor:end'>{_t(say(vs[last]))}</text>"
            )
        if len(series) > 1:
            key.insert(series.index((name, tone, vs)), (name, f"k-{tone}"))
    every = max(1, -(-len(labels) // 7))
    for n, label in enumerate(labels):
        if n % every == 0 or n == len(labels) - 1:
            anchor = (
                "start" if n == 0 and len(labels) > 1 else "end" if n == len(labels) - 1 else ""
            )
            body.append(
                f"<text x='{x(n):.1f}' y='{base + 18}' class='lab'"
                + (f" style='text-anchor:{anchor}'" if anchor else "")
                + f">{_t(label)}</text>"
            )
    words = "; ".join(
        f"{name}: " + ", ".join(f"{labels[n]} {say(v)}" for n, v in enumerate(vs) if v is not None)
        for name, _, vs in series
    )
    if target:
        words += f"; {target[1]}"
    if band:
        words += f"; {band[2]}"
    if previous:
        words += f"; {previous[1]}: " + ", ".join(say(v) for v in previous[0] if v is not None)
    if markers:
        words += "; " + ", ".join(f"{w} at {labels[min(int(a), len(labels) - 1)]}"
                                  for a, w in markers)  # fmt: skip
    figure = _figure(title, words, "".join(body), height, note=note)
    return figure[: -len("</figure>")] + (_legend(key) if key else "") + "</figure>"


def pairs(
    title: str,
    points: list[tuple[str, float, float]],
    names: tuple[str, str],
    *,
    tones: tuple[str, str] = ("primary", "accent"),
    note: str = "",
) -> str:
    """Two bars side by side per label, `(label, first, second)`: a number never shown alone
    when it needs its pair (solved alone, and held)."""
    if not any(a or b for _, a, b in points):
        return empty(title, "None in this period.")
    height, base, top, left = 220, 180, 24, 8
    peak = max(max(a, b) for _, a, b in points) or 1
    step = (W - 2 * left) / len(points)
    width = min(24, step * 0.34)
    body = [f"<line x1='{left}' y1='{base}' x2='{W - left}' y2='{base}' class='axis'/>"]
    every = max(1, -(-len(points) // 7))
    for n, (label, a, b) in enumerate(points):
        middle = left + step * n + step / 2
        for k, (value, tone) in enumerate(((a, tones[0]), (b, tones[1]))):
            h = (base - top) * value / peak
            bx = middle - width - 1 + k * (width + 2)
            body.append(
                f"<rect x='{bx:.1f}' y='{base - h:.1f}' width='{width:.1f}' height='{h:.1f}' "
                f"rx='4' fill='{TONES[tone]}'><title>{_t(label)}, {_t(names[k])}: "
                f"{_num(value)}</title></rect>"
            )
            if value and len(points) <= 10:
                body.append(
                    f"<text x='{bx + width / 2:.1f}' y='{base - h - 5:.1f}' class='val'>"
                    f"{_num(value)}</text>"
                )
        if n % every == 0:
            body.append(f"<text x='{middle:.1f}' y='{base + 18}' class='lab'>{_t(label)}</text>")
    words = "; ".join(f"{label}: {names[0]} {_num(a)}, {names[1]} {_num(b)}"
                      for label, a, b in points)  # fmt: skip
    figure = _figure(title, words, "".join(body), height, note=note)
    key = _legend([(names[0], f"k-{tones[0]}"), (names[1], f"k-{tones[1]}")])
    return figure[: -len("</figure>")] + key + "</figure>"


def flow(
    title: str,
    columns: list[list[tuple[str, int, str]]],
    links: list[tuple[str, str, int]],
    *,
    note: str = "",
) -> str:
    """Where cases go: columns of steps `(name, count, tone)` left to right, and bands
    `(from, to, count)` between them, as wide as their count. Names are unique."""
    total = max((sum(n for _, n, _ in col) for col in columns), default=0)
    if not total:
        return empty(title, "No cases in this period.")
    width, height, top, bottom, gap, node = 760, 260, 14, 14, 16, 12
    most = max(len([c for c in col if c[1]]) for col in columns)
    scale = (height - top - bottom - gap * (most - 1)) / total
    span = (width - node) / max(len(columns) - 1, 1)
    place: dict[str, list[float]] = {}  # name -> x, y, height, used out, used in
    body = []
    for c, col in enumerate(columns):
        y = top
        for name, count, tone in col:
            if not count:
                continue
            h = max(count * scale, 3)
            nx = min(c * span, width - node)
            place[name] = [nx, y, h, 0.0, 0.0, tone, count, c]
            y += h + gap
    tone_of = {name: tone for col in columns for name, _, tone in col}
    for src, dst, count in links:
        if not count or src not in place or dst not in place:
            continue
        a, b = place[src], place[dst]
        t = count * scale
        x0, y0 = a[0] + node, a[1] + a[3]
        x1, y1 = b[0], b[1] + b[4]
        a[3] += t
        b[4] += t
        mid = (x0 + x1) / 2
        body.append(
            f"<path d='M{x0:.1f},{y0:.1f} C{mid:.1f},{y0:.1f} {mid:.1f},{y1:.1f} {x1:.1f},{y1:.1f}"
            f" L{x1:.1f},{y1 + t:.1f} C{mid:.1f},{y1 + t:.1f} {mid:.1f},{y0 + t:.1f} "
            f"{x0:.1f},{y0 + t:.1f} Z' fill='{TONES[tone_of[dst]]}' class='band'>"
            f"<title>{_t(src)} → {_t(dst)}: {count}</title></path>"
        )
    last = len(columns) - 1
    for name, (nx, ny, h, _, _, tone, count, c) in place.items():
        body.append(
            f"<rect x='{nx:.1f}' y='{ny:.1f}' width='{node}' height='{h:.1f}' rx='3' "
            f"fill='{TONES[tone]}'><title>{_t(name)}: {count}</title></rect>"
        )
        end = c == last
        tx = nx - 6 if end else nx + node + 6
        body.append(
            f"<text x='{tx:.1f}' y='{ny + min(h / 2, 12) + 5:.1f}' class='flow-lab'"
            + (" style='text-anchor:end'" if end else "")
            + f">{_t(name)} <tspan class='flow-n'>{count}</tspan></text>"
        )
    words = "; ".join(f"{src} to {dst}: {count}" for src, dst, count in links if count)
    return _figure(title, words, "".join(body), height, note=note, width=width).replace(
        "class='chart'", "class='chart chart-flow'", 1
    )


def segments(title: str, parts: list[tuple[str, int, str]], *, note: str = "") -> str:
    """One bar split into named parts `(name, count, tone)` with each part's count in words
    below: small, for a single breakdown such as open cases by age."""
    whole = sum(n for _, n, _ in parts)
    cells = "".join(
        f"<span class='seg' style='flex:{n};background:{TONES[tone]}' title='{_t(name)}: {n}'>"
        "</span>"
        for name, n, tone in parts
        if n
    )
    key = "".join(
        f"<li><i style='background:{TONES[tone]}' aria-hidden='true'></i>{_t(name)} "
        f"<strong>{n}</strong></li>"
        for name, n, tone in parts
    )
    track = f"<div class='segs' aria-hidden='true'>{cells}</div>" if whole else ""
    return (
        f"<figure class='chart seg-chart'><figcaption>{_t(title)}</figcaption>{track}"
        f"<ul class='seg-key'>{key}</ul>"
        + (f"<p class='chart-note'>{_t(note)}</p>" if note else "")
        + "</figure>"
    )


STYLE += """
.chart .target{stroke:var(--ink);stroke-width:2;stroke-dasharray:7 5}
.chart .target-lab{font-size:12px;font-weight:700;text-anchor:start;fill:var(--ink);
 paint-order:stroke;stroke:var(--paper);stroke-width:4px}
.chart .previous{fill:none;stroke:var(--edge);stroke-width:2;opacity:.55}
.chart .marker{stroke:var(--accent-ink);stroke-width:1.5;stroke-dasharray:2 4}
.chart .marker-lab{font-size:11px;font-weight:700;text-anchor:middle;fill:var(--accent-ink)}
.chart .band{opacity:.32}
.chart .range-band{fill:var(--accent);opacity:.24}
.chart-key .k-band{height:10px;border-top:0;background:var(--accent);opacity:.3;border-radius:3px}
.chart-flow{grid-column:1/-1;overflow-x:auto}
.chart-flow svg{max-width:980px}
@media(max-width:700px){.chart-flow svg{min-width:560px}}
.chart .flow-lab{font-size:14px;font-weight:700;paint-order:stroke;stroke:var(--paper);
 stroke-width:4px;stroke-linejoin:round}
.chart .flow-n{font-weight:800}
.chart-key{list-style:none;display:flex;flex-wrap:wrap;gap:4px 14px;margin:8px 0 0;padding:0;
 font-size:13px;color:var(--muted)}
.chart-key i{display:inline-block;width:18px;height:0;vertical-align:middle;margin-right:6px;
 border-top:3px solid var(--primary)}
.chart-key .k-target{border-top:2px dashed var(--ink)}
.chart-key .k-previous{border-top-color:var(--edge);opacity:.6}
.chart-key .k-marker{width:0;height:14px;border-top:0;border-left:2px dotted var(--accent-ink)}
.chart-key .k-accent{border-top-color:var(--accent)}
.chart-key .k-green{border-top-color:var(--green)}
.chart-key .k-amber{border-top-color:var(--amber)}.chart-key .k-muted{border-top-color:var(--edge)}
.segs{display:flex;gap:3px;height:16px;border-radius:999px;overflow:hidden;
 box-shadow:var(--inset);margin:4px 0 10px}
.segs .seg{min-width:6px}
.seg-key{list-style:none;display:flex;flex-wrap:wrap;gap:4px 16px;margin:0;padding:0;font-size:14px}
.seg-key i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px}
"""
