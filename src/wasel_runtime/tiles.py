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
