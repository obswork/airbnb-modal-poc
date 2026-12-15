from functools import partial
from pathlib import Path
from urllib.parse import quote

import pytest
from playwright.sync_api import sync_playwright

from devai_app.sandbox.capture import capture
from devai_app.sandbox.visx_checks import check, show


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        if Path(p.chromium.executable_path).exists():
            browser = p.chromium.launch()
        elif Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome").exists():
            browser = p.chromium.launch(channel="chrome")
        else:
            pytest.skip("Install Playwright Chromium to run browser tests")
        yield browser
        browser.close()


def page_url(html):
    return "data:text/html," + quote(html)


def test_capture_works_without_demo_scenarios(browser, tmp_path):
    path = tmp_path / "page.png"
    result = capture(
        browser, page_url("<h1>A different application</h1>"), path, viewport={"width": 600, "height": 400}
    )
    assert result == {"ok": True, "detail": "Page rendered."}
    assert path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert not browser.contexts


def test_screenshot_precedes_check_and_context_is_passed(browser, tmp_path):
    path = tmp_path / "before-action.png"

    def prepare(page):
        page.locator("h1").fill("prepared")
        return "prepared"

    def check(page, initial):
        assert path.exists()
        assert page.locator("h1").inner_text() == initial
        page.locator("h1").fill("after action")
        return "checked"

    result = capture(
        browser,
        page_url('<h1 contenteditable="true">original</h1>'),
        path,
        viewport={"width": 600, "height": 400},
        prepare=prepare,
        check=check,
    )
    assert result == {"ok": True, "detail": "checked"}
    assert not browser.contexts


def test_failed_check_still_returns_screenshot_and_reason(browser, tmp_path):
    path = tmp_path / "failed.png"

    def check(page, initial):
        raise AssertionError("Expected button is missing")

    result = capture(
        browser, page_url("<h1>Page</h1>"), path, viewport={"width": 600, "height": 400}, check=check
    )
    assert result == {"ok": False, "detail": "Expected button is missing"}
    assert path.exists()
    assert not browser.contexts


def test_baseline_skips_acceptance_checks_but_rejects_preparation_failure(browser, tmp_path):
    def must_not_run(*a, **kw):
        pytest.fail("Acceptance checks must not run on the unchanged baseline")

    result = capture(
        browser,
        page_url("<h1>Page</h1>"),
        tmp_path / "baseline.png",
        viewport={"width": 600, "height": 400},
        baseline=True,
        check=must_not_run,
    )
    assert result is None

    def prepare(page):
        raise ValueError("Baseline cannot render")

    with pytest.raises(ValueError, match="Baseline cannot render"):
        capture(
            browser,
            page_url("<h1>Page</h1>"),
            tmp_path / "broken.png",
            viewport={"width": 600, "height": 400},
            baseline=True,
            prepare=prepare,
        )
    assert not browser.contexts


@pytest.mark.parametrize("valid", [True, False])
def test_visx_bar_scenario_uses_generic_capture(browser, tmp_path, valid):
    bars = []
    for i, letter in enumerate("FGHIJKLMNOPQRSTUVWXYZ"):
        x = 15 + i * 20
        bars.append(f'<rect class="visx-bar" x="{x}" y="0" width="10" height="20" />')
        label = letter if valid else "?"
        bars.append(f'<text x="{x + 5}" y="40" text-anchor="middle" font-size="10">{label}</text>')
    html = '<div class="chart"><svg width="450" height="100">' + "".join(bars) + "</svg></div>"
    result = capture(
        browser,
        page_url(html),
        tmp_path / "bars.png",
        viewport={"width": 600, "height": 400},
        prepare=partial(show, view="bars", size="desktop"),
        check=partial(check, view="bars"),
    )
    assert result["ok"] is valid
    assert not browser.contexts
