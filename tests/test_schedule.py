from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from appart_lyon.schedule import heartbeat_due, heartbeat_text, is_active

PARIS = ZoneInfo("Europe/Paris")


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 2, hour, minute, tzinfo=PARIS)


@pytest.mark.parametrize(
    ("moment", "active"),
    [
        (_at(6, 59), False),
        (_at(7, 0), True),
        (_at(12, 0), True),
        (_at(23, 29), True),
        (_at(23, 30), False),
        (_at(2, 0), False),
    ],
)
def test_notifications_go_out_from_7_00_to_23_30_paris_time(
    moment: datetime, active: bool
) -> None:
    assert is_active(moment) is active


def test_active_hours_use_paris_time_whatever_the_input_zone() -> None:
    utc_6am = datetime(2026, 12, 2, 6, 0, tzinfo=ZoneInfo("UTC"))  # 07:00 Paris

    assert is_active(utc_6am) is True


def test_heartbeat_is_due_once_a_day_from_19_00() -> None:
    today = date(2026, 12, 2)

    assert heartbeat_due(_at(18, 59), last_sent=None) is False
    assert heartbeat_due(_at(19, 0), last_sent=None) is True
    assert heartbeat_due(_at(22, 0), last_sent=today) is False
    assert heartbeat_due(_at(19, 5), last_sent=today - timedelta(days=1)) is True


def test_heartbeat_text_gives_the_day_counts() -> None:
    text = heartbeat_text(
        {"emails_read": 47, "analysed": 12, "sent": 3, "parking_unknown": 5},
        last_email_at=_at(20, 0),
        now=_at(21, 0),
    )

    assert "47 alertes lues" in text
    assert "12 annonces analysées" in text
    assert "3 envoyées" in text
    assert "5 écartées faute de parking mentionné" in text
    assert "⚠️" not in text


def test_heartbeat_warns_when_no_email_for_24_hours() -> None:
    text = heartbeat_text(
        {}, last_email_at=_at(21, 0) - timedelta(hours=25), now=_at(21, 0)
    )

    assert "0 alertes lues" in text
    assert "⚠️ Aucun e-mail d'alerte depuis plus de 24 h" in text


def test_heartbeat_warns_when_no_email_was_ever_read() -> None:
    text = heartbeat_text({}, last_email_at=None, now=_at(21, 0))

    assert "⚠️ Aucun e-mail d'alerte" in text
