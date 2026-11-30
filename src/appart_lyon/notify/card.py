"""The listing card sent to Telegram (MarkdownV2) and its buttons. Pure functions."""

import re
from dataclasses import dataclass
from datetime import datetime

from telegram import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from appart_lyon.models import (
    Commute,
    GeoPoint,
    ListingDetails,
    ParkingStatus,
    RawListing,
    Site,
)
from appart_lyon.scoring import Score, ScoreComponent, effective_rent

# Telegram refuses copy-text buttons longer than this.
COPY_TEXT_LIMIT = 256

_MD_SPECIAL = re.compile(r"([_*\[\]()~`>#+\-=|{}.!\\])")
_PRE_SPECIAL = re.compile(r"([`\\])")

SITE_NAMES = {
    Site.LEBONCOIN: "Leboncoin",
    Site.SELOGER: "SeLoger",
    Site.BIENICI: "Bien'ici",
    Site.PAP: "PAP",
    Site.LOGICIMMO: "Logic-Immo",
}
_PARKING = {
    ParkingStatus.YES: "Parking ✅",
    ParkingStatus.NO: "Parking ❌",
    ParkingStatus.UNKNOWN: "Parking ?",
}


@dataclass(frozen=True, slots=True)
class CardData:
    listing_id: int
    raw: RawListing
    details: ListingDetails
    score: Score
    commute: Commute | None
    position: GeoPoint | None
    message: str
    details_verified: bool
    work_name: str
    centre_name: str


def escape_md(text: str) -> str:
    """Escape text for Telegram MarkdownV2, outside code blocks."""
    return _MD_SPECIAL.sub(r"\\\1", text)


def escape_pre(text: str) -> str:
    """Escape text for a MarkdownV2 ``` block."""
    return _PRE_SPECIAL.sub(r"\\\1", text)


def format_card(card: CardData, now: datetime) -> str:
    raw, details = card.raw, card.details
    title = " · ".join(part for part in (raw.title, raw.city) if part)
    lines = [f"🏠 *{card.score.total}/100* · {escape_md(title)}"]

    rent = effective_rent(raw, details)
    facts = [
        f"💶 {rent} € CC" if rent is not None else "💶 Loyer ?",
        f"🅿️ {_PARKING[details.parking]}",
        f"⚡ DPE {details.dpe or '?'}",
    ]
    if details.floor is not None:
        facts.append(f"🏢 {_floor(details.floor)}")
    lines.append(escape_md("  ".join(facts)))
    if details.parking_evidence:
        lines.append(escape_md(f"🅿️ « {details.parking_evidence} »"))

    lines.extend(escape_md(line) for line in _commute_lines(card))

    where = (
        f"Position ≈ {_distance(card.position.radius_m)}"
        if card.position
        else "Position inconnue"
    )
    lines.append(escape_md(f"📍 {where} · {SITE_NAMES[raw.site]} · {_age(raw, now)}"))

    if not card.details_verified:
        lines.append(escape_md("⚠️ Détails non vérifiés (annonce non ouverte)"))
    if card.score.missing:
        labels = ", ".join(_missing_label(m, card) for m in card.score.missing)
        lines.append(escape_md(f"⚠️ Manquant : {labels}"))

    lines.append("")
    lines.append(escape_md("✉️ Message (appuyer pour copier) :"))
    lines.append(f"```\n{escape_pre(card.message)}\n```")
    return "\n".join(lines)


def build_keyboard(listing_id: int, url: str, message: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton("Ouvrir l'annonce", url=url)]]
    if len(message) <= COPY_TEXT_LIMIT:
        rows.append(
            [
                InlineKeyboardButton(
                    "Copier le message", copy_text=CopyTextButton(message)
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                "Contacté ✅", callback_data=f"st:{listing_id}:contacted"
            ),
            InlineKeyboardButton(
                "Pas intéressé ❌", callback_data=f"st:{listing_id}:dismissed"
            ),
        ]
    )
    return InlineKeyboardMarkup(rows)


def _commute_lines(card: CardData) -> list[str]:
    commute = card.commute
    if commute is None or all(value is None for value in commute.model_dump().values()):
        return ["🚗 Trajets non calculés"]
    work, centre = card.work_name, card.centre_name
    return [
        f"🚗 {work} {_minutes(commute.car_to_work_offpeak_min)} (creuse) · "
        f"{_minutes(commute.car_to_work_peak_min)} (pointe 8h) · "
        f"retour {_minutes(commute.car_from_work_peak_min)}",
        f"🚋 TCL {work} {_minutes(commute.transit_to_work_min)} · "
        f"{centre} {_minutes(commute.transit_to_centre_min)}",
    ]


def _minutes(value: float | None) -> str:
    return "?" if value is None else f"{round(value)} min"


def _floor(floor: int) -> str:
    if floor == 0:
        return "RDC"
    return "1er étage" if floor == 1 else f"{floor}e étage"


def _distance(metres: int) -> str:
    return f"{metres} m" if metres < 1000 else f"{metres / 1000:g} km"


def _age(raw: RawListing, now: datetime) -> str:
    minutes = int((now - raw.received_at).total_seconds() // 60)
    if minutes < 1:
        return "à l'instant"
    if minutes < 60:
        return f"il y a {minutes} min"
    if minutes < 48 * 60:
        return f"il y a {minutes // 60} h"
    return f"il y a {minutes // (24 * 60)} j"


def _missing_label(component: ScoreComponent, card: CardData) -> str:
    return {
        ScoreComponent.RENT: "loyer",
        ScoreComponent.CAR_TO_WORK_PEAK: f"trajet voiture {card.work_name}",
        ScoreComponent.TRANSIT_TO_CENTRE: f"TCL {card.centre_name}",
        ScoreComponent.SURFACE: "surface",
        ScoreComponent.DPE: "DPE",
        ScoreComponent.TRANSIT_TO_WORK: f"TCL {card.work_name}",
        ScoreComponent.EXTRAS: "extras",
    }[component]
