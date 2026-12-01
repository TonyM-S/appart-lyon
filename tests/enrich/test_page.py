from dataclasses import dataclass, field
from pathlib import Path

import pytest

from appart_lyon.config import PageFetchConfig, load_config
from appart_lyon.enrich.page import (
    BLOCK_PAUSE,
    FetchStatus,
    PageFetcher,
    PageLoad,
    PageResult,
    RateLimiter,
    classify,
    description_from_html,
)
from appart_lyon.models import Site

REPO_ROOT = Path(__file__).parents[2]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _limiter(clock: FakeClock, *, max_per_hour: int = 20) -> RateLimiter:
    return RateLimiter(
        min_spacing_s=20,
        max_spacing_s=60,
        max_per_hour=max_per_hour,
        clock=clock,
        sleep=clock.sleep,
        uniform=lambda low, high: (low + high) / 2,
    )


# --- Config ------------------------------------------------------------------


def test_example_config_has_seloger_and_leboncoin_fetch_off() -> None:
    config = load_config(REPO_ROOT / "config.example.yaml")

    assert config.page_fetch.sites[Site.SELOGER] is False
    assert config.page_fetch.sites[Site.LOGICIMMO] is False
    assert config.page_fetch.sites[Site.LEBONCOIN] is False
    assert config.page_fetch.sites[Site.PAP] is True


def test_config_without_a_page_fetch_section_uses_defaults(tmp_path: Path) -> None:
    text = (REPO_ROOT / "config.example.yaml").read_text("utf-8")
    trimmed = text.split("page_fetch:")[0]
    path = tmp_path / "config.yaml"
    path.write_text(trimmed, "utf-8")

    assert load_config(path).page_fetch == PageFetchConfig()
    assert PageFetchConfig().sites[Site.LOGICIMMO] is False


# --- Rate limiter --------------------------------------------------------------


def test_first_page_is_not_delayed() -> None:
    clock = FakeClock()

    _limiter(clock).wait()

    assert clock.sleeps == []


def test_pages_are_spaced_by_the_random_interval() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)

    limiter.wait()
    clock.now += 10
    limiter.wait()

    assert clock.sleeps == [30]  # 40 s drawn, 10 s already passed


def test_no_wait_when_enough_time_has_passed() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)

    limiter.wait()
    clock.now += 300
    limiter.wait()

    assert clock.sleeps == []


def test_hourly_cap_waits_for_the_oldest_page_to_leave_the_hour() -> None:
    clock = FakeClock()
    limiter = _limiter(clock, max_per_hour=3)

    for _ in range(3):
        limiter.wait()
    start = 1_000.0
    limiter.wait()

    assert clock.now == pytest.approx(start + 3600)


# --- Classification ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "html"),
    [
        (403, "<html>denied</html>"),
        (429, "<html>slow down</html>"),
        (200, '<script src="https://geo.captcha-delivery.com/captcha/"></script>'),
        (200, "<html><body>var dd={'host':'datadome.co'}</body></html>"),
        (200, '<form action="/cdn-cgi/challenge-platform/h/b"></form>'),
    ],
)
def test_anti_bot_pages_are_blocked(status: int, html: str) -> None:
    assert classify(PageLoad(status=status, html=html, text="")) is FetchStatus.BLOCKED


@pytest.mark.parametrize("status", [404, 410])
def test_removed_listing_is_gone(status: int) -> None:
    assert classify(PageLoad(status=status, html="", text="")) is FetchStatus.GONE


def test_normal_page_with_a_contact_form_recaptcha_is_fetched() -> None:
    page = PageLoad(status=200, html='<div class="g-recaptcha"></div>', text="Studio")

    assert classify(page) is FetchStatus.FETCHED


def test_server_error_is_a_failure() -> None:
    assert classify(PageLoad(status=502, html="", text="")) is FetchStatus.FAILED


# --- Description ---------------------------------------------------------------


def test_description_comes_from_json_ld_when_present() -> None:
    html = (
        '<script type="application/ld+json">'
        '{"@type": "Product", "description": "Studio avec place de parking."}'
        "</script>"
    )

    assert description_from_html(html, "") == ("Studio avec place de parking.")


def test_longest_json_ld_description_wins_including_graphs() -> None:
    html = (
        '<script type="application/ld+json">{"description": "court"}</script>'
        '<script type="application/ld+json">'
        '{"@graph": [{"description": "une description bien plus longue"}]}'
        "</script>"
    )

    assert description_from_html(html, "") == "une description bien plus longue"


