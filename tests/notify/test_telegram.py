import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from telegram import InlineKeyboardMarkup

from appart_lyon.models import ListingStatus, RawListing, Site
from appart_lyon.notify.telegram import TelegramNotifier, apply_status_callback
from appart_lyon.store import Store

OWNER = 123456
STRANGER = 999


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "listings.db") as opened:
        yield opened


def _notified_listing(store: Store) -> int:
    result = store.add(
        RawListing(
            site=Site.SELOGER,
            url="https://www.seloger.com/annonce/1",
            title="Studio",
            received_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
    )
    store.set_status(result.listing_id, ListingStatus.NOTIFIED)
    return result.listing_id


# --- Callbacks ----------------------------------------------------------------


def test_owner_marks_a_listing_contacted(store: Store) -> None:
    listing_id = _notified_listing(store)

    answer = apply_status_callback(f"st:{listing_id}:contacted", OWNER, OWNER, store)

    assert store.get(listing_id).status is ListingStatus.CONTACTED
    assert answer == "Marquée comme contactée"


def test_owner_dismisses_a_listing(store: Store) -> None:
    listing_id = _notified_listing(store)

    apply_status_callback(f"st:{listing_id}:dismissed", OWNER, OWNER, store)

    assert store.get(listing_id).status is ListingStatus.DISMISSED


def test_callback_from_another_chat_is_ignored(store: Store) -> None:
    listing_id = _notified_listing(store)

    answer = apply_status_callback(f"st:{listing_id}:contacted", STRANGER, OWNER, store)

    assert answer is None
    assert store.get(listing_id).status is ListingStatus.NOTIFIED


@pytest.mark.parametrize(
    "data",
    [
        "",
        "st:abc:contacted",
        "st:1:new",
        "st:1",
        "other:1:contacted",
        "st:42:contacted",
    ],
)
def test_malformed_or_unknown_callback_changes_nothing(store: Store, data: str) -> None:
    listing_id = _notified_listing(store)

    answer = apply_status_callback(data, OWNER, OWNER, store)

    assert answer == "Action inconnue"
    assert store.get(listing_id).status is ListingStatus.NOTIFIED


def test_not_allowed_change_is_explained(store: Store) -> None:
    listing_id = _notified_listing(store)
    store.set_status(listing_id, ListingStatus.DISMISSED)

    answer = apply_status_callback(f"st:{listing_id}:contacted", OWNER, OWNER, store)

    assert answer == "Déjà marquée : dismissed"
    assert store.get(listing_id).status is ListingStatus.DISMISSED


# --- Sending --------------------------------------------------------------------


class FakeBot:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def send_photo(self, **kwargs: Any) -> None:
        self.calls.append(("photo", kwargs))

    async def send_message(self, **kwargs: Any) -> None:
        self.calls.append(("message", kwargs))


def test_card_without_map_is_one_markdown_message_with_buttons() -> None:
    bot = FakeBot()
    keyboard = InlineKeyboardMarkup([])

    asyncio.run(TelegramNotifier(bot, OWNER).send_card("texte", keyboard, photo=None))

    assert [kind for kind, _ in bot.calls] == ["message"]
    kwargs = bot.calls[0][1]
    assert kwargs["chat_id"] == OWNER
    assert kwargs["text"] == "texte"
    assert kwargs["parse_mode"] == "MarkdownV2"
    assert kwargs["reply_markup"] is keyboard
    assert kwargs["disable_web_page_preview"] is True


def test_card_with_map_sends_the_photo_first() -> None:
    bot = FakeBot()

    asyncio.run(
        TelegramNotifier(bot, OWNER).send_card(
            "texte", InlineKeyboardMarkup([]), photo=b"PNG"
        )
    )

    assert [kind for kind, _ in bot.calls] == ["photo", "message"]
    assert bot.calls[0][1]["photo"] == b"PNG"
    assert bot.calls[0][1]["chat_id"] == OWNER


def test_plain_text_is_sent_without_markdown() -> None:
    bot = FakeBot()

    asyncio.run(TelegramNotifier(bot, OWNER).send_text("📊 Bilan : 3 envoyées."))

    assert bot.calls == [
        ("message", {"chat_id": OWNER, "text": "📊 Bilan : 3 envoyées."})
    ]
