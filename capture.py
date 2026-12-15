"""Capture browser evidence with optional application-specific preparation and checks."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Error, Page, ViewportSize


def capture(
    browser: Browser,
    url: str,
    path: Path,
    *,
    viewport: ViewportSize,
    prepare: Callable[[Page], Any] | None = None,
    check: Callable[[Page, Any], str] | None = None,
    baseline: bool = False,
    screenshot_style: str = "",
) -> dict | None:
    """Capture before checking; preserve failure evidence, but reject broken baselines.

    prepare(page) may return context for check(page, initial). Neither callback
    is needed for a plain screenshot. The caller owns URLs, paths and viewports.
    """
    page = browser.new_page(viewport=viewport, device_scale_factor=2, reduced_motion="reduce")
    page.set_default_timeout(15000)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        initial = prepare(page) if prepare else None
        page.evaluate("document.fonts.ready")
        page.screenshot(path=str(path), animations="disabled", style=screenshot_style)
        if not baseline:
            detail = check(page, initial) if check else "Page rendered."
            return {"ok": True, "detail": detail}
    except (AssertionError, Error, ValueError) as error:
        if baseline:
            raise
        page.screenshot(path=str(path), style=screenshot_style)
        reason = "Could not render or interact with the page"
        if isinstance(error, AssertionError) and str(error):
            reason = str(error)
        return {"ok": False, "detail": reason}
    finally:
        page.close()
