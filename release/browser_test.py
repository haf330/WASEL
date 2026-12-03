"""Browser tests for a release candidate (Playwright, Chromium), against the container that
`release/start.sh` started with simulated models.

    BASE_URL=http://127.0.0.1:18790 STAFF_PASSWORD=... \\
        uv run --with playwright==1.65.3 python release/browser_test.py [--screenshots DIR]

Checks, as a grader and as staff: sign-in (wrong password refused, right one lets in), the
operations page, the playground (a one-click story opens a case), that case's page, and the test
chat. Every page must load without a script error. Exit code 0 when all pass.
"""

import argparse
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:18790").rstrip("/")
GRADER = ("grader", "wasel-playground-2026")  # published in the README (GA1)
STAFF = ("release-staff", os.environ.get("STAFF_PASSWORD", ""))
CASE_LINK = re.compile(r"/operations/cases/[0-9a-f-]{36}")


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


def playground_opens_case(page: Page) -> None:
    response = page.goto(f"{BASE}/operations/playground")
    assert response and response.ok, f"status {response and response.status}"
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


def main() -> int:
    cli = argparse.ArgumentParser()
    cli.add_argument("--screenshots", type=Path, default=None)
    args = cli.parse_args()
    if not STAFF[1]:
        raise SystemExit("Set STAFF_PASSWORD (the one given to release/start.sh).")
    checks = Checks(args.screenshots)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        grader = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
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