def test_listing_sections_are_used_when_there_is_no_json_ld() -> None:
    html = '<script type="application/ld+json">not json</script>'

    assert description_from_html(html, "  Studio  meublé\n\n garage ") == (
        "Studio meublé garage"
    )


def test_json_ld_and_listing_sections_are_both_kept() -> None:
    html = (
        '<script type="application/ld+json">'
        '{"description": "Studio lumineux."}</script>'
    )

    assert description_from_html(html, "Parking") == "Studio lumineux. Parking"


def test_without_description_nothing_from_the_page_is_used() -> None:
    # The whole page text (agency address, similar ads...) misled the bot.
    assert description_from_html("<body>39 rue Centrale</body>", "") == ""


# --- Fetcher --------------------------------------------------------------------


@dataclass
class FakeBrowser:
    pages: list[PageLoad | Exception]
    opened: list[str] = field(default_factory=list)
    selectors: list[tuple[str, ...]] = field(default_factory=list)

    def open(self, url: str, selectors: tuple[str, ...] = ()) -> PageLoad:
        self.opened.append(url)
        self.selectors.append(selectors)
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page


def _fetcher(browser: FakeBrowser, clock: FakeClock, **sites: bool) -> PageFetcher:
    config = PageFetchConfig(sites={Site(name): on for name, on in sites.items()})
    return PageFetcher(browser, config, _limiter(clock), clock=clock)


OK_PAGE = PageLoad(
    status=200,
    html='<script type="application/ld+json">{"description": "Box fermé."}</script>',
    text="",
)
BLOCKED_PAGE = PageLoad(status=403, html="captcha-delivery", text="")


def test_fetched_page_gives_its_description() -> None:
    browser = FakeBrowser([OK_PAGE])

    result = _fetcher(browser, FakeClock(), pap=True).fetch(
        "https://pap.fr/a", Site.PAP
    )

    assert result.status is FetchStatus.FETCHED
    assert result.text == "Box fermé."


def test_disabled_site_is_skipped_without_opening_anything() -> None:
    browser = FakeBrowser([])

    result = _fetcher(browser, FakeClock(), seloger=False).fetch(
        "https://www.seloger.com/a", Site.SELOGER
    )

    assert result.status is FetchStatus.SKIPPED
    assert browser.opened == []


def test_blocked_site_is_paused_then_tried_again() -> None:
    clock = FakeClock()
    browser = FakeBrowser([BLOCKED_PAGE, OK_PAGE])
    fetcher = _fetcher(browser, clock, pap=True)

    first = fetcher.fetch("https://pap.fr/a", Site.PAP)
    second = fetcher.fetch("https://pap.fr/b", Site.PAP)
    clock.now += BLOCK_PAUSE.total_seconds() + 1
    third = fetcher.fetch("https://pap.fr/c", Site.PAP)

    assert (first.status, first.text) == (FetchStatus.BLOCKED, None)
    assert second.status is FetchStatus.SKIPPED
    assert third.status is FetchStatus.FETCHED
    assert browser.opened == ["https://pap.fr/a", "https://pap.fr/c"]


def test_a_block_on_one_site_does_not_pause_the_others() -> None:
    browser = FakeBrowser([BLOCKED_PAGE, OK_PAGE])
    fetcher = _fetcher(browser, FakeClock(), pap=True, bienici=True)

    fetcher.fetch("https://pap.fr/a", Site.PAP)

    assert fetcher.fetch("https://bienici.com/a", Site.BIENICI).status is (
        FetchStatus.FETCHED
    )


def test_browser_crash_is_a_failure_not_an_exception() -> None:
    browser = FakeBrowser([RuntimeError("Target closed")])

    result = _fetcher(browser, FakeClock(), pap=True).fetch(
        "https://pap.fr/a", Site.PAP
    )

    assert (result.status, result.text) == (FetchStatus.FAILED, None)


def test_bienici_pages_are_read_through_their_description_sections() -> None:
    browser = FakeBrowser([PageLoad(status=200, html="", text="", sections="Garage.")])

    result = _fetcher(browser, FakeClock(), bienici=True).fetch(
        "https://www.bienici.com/annonce/1", Site.BIENICI
    )

    assert result == PageResult(FetchStatus.FETCHED, "Garage.")
    assert ".see-more-description__content" in browser.selectors[0]
    assert all("agency" not in selector for selector in browser.selectors[0])


def test_page_without_any_description_counts_as_not_read() -> None:
    browser = FakeBrowser([PageLoad(status=200, html="<p>agence</p>", text="agence")])

    result = _fetcher(browser, FakeClock(), pap=True).fetch(
        "https://pap.fr/a", Site.PAP
    )

    assert (result.status, result.text) == (FetchStatus.FAILED, None)
