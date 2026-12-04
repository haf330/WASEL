"""Design refresh, part 1 (owner, 2026-11-22: D1 Route palette, D3 fewer words, D4 buttons that
respond, D6 Nunito Sans in the app, D7 line icons): the shared look, its files and its rules."""

import re
import shutil
import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_service import world  # noqa: F401

from wasel_core.domain.coordination import CoordinationCase
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime import case_pages, page_style
from wasel_runtime.http import ASSETS, create_app
from wasel_runtime.icons import FOLDER, icon

NOW = datetime(2026, 11, 21, 12, tzinfo=UTC)


@pytest.fixture
def site(world):  # noqa: F811
    world.now = NOW
    store = SQLiteCoordinationStore(world.service.database)
    case = store.open_case(
        CoordinationCase(
            merchant_id="shop",
            company_order_number="ORDER-DESIGN",
            trigger="delay",
            trigger_reference="ORDER-DESIGN",
            opened_at=NOW,
        )
    )[0]
    app = create_app(world.service, secret="fixture-secret-for-tests", manage=False)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    return SimpleNamespace(client=client, case=case)


def _luminance(colour):
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a, b):
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_admin_palette_text_meets_wcag_aa():
    tokens = dict(re.findall(r"--([a-z-]+):(#[0-9a-f]{6})", page_style.STYLE))
    paper = tokens["paper"]
    assert (paper, tokens["primary"], tokens["accent"]) == ("#f5efe3", "#203c32", "#ef795f")
    for name in ("ink", "muted", "label", "primary", "accent-ink", "red", "green", "amber"):
        assert _contrast(tokens[name], paper) >= 4.5, name
    assert _contrast("#ffffff", tokens["primary"]) >= 4.5  # main buttons
    assert _contrast("#ffffff", tokens["red-fill"]) >= 4.5  # the "Needs you" label
    assert _contrast(tokens["edge"], paper) >= 3  # button and field outlines
    assert _contrast("#c2cbbd", tokens["primary"]) >= 4.5  # sidebar group labels
    assert _contrast(tokens["accent"], tokens["primary"]) >= 3  # sidebar focus and gauge
    assert _contrast("#ffffff", tokens["accent"]) < 4.5


def test_motion_only_when_allowed_and_never_on_needs_you():
    style = page_style.STYLE
    start = style.index("@media(prefers-reduced-motion:no-preference){")
    block = style[start : style.index("\n}\n", start)]
    rules = re.sub(r"\n\s+", "", block).splitlines()[1:]
    allowed = ("html:not(.calm)", "@keyframes", "100%")
    assert all(rule.startswith(allowed) for rule in rules if rule), rules
    assert "needs-you" not in block
    assert ".calm *" in style and "prefers-reduced-motion:reduce" in style


def test_font_icons_and_button_script_are_served_from_the_app(site):
    font = site.client.get("/operations/assets/fonts/nunito-sans-latin-wght.woff2")
    assert font.status_code == 200 and font.headers["content-type"] == "font/woff2"
    assert font.content[:4] == b"wOF2"
    script = site.client.get("/operations/assets/buttons.js")
    assert script.headers["content-type"].startswith("text/javascript")
    assert "innerHTML" not in script.text and "Sending…" in script.text
    for name in ("../http.py", "icons/route.svg", "fonts/OFL.txt", "lively.js"):
        assert site.client.get(f"/operations/assets/{name}").status_code == 404
    assert set(ASSETS) == {"fonts/nunito-sans-latin-wght.woff2", "buttons.js", "tour.js"}
    assert 'url("/operations/assets/fonts/nunito-sans-latin-wght.woff2")' in page_style.STYLE
    assert "https://" not in page_style.STYLE  # nothing loads from outside
    node = shutil.which("node")
    if node:
        static = FOLDER.parent / "buttons.js"
        assert subprocess.run([node, "--check", str(static)]).returncode == 0


def test_icons_are_inline_hidden_and_licensed():
    drawn = icon("route")
    assert drawn.startswith("<svg class='icon'") and "aria-hidden='true'" in drawn
    assert "<script" not in drawn and "stroke='currentColor'" in drawn
    assert (FOLDER / "LICENSE").read_text().startswith("ISC License")
    assert (FOLDER.parent / "fonts" / "OFL.txt").is_file()


def test_pages_use_the_shared_look_with_icons_and_fewer_words(site):
    for path in (
        "/operations",
        "/operations/system",
        "/operations/insights",
        "/operations/ratings",
        f"/operations/cases/{site.case.case_id}",
    ):
        page = site.client.get(path).text
        assert "--primary:#203c32" in page and "Nunito Sans" in page, path
        assert "class='admin-sidebar'" in page and "aria-controls='admin-links'" in page, path
        assert "<svg class='icon'" in page, path
    ratings = site.client.get("/operations/ratings").text  # now on Agent quality
    assert "<details class='sp-how'><summary>How to read this</summary>" in ratings
    case = site.client.get(f"/operations/cases/{site.case.case_id}").text
    assert "<dt>Next check</dt><dd>None</dd>" in case and "<dt>Flags</dt><dd>None</dd>" in case
    # Empty values stay blank instead of "—"; short times with the full time on hover.
    assert case_pages._cost({"cost_usd": None, "partial_cost": False}) == ""
    assert case_pages._time(NOW) == "21 Nov 14:00"
    assert "title='Saturday 21 November 2026, 14:00:00 Beirut'" in case_pages._stamp(NOW, "since")
