from pathlib import Path
from urllib.parse import quote

import pytest
from playwright.sync_api import sync_playwright

from devai_app.sandbox.visx_checks import capture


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


def bars_page(label_for):
    """A stand-in for the visx Bars example: 21 bars, each with a text label below it."""
    marks = []
    for i, letter in enumerate("FGHIJKLMNOPQRSTUVWXYZ"):
        x = 15 + i * 20
        marks.append(f'<rect class="visx-bar" x="{x}" y="0" width="10" height="20" />')
        marks.append(
            f'<text x="{x + 5}" y="40" text-anchor="middle" font-size="10">{label_for(letter)}</text>'
        )
    html = '<div class="chart"><svg width="450" height="100">' + "".join(marks) + "</svg></div>"
    return "data:text/html," + quote(html)


def run(browser, path, url, **kwargs):
    return capture(browser, url, str(path), "bars", "desktop", {"width": 600, "height": 400}, **kwargs)


def test_passing_check_reports_its_detail_and_saves_a_screenshot(browser, tmp_path):
    result = run(browser, tmp_path / "bars.png", bars_page(lambda letter: letter))
    assert result == {"ok": True, "detail": "All 21 letters fit below their bars without overlap."}
    assert (tmp_path / "bars.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert not browser.contexts


def test_failed_check_still_saves_a_screenshot_and_gives_the_reason(browser, tmp_path):
    result = run(browser, tmp_path / "bars.png", bars_page(lambda letter: "?"))
    assert result == {"ok": False, "detail": "Expected labels F through Z"}
    assert (tmp_path / "bars.png").exists()
    assert not browser.contexts


def test_baseline_takes_the_screenshot_without_checking(browser, tmp_path):
    result = run(browser, tmp_path / "bars.png", bars_page(lambda letter: "?"), baseline=True)
    assert result is None
    assert (tmp_path / "bars.png").exists()
