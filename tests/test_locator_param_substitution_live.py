"""Live-browser test for {param_name} locator templating (Fix 1): given a search
result with MULTIPLE rows, a row_containing:"{member_id}" -> link locator must
resolve to the row matching the *supplied* member_id, not just any row.

Runs the real mock app in a background thread (a real HTTP server - Playwright
can't drive the Flask test client directly) on a dedicated port so it doesn't
collide with a manually-run demo instance on the default port.
"""

from __future__ import annotations

import threading
import time
import urllib.request

import pytest
from playwright.sync_api import sync_playwright

from src.artifact.schema import Locator, LocatorStack, LocatorStrategy
from src.mockapp.app import app as flask_app
from src.replay.locator import resolve_locator_stack

TEST_PORT = 5099
BASE_URL = f"http://127.0.0.1:{TEST_PORT}"


@pytest.fixture(scope="module")
def live_server():
    thread = threading.Thread(
        target=lambda: flask_app.run(host="127.0.0.1", port=TEST_PORT, debug=False, use_reloader=False),
        daemon=True,
    )
    thread.start()
    for _ in range(50):
        try:
            urllib.request.urlopen(f"{BASE_URL}/", timeout=0.5)
            break
        except Exception:
            time.sleep(0.1)
    else:
        pytest.fail("mock app did not start in time")
    yield BASE_URL


@pytest.fixture(scope="module")
def page(live_server):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        pg = browser.new_page()
        yield pg
        browser.close()


def _row_link_stack() -> LocatorStack:
    return LocatorStack(candidates=[
        Locator(strategy=LocatorStrategy.RELATIVE, value='row_containing:"{member_id}" -> link', rationale="test"),
    ])


def test_param_templated_locator_selects_correct_row_among_several(page, live_server):
    # query "1" matches all three fixture members (10234, 10777, 20001 each
    # contain a '1'), so this genuinely exercises row disambiguation - a
    # non-parameterized/first-match locator would silently click the wrong row.
    page.goto(f"{live_server}/members/search?q=1&inject=clear")
    assert page.locator("tr", has_text="10777").count() >= 1  # sanity: multiple rows present

    resolved = resolve_locator_stack(page, _row_link_stack(), params={"member_id": "10777"})
    resolved.locator.click()
    page.wait_for_load_state("domcontentloaded")

    assert page.url.rstrip("/").endswith("/members/10777")
    assert "Wendell Ozorio" in page.locator("body").inner_text()


def test_param_templated_locator_selects_a_different_row(page, live_server):
    """Same multi-row page, different member_id -> different, correct row.
    Guards against a resolver that just always grabs the first/last link."""
    page.goto(f"{live_server}/members/search?q=1&inject=clear")

    resolved = resolve_locator_stack(page, _row_link_stack(), params={"member_id": "20001"})
    resolved.locator.click()
    page.wait_for_load_state("domcontentloaded")

    assert page.url.rstrip("/").endswith("/members/20001")
    assert "Priya Natarajan" in page.locator("body").inner_text()


def test_locator_resolution_fails_clearly_when_param_missing(page, live_server):
    from src.replay.locator import LocatorResolutionError

    page.goto(f"{live_server}/members/search?q=1&inject=clear")
    with pytest.raises(LocatorResolutionError):
        resolve_locator_stack(page, _row_link_stack(), params={})
