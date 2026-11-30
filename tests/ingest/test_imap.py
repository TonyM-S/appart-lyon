from appart_lyon.ingest.imap import Mailbox, MailboxCursor


class FakeImap:
    """Just enough of imaplib.IMAP4 for Mailbox."""

    def __init__(
        self, uidvalidity: int = 42, messages: dict[int, bytes] | None = None
    ) -> None:
        self.uidvalidity = uidvalidity
        self.messages = (
            messages if messages is not None else {5: b"five", 7: b"seven", 9: b"nine"}
        )
        self.selected: tuple[str, bool] | None = None
        self.fetch_items: list[str] = []

    def select(
        self, mailbox: str = "INBOX", readonly: bool = False
    ) -> tuple[str, list[bytes | None]]:
        self.selected = (mailbox, readonly)
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code: str) -> tuple[str, list[bytes | None]]:
        assert code == "UIDVALIDITY"
        return code, [str(self.uidvalidity).encode()]

    def uid(self, command: str, *args: str | None) -> tuple[str, list[object]]:
        if command == "SEARCH":
            criteria = args[-1]
            assert isinstance(criteria, str)
            start = int(criteria.split()[1].split(":")[0])
            found = [u for u in sorted(self.messages) if u >= start]
            # IMAP: "N:*" always matches the highest UID, even one below N.
            if not found and self.messages:
                found = [max(self.messages)]
            return "OK", [" ".join(map(str, found)).encode()]
        if command == "FETCH":
            uid, items = args[0], args[1]
            assert isinstance(uid, str)
            assert isinstance(items, str)
            self.fetch_items.append(items)
            body = self.messages[int(uid)]
            header = f"1 (UID {uid} BODY[] {{{len(body)}}}".encode()
            return "OK", [(header, body), b")"]
        raise AssertionError(command)


def test_first_run_reads_every_message_read_only() -> None:
    imap = FakeImap()

    batch = Mailbox(imap).new_messages(None)

    assert [m.uid for m in batch] == [5, 7, 9]
    assert [m.raw for m in batch] == [b"five", b"seven", b"nine"]
    assert imap.selected == ("INBOX", True)
    assert all("PEEK" in items for items in imap.fetch_items)


def test_only_messages_after_the_cursor_are_read() -> None:
    batch = Mailbox(FakeImap()).new_messages(MailboxCursor(uidvalidity=42, last_uid=5))

    assert [m.uid for m in batch] == [7, 9]
    assert batch[-1].cursor == MailboxCursor(uidvalidity=42, last_uid=9)


def test_nothing_new_gives_an_empty_batch() -> None:
    batch = Mailbox(FakeImap()).new_messages(MailboxCursor(uidvalidity=42, last_uid=9))

    assert batch == []


def test_changed_uidvalidity_restarts_from_the_beginning() -> None:
    batch = Mailbox(FakeImap(uidvalidity=99)).new_messages(
        MailboxCursor(uidvalidity=42, last_uid=9)
    )

    assert [m.uid for m in batch] == [5, 7, 9]
    assert batch[0].cursor.uidvalidity == 99


def test_failed_fetch_stops_the_batch_so_the_email_is_read_next_time() -> None:
    imap = FakeImap()
    real_uid = imap.uid

    def flaky(command: str, *args: str | None) -> tuple[str, list[object]]:
        if command == "FETCH" and args[0] == "7":
            return "NO", [b"try again"]
        return real_uid(command, *args)

    imap.uid = flaky  # type: ignore[method-assign]

    batch = Mailbox(imap).new_messages(None)

    assert [m.uid for m in batch] == [5]


def test_empty_mailbox_gives_an_empty_batch() -> None:
    assert Mailbox(FakeImap(messages={})).new_messages(None) == []
