"""Smoke test with the real headless Chromium (skipped when it is not installed)."""

from pathlib import Path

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


LISTING_PAGE = """<!doctype html><html><body>
<section class="description"><span class="see-more-description__content">
T1 meublé avec place de parking.</span></section>
<section class="detailsSection_aboutThisProperty">Parking · Ascenseur</section>
<section class="about-agency">Agence, 39 rue Centrale, Pont-de-Chéruy</section>
</body></html>"""


def test_only_the_listing_sections_are_read(tmp_path: Path) -> None:
    page = tmp_path / "listing.html"
    page.write_text(LISTING_PAGE, "utf-8")

    with PlaywrightBrowser() as browser:
        loaded = browser.open(
            page.as_uri(),
            (".see-more-description__content", ".detailsSection_aboutThisProperty"),
        )

    assert "place de parking" in loaded.sections
    assert "Ascenseur" in loaded.sections
    assert "rue Centrale" not in loaded.sections
