"""Turn click-tracking links from alert emails into the real listing URL.

Only the tracker is called (one request, redirects not followed), so the listing
page itself is never loaded here. Any problem keeps the tracking link: the listing
still goes through, it just dedups less well across emails.
"""

import logging
from urllib.parse import urlsplit

import httpx

from appart_lyon.models import TRACKER_HOSTS

logger = logging.getLogger(__name__)

LISTING_DOMAINS = frozenset(
    {"seloger.com", "leboncoin.fr", "bienici.com", "pap.fr", "logic-immo.com"}
)


class RedirectResolver:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def resolve(self, url: str) -> str:
        if urlsplit(url).hostname not in TRACKER_HOSTS:
            return url
        try:
            response = self._client.get(url, follow_redirects=False, timeout=15)
        except httpx.HTTPError as exc:
            logger.warning("tracking link not resolved (%s), kept as is", exc)
            return url
        location = response.headers.get("location")
        if not response.is_redirect or not location:
            logger.warning(
                "tracking link answered %s, kept as is", response.status_code
            )
            return url
        target = str(response.url.join(location))
        if not _is_listing_host(urlsplit(target).hostname or ""):
            logger.warning("tracking link points off-site (%s), kept as is", target)
            return url
        return target


def _is_listing_host(host: str) -> bool:
    host = host.lower()
    return any(host == d or host.endswith("." + d) for d in LISTING_DOMAINS)
