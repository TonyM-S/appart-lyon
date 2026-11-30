"""Open listing pages one at a time, politely, to read the full description.

No anti-bot protection is worked around: a captcha or 403 makes the result
`BLOCKED`, the site is paused for `BLOCK_PAUSE`, and the listing goes on with the
alert email's data only ("details not verified" on the card).

The Playwright browser uses the sync API: from an asyncio program, call `fetch`
in a worker thread (`asyncio.to_thread`).
"""

import json
import logging
import os
import random
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self

from appart_lyon.config import PageFetchConfig
from appart_lyon.models import Site

BLOCK_PAUSE = timedelta(hours=6)
# Kept outside OneDrive and outside AppData (virtualised by some sandboxed apps).
BROWSERS_PATH = Path.home() / ".cache" / "ms-playwright"

_BLOCK_STATUSES = frozenset({401, 403, 429})
_GONE_STATUSES = frozenset({404, 410})
# Markers of anti-bot interstitials. A plain "captcha" is not one: contact forms
# often embed reCAPTCHA on normal pages.
_BLOCK_MARKERS = ("captcha-delivery.com", "datadome", "/cdn-cgi/challenge-platform")
_JSON_LD = re.compile(
    r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I
)
_HOUR_S = 3600.0

logger = logging.getLogger(__name__)


class FetchStatus(StrEnum):
    FETCHED = "fetched"
    BLOCKED = "blocked"
    GONE = "gone"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class PageLoad:
    status: int | None
    html: str
    text: str
    sections: str = ""
    """Text of the listing's own sections (description, features), when known."""


@dataclass(frozen=True, slots=True)
class PageResult:
    status: FetchStatus
    text: str | None = None


class Browser(Protocol):
    def open(self, url: str, selectors: tuple[str, ...] = ()) -> PageLoad: ...


# Where each site puts the listing's own text. Never the whole page: agency
# address, neighbourhood blurbs and similar ads mislead parking and location.
SITE_SECTIONS: dict[Site, tuple[str, ...]] = {
    Site.BIENICI: (
        ".see-more-description__content",
        ".detailsSection_aboutThisProperty",
        ".energySection",
    ),
}


def classify(page: PageLoad) -> FetchStatus:
    if page.status in _BLOCK_STATUSES:
        return FetchStatus.BLOCKED
    if page.status in _GONE_STATUSES:
        return FetchStatus.GONE
    html = page.html.lower()
    if any(marker in html for marker in _BLOCK_MARKERS):
        return FetchStatus.BLOCKED
    if page.status is not None and page.status >= 400:
        return FetchStatus.FAILED
    return FetchStatus.FETCHED


def description_from_html(html: str, sections: str) -> str:
    """Longest JSON-LD `description` plus the listing's own sections.

    Empty when the page has neither: the rest of the page is never used.
    """
    descriptions = [
        text
        for block in _JSON_LD.findall(html)
        for text in _json_descriptions(_load_json(block))
    ]
    parts = [max(descriptions, key=len)] if descriptions else []
    parts.append(sections)
    return " ".join(" ".join(parts).split())


def _load_json(block: str) -> Any:
    try:
        return json.loads(block)
    except ValueError:
        return None


def _json_descriptions(data: Any) -> list[str]:
    if isinstance(data, list):
        return [text for item in data for text in _json_descriptions(item)]
    if not isinstance(data, dict):
        return []
    found = [data["description"]] if isinstance(data.get("description"), str) else []
    for value in data.values():
        if isinstance(value, dict | list):
            found.extend(_json_descriptions(value))
    return [text.strip() for text in found if text.strip()]


