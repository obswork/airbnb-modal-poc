"""Capture the same visx view before and after a turn, and test the change in a browser."""

import json
import re
import sys

from playwright.sync_api import Error, sync_playwright

VIEWS = {"home": "/", "gallery": "/gallery", "bars": "/bars", "nav": "/"}


def show(page, view, size):
    """Arrange the view before taking the screenshot. Return what the check needs later."""
    page.goto("http://localhost:3000" + VIEWS[view], wait_until="domcontentloaded", timeout=90000)
    if view == "gallery":
        tiles = page.locator(".grid .gallery-tile")
        tiles.first.wait_for()
        total = tiles.count()
        page.locator(".filters").get_by_text("axis", exact=True).click()
        page.locator(".filter-button.emphasize").wait_for()
        page.evaluate("window.scrollTo(0, 0)")
        return total
    if view == "bars":
        page.locator(".chart .visx-bar").first.wait_for()
        return
    if view == "nav":
        home = page.locator('.nav ul a[aria-current="page"]').all_text_contents()
        page.locator(".nav").get_by_text("Gallery", exact=True).click()
        page.wait_for_url("**/gallery", timeout=90000)
        page.locator(".gallery-tile").first.wait_for()
        return home

    # The homepage hero fills the first screen. Wait for React to size the chart below it.
    intro = page.locator(".home .content")
    intro.wait_for()
    if size == "desktop":
        page.locator('.links a[href="/zoom-i"] svg circle').first.wait_for(state="attached")
    intro.evaluate("section => section.scrollIntoView({block: 'start'})")
    page.evaluate("window.scrollBy(0, -100)")


def check(page, view, initial):
    """Check user-visible behavior after the capture, including actions that change the page."""
    if view == "gallery":
        count = page.locator(".grid .gallery-tile:visible").count()
        assert 0 < count < initial, "Axis did not narrow the gallery"
        assert page.get_by_text(re.compile(rf"^{count} results$")).count(), f"Expected {count} results"
        page.get_by_role("button", name="Clear filter", exact=True).click()
        page.wait_for_url("**/gallery")
        page.wait_for_function(
            "n => document.querySelectorAll('.grid .gallery-tile').length === n", arg=initial
        )
        return f"Axis shows {count} results. Clear restores all {initial} tiles."
    if view == "bars":
        chart = page.locator(".chart svg").first
        labels = chart.locator("text")
        assert labels.all_text_contents() == list("FGHIJKLMNOPQRSTUVWXYZ"), "Expected labels F through Z"
        bounds = chart.bounding_box()
        edge = bounds["x"]
        for bar, label in zip(chart.locator(".visx-bar").all(), labels.all(), strict=True):
            rect, text = bar.bounding_box(), label.bounding_box()
            assert text and text["width"] and text["x"] >= edge, "Labels overlap or are hidden"
            assert text["y"] >= rect["y"] + rect["height"] - 1, "Label overlaps a bar"
            assert abs(text["x"] + text["width"] / 2 - rect["x"] - rect["width"] / 2) < 2, (
                "Label off center"
            )
            assert text["y"] + text["height"] <= bounds["y"] + bounds["height"], "Label clipped"
            edge = text["x"] + text["width"]
        assert edge <= bounds["x"] + bounds["width"], "Last label clipped"
        return "All 21 letters fit below their bars without overlap."
    if view == "nav":
        current = page.locator('.nav ul a[aria-current="page"]').all_text_contents()
        if page.viewport_size["width"] > 600:
            assert initial == ["Home"], "Home should be the only current link on /"
        assert current == ["Gallery"], "Gallery should be the only current link on /gallery"
        return "Navigation to Gallery selects exactly one current link."
    return "Homepage introduction rendered."


def capture(browser, view, size, width, height, baseline):
    """Save evidence even if an assertion fails so the developer can diagnose the turn."""
    page = browser.new_page(
        viewport={"width": width, "height": height}, device_scale_factor=2, reduced_motion="reduce"
    )
    page.set_default_timeout(15000)
    try:
        initial = show(page, view, size)
        page.evaluate("document.fonts.ready")
        # Screenshots precede the clear button click so the filtered results stay visible.
        page.screenshot(
            path=f"/tmp/{view}-{size}.png", animations="disabled", style="nextjs-portal{display:none}"
        )
        if not baseline:
            return {"ok": True, "detail": check(page, view, initial)}
    except (AssertionError, Error, ValueError) as error:
        if baseline:
            raise
        page.screenshot(path=f"/tmp/{view}-{size}.png", style="nextjs-portal{display:none}")
        reason = "Could not render or interact with the page"
        if isinstance(error, AssertionError) and str(error):
            reason = str(error)
        return {"ok": False, "detail": reason}
    finally:
        page.close()


if __name__ == "__main__":
    view, phase = sys.argv[1:]
    views = [view]
    if view == "all":
        views = VIEWS
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for view in views:
            results = {}
            for size, width, height in [("desktop", 1280, 860), ("mobile", 390, 844)]:
                results[size] = capture(browser, view, size, width, height, phase == "before")
            print(json.dumps(results))
        browser.close()
