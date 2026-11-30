"""Read new alert emails from the dedicated mailbox, without changing anything in it.

The mailbox is opened read-only and messages are fetched with `BODY.PEEK`, so the
owner can read the alerts in Gmail too. Progress is tracked with IMAP UIDs (see
`MailboxCursor`), not with the "seen" flag.
"""

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from appart_lyon.models import MailboxCursor

__all__ = ["ImapConnection", "MailMessage", "Mailbox", "MailboxCursor"]

logger = logging.getLogger(__name__)


class ImapConnection(Protocol):
    """The part of `imaplib.IMAP4` used here."""

    def select(
        self, mailbox: str = ..., readonly: bool = ...
    ) -> tuple[str, list[bytes | None]]: ...

    def response(self, code: str) -> tuple[str, list[Any]]: ...

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]: ...


@dataclass(frozen=True, slots=True)
class MailMessage:
    uid: int
    raw: bytes
    cursor: MailboxCursor
    """Cursor to save once this message has been handled."""


class Mailbox:
    def __init__(self, connection: ImapConnection, folder: str = "INBOX") -> None:
        self._conn = connection
        self._folder = folder

    def new_messages(self, cursor: MailboxCursor | None) -> list[MailMessage]:
        """Messages received after `cursor`, oldest first."""
        status, _ = self._conn.select(self._folder, readonly=True)
        if status != "OK":
            raise ConnectionError(f"cannot open {self._folder}: {status}")
        uidvalidity = self._uidvalidity()
        last_uid = 0
        if cursor is not None and cursor.uidvalidity == uidvalidity:
            last_uid = cursor.last_uid
        elif cursor is not None:
            logger.warning(
                "mailbox UIDVALIDITY changed (%s -> %s): reading from the start",
                cursor.uidvalidity,
                uidvalidity,
            )

        status, data = self._conn.uid("SEARCH", f"UID {last_uid + 1}:*")
        if status != "OK":
            raise ConnectionError(f"UID SEARCH failed: {status}")
        found = data[0] if data else b""
        uids = sorted(
            int(token) for token in _as_bytes(found).split() if int(token) > last_uid
        )

        messages: list[MailMessage] = []
        for uid in uids:
            raw = self._fetch(uid)
            if raw is None:
                # Stop here: the cursor must not move past an email not read yet.
                logger.warning("message UID %s could not be fetched, retry later", uid)
                break
            messages.append(MailMessage(uid, raw, MailboxCursor(uidvalidity, uid)))
        return messages

    def _uidvalidity(self) -> int:
        _, data = self._conn.response("UIDVALIDITY")
        value = data[0] if data else None
        if value is None:
            raise ConnectionError("server did not report UIDVALIDITY")
        return int(value)

    def _fetch(self, uid: int) -> bytes | None:
        status, data = self._conn.uid("FETCH", str(uid), "(BODY.PEEK[])")
        if status != "OK":
            return None
        for item in data:
            if isinstance(item, tuple) and len(item) == 2:
                return _as_bytes(item[1])
        return None


def _as_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if value is None:
        return b""
    return str(value).encode()