class RateLimiter:
    """Random spacing between pages, plus a cap per rolling hour."""

    def __init__(
        self,
        min_spacing_s: float,
        max_spacing_s: float,
        max_per_hour: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._min = min_spacing_s
        self._max = max_spacing_s
        self._max_per_hour = max_per_hour
        self._clock = clock
        self._sleep = sleep
        self._uniform = uniform
        self._recent: deque[float] = deque()

    @classmethod
    def from_config(cls, config: PageFetchConfig) -> Self:
        return cls(config.min_spacing_s, config.max_spacing_s, config.max_per_hour)

    def wait(self) -> None:
        now = self._clock()
        while self._recent and now - self._recent[0] >= _HOUR_S:
            self._recent.popleft()
        target = now
        if self._recent:
            target = self._recent[-1] + self._uniform(self._min, self._max)
        if len(self._recent) >= self._max_per_hour:
            target = max(target, self._recent[0] + _HOUR_S)
        if target > now:
            self._sleep(target - now)
        self._recent.append(self._clock())


class PageFetcher:
    def __init__(
        self,
        browser: Browser,
        config: PageFetchConfig,
        limiter: RateLimiter,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._browser = browser
        self._config = config
        self._limiter = limiter
        self._clock = clock
        self._paused_until: dict[Site, float] = {}

    def fetch(self, url: str, site: Site) -> PageResult:
        if not self._config.enabled(site):
            return PageResult(FetchStatus.SKIPPED)
        if self._clock() < self._paused_until.get(site, float("-inf")):
            return PageResult(FetchStatus.SKIPPED)
        self._limiter.wait()
        try:
            page = self._browser.open(url, SITE_SECTIONS.get(site, ()))
        except Exception as exc:
            logger.warning("page %s could not be opened: %s", url, exc)
            return PageResult(FetchStatus.FAILED)
        status = classify(page)
        if status is FetchStatus.BLOCKED:
            self._paused_until[site] = self._clock() + BLOCK_PAUSE.total_seconds()
            logger.warning("%s blocked page reads (%s): paused", site, page.status)
            return PageResult(status)
        if status is not FetchStatus.FETCHED:
            return PageResult(status)
        text = description_from_html(page.html, page.sections)
        if not text:
            logger.warning("no listing description found on %s (layout changed?)", url)
            return PageResult(FetchStatus.FAILED)
        return PageResult(status, text)


class PlaywrightBrowser:
    """Headless Chromium, started on first use. Use as a context manager."""

    def __init__(self, timeout_ms: int = 45_000) -> None:
        self._timeout_ms = timeout_ms
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def open(self, url: str, selectors: tuple[str, ...] = ()) -> PageLoad:
        context = self._ensure_context()
        page = context.new_page()
        try:
            response = page.goto(
                url, wait_until="domcontentloaded", timeout=self._timeout_ms
            )
            page.wait_for_timeout(2_000)
            return PageLoad(
                status=response.status if response is not None else None,
                html=page.content(),
                text=page.inner_text("body"),
                sections=page.evaluate(
                    """(selectors) => selectors
                        .flatMap((s) => [...document.querySelectorAll(s)])
                        .map((el) => el.innerText.trim())
                        .filter(Boolean)
                        .join(" \\n ")""",
                    list(selectors),
                ),
            )
        finally:
            page.close()

    def render_html(
        self,
        html: str,
        width: int,
        height: int,
        timeout_ms: int = 30_000,
    ) -> bytes:
        """Screenshot `html` as JPEG once the page sets `window.mapState = "ready"`.

        Raises:
            TimeoutError: the page did not get ready in time.
            RuntimeError: the page reported a failure in `window.mapState`.
        """
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        context = self._ensure_context()
        page = context.new_page()
        try:
            page.set_viewport_size({"width": width, "height": height})
            page.set_content(html)
            try:
                page.wait_for_function(
                    "window.mapState && window.mapState !== 'loading'",
                    timeout=timeout_ms,
                )
            except PlaywrightTimeout as exc:
                raise TimeoutError("page not ready in time") from exc
            state = page.evaluate("window.mapState")
            if state != "ready":
                raise RuntimeError(f"page failed: {state}")
            return page.screenshot(type="jpeg", quality=85)
        finally:
            page.close()

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._playwright is not None:
            self._playwright.stop()
        self._playwright = self._browser = self._context = None

    def _ensure_context(self) -> Any:
        if self._context is None:
            os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BROWSERS_PATH))
            from playwright.sync_api import sync_playwright

            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=True)
            self._context = self._browser.new_context(
                locale="fr-FR", timezone_id="Europe/Paris"
            )
        return self._context
