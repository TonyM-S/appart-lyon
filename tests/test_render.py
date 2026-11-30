"""Smoke test with the real headless Chromium (skipped when it is not installed)."""

import pytest

from appart_lyon.enrich.page import BROWSERS_PATH, PlaywrightBrowser

pytestmark = pytest.mark.skipif(
    not BROWSERS_PATH.exists(), reason="Chromium not installed (playwright install)"
)

PAGE = """<!doctype html><html><body style="background:#123456">
<script>setTimeout(() => { window.mapState = "ready"; }, 50);</script>
</body></html>"""


def test_html_is_rendered_to_a_jpeg_once_ready() -> None:
    with PlaywrightBrowser() as browser:
        image = browser.render_html(PAGE, width=640, height=480)

    assert image[:3] == b"\xff\xd8\xff"
    assert len(image) > 1000


def test_a_page_that_never_gets_ready_raises() -> None:
    with PlaywrightBrowser() as browser, pytest.raises(TimeoutError):
        browser.render_html("<html></html>", width=64, height=64, timeout_ms=500)
