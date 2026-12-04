"""Browser tests for a release candidate (Playwright, Chromium), against the container that
`release/start.sh` started with simulated models.

    BASE_URL=http://127.0.0.1:18790 STAFF_PASSWORD=... \\
        uv run --with playwright==1.65.3 python release/browser_test.py [--screenshots DIR]

Checks, as a grader and as staff: sign-in (wrong password refused, right one lets in), the
operations page, the playground (a one-click story opens a case), that case's page, and the test
chat. Every page must load without a script error. Exit code 0 when all pass.

Use --grader-key-fallback against the simulator started with WASEL_RELEASE_REJECT_DEMO_KEY=1.
"""

import argparse
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import Locator, Page, expect, sync_playwright

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:18790").rstrip("/")
GRADER = ("grader", "wasel-playground-2026")  # published in the README (GA1)
STAFF = ("release-staff", os.environ.get("STAFF_PASSWORD", ""))
CASE_LINK = re.compile(r"/operations/cases/[0-9a-f-]{36}")
CHAT_EVENT = re.compile(r"/test-chat/event(?:\?|$)")
CHAT_CONTROL = re.compile(r"/test-chat/control(?:\?|$)")
PERSONAL_REPLY = "Who is receiving the parcel?"


class Checks:
    def __init__(self, shots: Path | None):
        self.failed: list[str] = []
        self.shots = shots

    def run(self, name, step, page: Page) -> None:
        errors: list[str] = []

        def record(error) -> None:
            errors.append(str(error))

        page.on("pageerror", record)
        try:
            step(page)
            if errors:
                raise AssertionError("script errors: " + "; ".join(errors[:3]))
            print(f"ok   {name}", flush=True)
        except Exception as error:  # noqa: BLE001 - every failure is reported, then the next runs
            self.failed.append(name)
            print(f"FAIL {name}: {error}", flush=True)
        finally:
            page.remove_listener("pageerror", record)
            if self.shots:
                self.shots.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(self.shots / f"{name}.png"), full_page=True)


def sign_in(page: Page, name: str, password: str) -> None:
    page.goto(f"{BASE}/sign-in?next=/operations")
    page.fill("#name", name)
    page.fill("#password", password)
    page.click("form[action='/sign-in'] [type=submit], form[action='/sign-in'] button")
    page.wait_for_load_state("networkidle")


def wrong_password_refused(page: Page) -> None:
    response = page.goto(f"{BASE}/operations")
    assert "/sign-in" in page.url, f"not sent to sign-in: {page.url} ({response.status})"
    sign_in(page, "grader", "not-the-password")
    assert "/sign-in" in page.url, "a wrong password was let in"


def grader_signs_in(page: Page) -> None:
    sign_in(page, *GRADER)
    assert "/sign-in" not in page.url, f"still on sign-in: {page.url}"


def operations_page(page: Page) -> None:
    response = page.goto(f"{BASE}/operations")
    assert response and response.ok, f"status {response and response.status}"
    expect(page.locator("body")).to_contain_text(re.compile("case", re.I))


def open_playground(page: Page) -> None:
    response = page.goto(f"{BASE}/operations/playground")
    assert response and response.ok, f"status {response and response.status}"
    page.get_by_role("button", name="Skip tour").click()


def playground_opens_case(page: Page) -> None:
    open_playground(page)
    card = page.locator(".pg-story[data-story='late'] [data-start]").first
    expect(card).to_be_visible()
    card.click()
    # The story sets up a delayed order; the case agent's coordinator opens a case for it.
    for _ in range(30):
        page.wait_for_timeout(1000)
        if CASE_LINK.search(page.goto(f"{BASE}/operations").text() or ""):
            return
    raise AssertionError("no case appeared on the operations page within 30 seconds")


def case_page(page: Page) -> None:
    page.goto(f"{BASE}/operations")
    found = CASE_LINK.search(page.content())
    assert found, "no case link on the operations page"
    response = page.goto(BASE + found.group(0))
    assert response and response.ok, f"status {response and response.status}"
    expect(page.locator("body")).to_contain_text(re.compile("timeline|case", re.I))


