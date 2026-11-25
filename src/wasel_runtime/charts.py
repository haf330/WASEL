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


def _figure(title: str, words: str, svg_body: str, height: int, *, note: str = "") -> str:
    ident = _id("chart")
    return (
        f"<figure class='chart'><figcaption id='{ident}-t'>{_t(title)}</figcaption>"
        f"<svg viewBox='0 0 {W} {height}' role='img' aria-labelledby='{ident}-t {ident}-d' "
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


def bars(title: str, points: list[tuple[str, float, str]], *, tone="primary", note="") -> str:
    """Vertical bars: `(label, value, shown value)` in order (time buckets, versions)."""
    if not any(v for _, v, _ in points):
        return empty(title, "None in this period.")
    height, base, top, left = 220, 180, 22, 8
    top_value = max(v for _, v, _ in points) or 1
    step = (W - 2 * left) / len(points)
    width = min(56, step * 0.62)
    label_every = max(1, -(-len(points) // 7))  # at most 7 labels, so dates never overlap
    body = [f"<line x1='{left}' y1='{base}' x2='{W - left}' y2='{base}' class='axis'/>"]
    for n, (label, value, shown) in enumerate(points):
        x = left + step * n + (step - width) / 2
        h = (base - top) * (value / top_value)
        body.append(
            f"<rect x='{x:.1f}' y='{base - h:.1f}' width='{width:.1f}' height='{max(h, 0):.1f}' "
            f"rx='5' fill='{TONES[tone]}'><title>{_t(label)}: {_t(shown)}</title></rect>"
        )
        if value:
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
@media (max-width:700px){.charts{grid-template-columns:1fr}.chart{box-shadow:var(--raised-sm)}}
"""
