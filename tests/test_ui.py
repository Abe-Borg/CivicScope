"""The interface in a real browser. Skipped unless Playwright is installed:

    pip install playwright
    playwright install chromium
"""

import os
import threading
import time

import pytest

from civicscope.connectors.demo import load_scenario
from civicscope.db import connect
from civicscope.refresh import install_region, refresh

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect


@pytest.fixture
def site(settings):
    import uvicorn

    from civicscope.api import create_app
    conn = connect(settings.db_path)
    install_region(conn, load_scenario(), demo=True)
    refresh(conn, settings)
    conn.close()
    server = uvicorn.Server(uvicorn.Config(create_app(settings), port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://localhost:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join(5)


@pytest.fixture
def page(site):
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=os.environ.get("CIVICSCOPE_TEST_BROWSER") or None)
        except sync_api.Error as exc:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"No browser to test with: {str(exc).splitlines()[0]}")
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_default_timeout(8000)
        page.route("https://tile.openstreetmap.org/**", lambda route: route.fulfill(status=204))
        problems = []
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
        page.goto(site)
        page.wait_for_selector("#results li a")
        yield page
        assert problems == []
        assert "[object" not in page.inner_text("body")
        browser.close()


def test_from_the_map_to_the_stored_evidence(page):
    assert page.locator(".pin").count() == 4  # two projects at the high school share one
    page.fill("#q", "hospital")
    expect(page.locator("#results li")).to_have_count(1)
    page.click("#results a")
    page.wait_for_selector(".verdict")
    assert page.inner_text("h1") == "Patient Tower"
    page.click(".timeline summary")
    page.click(".timeline >> text=What we stored")
    assert '"issued": "2023-05-08"' in page.inner_text("dialog pre")
    page.keyboard.press("Escape")
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")


def test_follow_refresh_and_be_told(page, site):
    page.goto(f"{site}/#/project/patient-tower")
    page.click(".head-tools button")
    page.wait_for_selector(".head-tools button[aria-pressed=true]")
    page.click("#refresh")
    expect(page.locator(".verdict strong")).to_have_text("Cleared for occupancy")
    expect(page.locator("#unread")).to_have_text("1")
    page.goto(f"{site}/#/following")
    assert "Certificate of occupancy issued, Jun 9, 2026" in page.inner_text(".card")
    page.goto(f"{site}/#/review")
    page.wait_for_selector(".choices")
    page.locator(".choices li", has_text="HVAC").locator("button").click()
    page.wait_for_selector("text=Nothing is waiting.")
    assert "Matched a document" in page.inner_text("table")
    page.goto(f"{site}/#/sources")
    page.wait_for_selector("text=Could not be read")