def staff_test_chat(page: Page) -> None:
    sign_in(page, *STAFF)
    assert "/sign-in" not in page.url, "the staff account was refused"
    response = page.goto(f"{BASE}/test-chat")
    assert response and response.ok, f"status {response and response.status}"
    assert page.url.rstrip("/").endswith("/test-chat"), f"redirected to {page.url}"
    expect(page.locator("body")).to_be_visible()


def grader_key_fallback(page: Page) -> None:
    health = page.request.get(f"{BASE}/health")
    assert health.status == 503 and health.json()["openrouter"] == "key_rejected"

    grader_signs_in(page)
    open_playground(page)
    # Step 1 is open and asks for the grader's own key (owner, 2026-12-04).
    expect(page.locator("#pg-model-key")).to_have_attribute("open", "")
    key = page.get_by_label("OpenRouter API key")
    key.fill("sk-or-v1-release-browser-fixture")
    page.get_by_role("button", name="Check and use key").click()
    expect(page.locator("#pg-key-status")).to_have_text("Using your OpenRouter key.")
    expect(key).to_have_value("")

    shop = send_order_turn(page)
    page.get_by_role("button", name="Handle now", exact=True).click()
    expect(shop.locator(".pg-msg.wasel")).to_contain_text([PERSONAL_REPLY])

    # The grader's personal key does not make the server's default key healthy.
    health = page.request.get(f"{BASE}/health")
    assert health.status == 503 and health.json()["openrouter"] == "key_rejected"


def send_order_turn(page: Page) -> Locator:
    shop = page.get_by_role("region", name="Shop owner")
    with page.expect_response(CHAT_EVENT) as opened:
        shop.get_by_role("button", name="New order", exact=True).click()
    assert opened.value.ok
    shop.get_by_role("textbox").fill("I need to send a parcel.")
    with page.expect_response(CHAT_EVENT) as sent:
        shop.get_by_role("button", name="Send", exact=True).click()
    assert sent.value.ok and sent.value.json()["route"] == "held"
    return shop


def second_grader_has_no_personal_key(page: Page) -> None:
    grader_signs_in(page)
    open_playground(page)
    expect(page.locator("#pg-key-status")).to_have_text(
        "No key of yours yet. Add it above before you start a story."
    )
    failed_turns = page.request.get(f"{BASE}/health").json()["burst_errors"]
    shop = send_order_turn(page)
    with page.expect_response(CHAT_CONTROL) as attempt:
        page.get_by_role("button", name="Handle now", exact=True).click()
    assert attempt.value.ok
    # Wait for a recorded failure so an unprocessed turn cannot pass this check.
    page.wait_for_function(
        "async failures => (await (await fetch('/health')).json()).burst_errors === failures",
        arg=failed_turns + 1,
        polling=250,
        timeout=5000,
    )
    expect(shop.locator(".pg-msg.wasel").filter(has_text=PERSONAL_REPLY)).to_have_count(0)


def main() -> int:
    cli = argparse.ArgumentParser()
    cli.add_argument("--screenshots", type=Path, default=None)
    cli.add_argument("--grader-key-fallback", action="store_true")
    args = cli.parse_args()
    if not (args.grader_key_fallback or STAFF[1]):
        raise SystemExit("Set STAFF_PASSWORD (the one given to release/start.sh).")
    checks = Checks(args.screenshots)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        grader = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
        if args.grader_key_fallback:
            checks.run("grader-key-fallback", grader_key_fallback, grader)
            other = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
            checks.run("grader-key-isolation", second_grader_has_no_personal_key, other)
        else:
            for name, step in (
                ("sign-in-refuses-wrong-password", wrong_password_refused),
                ("sign-in-grader", grader_signs_in),
                ("operations", operations_page),
                ("playground-opens-a-case", playground_opens_case),
                ("case-page", case_page),
            ):
                checks.run(name, step, grader)
            staff = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
            checks.run("test-chat-staff", staff_test_chat, staff)
            phone = browser.new_context(viewport={"width": 390, "height": 844}).new_page()
            checks.run(
                "operations-phone-width", lambda p: (grader_signs_in(p), operations_page(p)), phone
            )
        browser.close()
    if checks.failed:
        print(f"{len(checks.failed)} browser checks failed: {', '.join(checks.failed)}")
        return 1
    print("All browser checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
