"""SeLoger and Logic-Immo alert emails (both sites send the same template).

Each listing is a group of links named `adprice<n>`, `adtype<n>`, `adcriteria<n>`
and `adlocation<n>` (for example `adprice1_1`), all pointing to a click-tracking
redirect. The title link is used as the listing URL; it is resolved to the real
listing page later (see `ingest.redirects`).
"""

import logging
import re
from datetime import datetime
from functools import partial
from html.parser import HTMLParser

from pydantic import ValidationError

from appart_lyon.models import RawListing, Site

logger = logging.getLogger(__name__)

_ANCHOR_NAME = re.compile(r"^ad(price|type|criteria|location)(\d+_\d+)$")
# `\s` also matches the no-break spaces used as thousands separators.
_PRICE = re.compile(r"(\d[\d\s.]*)\s*€")
_SURFACE = re.compile(r"(\d+(?:[.,]\d+)?)\s*m²")
# Badge on suggestions outside the saved search ("offres alternatives").
_BROADENED_BADGE = "recherche élargie"
_POSTCODE = re.compile(r"\(\s*\d{5}\s*\)")


class _AnchorCollector(HTMLParser):
    """Collects text and href of every named `ad*` link, grouped by listing."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.groups: dict[str, dict[str, tuple[str, str]]] = {}
        self.broadened: set[str] = set()
        self._current: tuple[str, str, str] | None = None
        self._text: list[str] = []
        self._badge_pending = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attributes = dict(attrs)
        match = _ANCHOR_NAME.match(attributes.get("name") or "")
        if match:
            field, group = match.groups()
            if group not in self.groups and self._badge_pending:
                self.broadened.add(group)
            self._badge_pending = False
            self._current = (group, field, attributes.get("href") or "")
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._text.append(data)
        elif _BROADENED_BADGE in data.lower():
            # The badge sits just before the links of the listing it marks.
            self._badge_pending = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._current is not None:
            group, field, href = self._current
            text = " ".join(" ".join(self._text).split())
            self.groups.setdefault(group, {})[field] = (text, href)
            self._current = None


def parse_alert(html: str, received_at: datetime, site: Site) -> list[RawListing]:
    collector = _AnchorCollector()
    collector.feed(html)
    collector.close()

    listings: list[RawListing] = []
    for group, fields in collector.groups.items():
        if group in collector.broadened:
            logger.info(
                "%s block %s is a broadened-search suggestion, skipped", site, group
            )
            continue
        title, url = fields.get("type", ("", ""))
        if not title or not url:
            logger.info("%s block %s has no title link, skipped", site, group)
            continue
        price_text = fields.get("price", ("", ""))[0]
        try:
            listings.append(
                RawListing(
                    site=site,
                    url=url,
                    title=title,
                    rent_cc=_rent_cc(price_text),
                    surface_m2=_surface(fields.get("criteria", ("", ""))[0]),
                    city=_city(fields.get("location", ("", ""))[0]),
                    received_at=received_at,
                )
            )
        except ValidationError as exc:
            logger.warning("%s block %s is invalid, skipped: %s", site, group, exc)
    return listings


parse_seloger = partial(parse_alert, site=Site.SELOGER)
parse_logicimmo = partial(parse_alert, site=Site.LOGICIMMO)


def _rent_cc(text: str) -> int | None:
    """Rent from the price line, only when it says charges are included."""
    if "charges comprises" not in text.lower():
        return None
    match = _PRICE.search(text)
    if match is None:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    return int(digits) if digits else None


def _surface(text: str) -> float | None:
    match = _SURFACE.search(text)
    return float(match.group(1).replace(",", ".")) if match else None


def _city(text: str) -> str | None:
    """`La Perralière, Villeurbanne (69100)` -> `Villeurbanne`."""
    before_postcode = _POSTCODE.split(text)[0]
    city = before_postcode.split(",")[-1].strip()
    return city or None
