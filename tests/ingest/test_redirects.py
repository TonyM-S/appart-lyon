from collections.abc import Iterator

import httpx
import pytest
import respx

from appart_lyon.ingest.redirects import RedirectResolver

TRACKER = "https://click.by.seloger.com/?qs=TOKEN"
LISTING = (
    "https://www.seloger.com/annonce/location/villeurbanne-69100/265XM17DC2AL"
    "?utm_source=crm-b2c&utm_content=adtype"
)


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mocked:
        yield mocked


@pytest.fixture
def resolver() -> Iterator[RedirectResolver]:
    with httpx.Client() as client:
        yield RedirectResolver(client)


def test_tracker_link_resolves_to_the_listing(
    router: respx.MockRouter, resolver: RedirectResolver
) -> None:
    route = router.get(TRACKER).mock(
        return_value=httpx.Response(302, headers={"Location": LISTING})
    )

    assert resolver.resolve(TRACKER) == LISTING
    assert route.call_count == 1


def test_direct_listing_link_makes_no_http_call(
    router: respx.MockRouter, resolver: RedirectResolver
) -> None:
    assert resolver.resolve(LISTING) == LISTING
    assert router.calls.call_count == 0


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="no redirect"),
        httpx.Response(302, headers={"Location": "https://evil.example/phish"}),
        httpx.Response(302, headers={"Location": "https://seloger.com.evil.example/x"}),
        httpx.Response(500),
    ],
)
def test_unusable_answer_keeps_the_tracker_link(
    router: respx.MockRouter, resolver: RedirectResolver, response: httpx.Response
) -> None:
    router.get(TRACKER).mock(return_value=response)

    assert resolver.resolve(TRACKER) == TRACKER


def test_network_error_keeps_the_tracker_link(
    router: respx.MockRouter, resolver: RedirectResolver
) -> None:
    router.get(TRACKER).mock(side_effect=httpx.ConnectError("down"))

    assert resolver.resolve(TRACKER) == TRACKER
