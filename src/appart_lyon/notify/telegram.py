"""Send cards to the owner and handle the status buttons.

Only the owner's chat is accepted: a button pressed from any other chat is
ignored. `/chatid` answers anyone with their chat id, to fill `TELEGRAM_CHAT_ID`.
"""

import logging
from typing import Any, Protocol

from telegram import InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from appart_lyon.models import ListingStatus
from appart_lyon.store import InvalidTransitionError, ListingNotFoundError, Store

logger = logging.getLogger(__name__)

_STATUS_ANSWERS = {
    ListingStatus.CONTACTED: "Marquée comme contactée",
    ListingStatus.DISMISSED: "Marquée comme pas intéressante",
}


class BotLike(Protocol):
    async def send_photo(self, **kwargs: Any) -> Any: ...

    async def send_message(self, **kwargs: Any) -> Any: ...


class TelegramNotifier:
    def __init__(self, bot: BotLike, chat_id: int) -> None:
        self._bot = bot
        self._chat_id = chat_id

    async def send_card(
        self, text: str, keyboard: InlineKeyboardMarkup, photo: bytes | None
    ) -> None:
        if photo is not None:
            await self._bot.send_photo(chat_id=self._chat_id, photo=photo)
        await self._bot.send_message(
            chat_id=self._chat_id,
            text=text,
            parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )

    async def send_text(self, text: str) -> None:
        await self._bot.send_message(chat_id=self._chat_id, text=text)


def apply_status_callback(
    data: str, chat_id: int, owner_chat_id: int, store: Store
) -> str | None:
    """Apply a status button press. Returns the text to show, `None` to stay silent."""
    if chat_id != owner_chat_id:
        logger.warning("button press from chat %s ignored (not the owner)", chat_id)
        return None
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "st" or not parts[1].isdigit():
        return "Action inconnue"
    try:
        status = ListingStatus(parts[2])
    except ValueError:
        return "Action inconnue"
    if status not in _STATUS_ANSWERS:
        return "Action inconnue"
    listing_id = int(parts[1])
    try:
        store.set_status(listing_id, status)
    except ListingNotFoundError:
        return "Action inconnue"
    except InvalidTransitionError:
        return f"Déjà marquée : {store.get(listing_id).status.value}"
    return _STATUS_ANSWERS[status]


def build_application(token: str, owner_chat_id: int, store: Store) -> Application:
    """Telegram application with the button and `/chatid` handlers (long polling)."""
    application = Application.builder().token(token).build()

    async def on_button(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.data is None:
            return
        chat = update.effective_chat
        chat_id = chat.id if chat is not None else query.from_user.id
        answer = apply_status_callback(query.data, chat_id, owner_chat_id, store)
        await query.answer(answer)

    async def on_chatid(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        chat = update.effective_chat
        if chat is not None and update.message is not None:
            await update.message.reply_text(f"Chat id : {chat.id}")

    application.add_handler(CallbackQueryHandler(on_button))
    application.add_handler(CommandHandler(["chatid", "start"], on_chatid))
    return application
