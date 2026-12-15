"""Browser scenarios and acceptance tests for the visx demo tickets."""

import json
import re
import sys

VIEWS = {"home": "/", "gallery": "/gallery", "bars": "/bars", "nav": "/"}


def show(page, view, size):
    """Arrange the view before taking the screenshot. Return what the check needs later."""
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


def check(page, initial, *, view):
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


def capture(browser, url, path, view, size, viewport, baseline=False):
    """Screenshot the view, then check it. A failed check still leaves a screenshot.

    A baseline run only takes the screenshot, and raises if the page cannot be shown.
    """
    from playwright.sync_api import Error

    style = "nextjs-portal{display:none}"
    page = browser.new_page(viewport=viewport, device_scale_factor=2, reduced_motion="reduce")
    page.set_default_timeout(15000)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        initial = show(page, view, size)
        page.evaluate("document.fonts.ready")
        page.screenshot(path=path, animations="disabled", style=style)
        if baseline:
            return None
        return {"ok": True, "detail": check(page, initial, view=view)}
    except (AssertionError, Error) as error:
        if baseline:
            raise
        page.screenshot(path=path, style=style)
        reason = "Could not render or interact with the page"
        if isinstance(error, AssertionError) and str(error):
            reason = str(error)
        return {"ok": False, "detail": reason}
    finally:
        page.close()


def main():
    """Capture one demo view, or all baseline views, at desktop and mobile sizes."""
    from playwright.sync_api import sync_playwright

    view, phase = sys.argv[1:]
    views = VIEWS if view == "all" else [view]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for view in views:
            results = {}
            for size, width, height in [("desktop", 1280, 860), ("mobile", 390, 844)]:
                results[size] = capture(
                    browser,
                    "http://localhost:3000" + VIEWS[view],
                    f"/tmp/{view}-{size}.png",
                    view,
                    size,
                    {"width": width, "height": height},
                    baseline=phase == "before",
                )
            print(json.dumps(results))
        browser.close()


if __name__ == "__main__":
    main()
