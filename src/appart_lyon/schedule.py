"""When the bot talks: active hours and the daily 19:00 summary. Pure functions."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
ACTIVE_FROM = time(7, 0)
ACTIVE_UNTIL = time(23, 30)
HEARTBEAT_AT = time(19, 0)
SILENT_MAILBOX = timedelta(hours=24)


def is_active(now: datetime) -> bool:
    """Cards are sent from 07:00 to 23:30, Paris time; the rest waits."""
    local = now.astimezone(PARIS).time()
    return ACTIVE_FROM <= local < ACTIVE_UNTIL


def heartbeat_due(now: datetime, last_sent: date | None) -> bool:
    local = now.astimezone(PARIS)
    return local.time() >= HEARTBEAT_AT and last_sent != local.date()


def heartbeat_text(
    counts: dict[str, int], last_email_at: datetime | None, now: datetime
) -> str:
    lines = [
        "📊 Bilan du jour : "
        f"{counts.get('emails_read', 0)} alertes lues, "
        f"{counts.get('analysed', 0)} annonces analysées, "
        f"{counts.get('sent', 0)} envoyées.",
        f"🅿️ {counts.get('parking_unknown', 0)} écartées faute de parking mentionné.",
    ]
    if counts.get("errors"):
        lines.append(f"❗ {counts['errors']} erreurs d'analyse (voir logs/app.log).")
    if last_email_at is None:
        lines.append("⚠️ Aucun e-mail d'alerte lu pour l'instant : vérifier la boîte.")
    elif now - last_email_at > SILENT_MAILBOX:
        lines.append(
            "⚠️ Aucun e-mail d'alerte depuis plus de 24 h : vérifier la boîte et "
            "les alertes des sites."
        )
    return "\n".join(lines)
