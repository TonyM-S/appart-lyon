from datetime import UTC, datetime, timedelta

from telegram import InlineKeyboardMarkup

from appart_lyon.models import (
    Commute,
    Extra,
    GeoPoint,
    ListingDetails,
    ParkingStatus,
    RawListing,
    Site,
)
from appart_lyon.notify.card import (
    COPY_TEXT_LIMIT,
    CardData,
    build_keyboard,
    escape_md,
    escape_pre,
    format_card,
)
from appart_lyon.scoring import Score, ScoreComponent

NOW = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
RAW = RawListing(
    site=Site.LEBONCOIN,
    url="https://www.leboncoin.fr/ad/locations/123",
    title="Studio meublé 34 m²",
    rent_cc=690,
    surface_m2=34,
    city="Bron",
    received_at=NOW - timedelta(minutes=4),
)
DETAILS = ListingDetails(
    parking=ParkingStatus.YES,
    parking_evidence="avec place de parking en sous-sol sécurisée",
    furnished=True,
    dpe="D",
    floor=2,
    extras=frozenset({Extra.BALCONY}),
)
COMMUTE = Commute(
    car_to_work_peak_min=21.4,
    car_to_work_offpeak_min=12,
    car_from_work_peak_min=19,
    transit_to_work_min=38,
    transit_to_centre_min=24,
)
SCORE = Score(total=87, components={}, missing=())
MESSAGE = "Bonjour,\n\nVotre studio m'intéresse. [à compléter]"


def _card(**overrides: object) -> CardData:
    fields: dict[str, object] = {
        "listing_id": 7,
        "raw": RAW,
        "details": DETAILS,
        "score": SCORE,
        "commute": COMMUTE,
        "position": GeoPoint(lat=45.73, lon=4.91, radius_m=300, label="Bron"),
        "message": MESSAGE,
        "details_verified": True,
        "work_name": "Travail",
        "centre_name": "Bellecour",
    }
    fields.update(overrides)
    return CardData(**fields)  # type: ignore[arg-type]


# --- Escaping -------------------------------------------------------------------


def test_every_markdown_v2_special_character_is_escaped() -> None:
    special = "_*[]()~`>#+-=|{}.!\\"

    escaped = escape_md(special)

    assert escaped == "".join("\\" + char for char in special)


def test_pre_block_escapes_only_backticks_and_backslashes() -> None:
    assert escape_pre("a.b `c` \\ d!") == "a.b \\`c\\` \\\\ d!"


# --- Complete card --------------------------------------------------------------


def test_complete_card_shows_every_fact() -> None:
    text = format_card(_card(), NOW)

    assert text.startswith("🏠 *87/100*")
    for expected in (
        "Studio meublé 34 m²",
        "Bron",
        "690 € CC",
        "Parking ✅",
        "DPE D",
        "2e étage",
        "« avec place de parking en sous\\-sol sécurisée »",
        "Travail 12 min \\(creuse\\) · 21 min \\(pointe 8h\\) · retour 19 min",
        "TCL Travail 38 min · Bellecour 24 min",
        "Position ≈ 300 m · Leboncoin · il y a 4 min",
    ):
        assert expected in text, expected
    assert "⚠️" not in text


def test_message_is_in_a_copyable_pre_block() -> None:
    text = format_card(_card(message="Prix `spécial` ici."), NOW)

    assert text.endswith("```\nPrix \\`spécial\\` ici.\n```")


def test_user_text_cannot_break_the_markup() -> None:
    raw = RAW.model_copy(update={"title": "*Super* [T2] _rare_!", "city": "Lyon (3e)"})

    text = format_card(_card(raw=raw), NOW)

    assert "\\*Super\\* \\[T2\\] \\_rare\\_\\!" in text
    assert "Lyon \\(3e\\)" in text


def test_ground_floor_and_age_in_hours() -> None:
    details = DETAILS.model_copy(update={"floor": 0})
    raw = RAW.model_copy(update={"received_at": NOW - timedelta(hours=3, minutes=5)})

    text = format_card(_card(raw=raw, details=details), NOW)

    assert "RDC" in text
    assert "il y a 3 h" in text


# --- Degraded card -------------------------------------------------------------


def test_degraded_card_flags_what_is_missing() -> None:
    score = Score(
        total=61,
        components={},
        missing=(ScoreComponent.CAR_TO_WORK_PEAK, ScoreComponent.DPE),
    )
    details = ListingDetails(parking=ParkingStatus.YES)
    raw = RAW.model_copy(update={"rent_cc": None, "surface_m2": None, "city": None})

    text = format_card(
        _card(
            raw=raw,
            details=details,
            score=score,
            commute=None,
            position=None,
            details_verified=False,
        ),
        NOW,
    )

    assert "🏠 *61/100*" in text
    assert "Loyer ?" in text
    assert "Trajets non calculés" in text
    assert "Position inconnue" in text
    assert "Détails non vérifiés" in text
    assert "Manquant : trajet voiture Travail, DPE" in text
    assert "DPE" in text


def test_partial_commute_shows_question_marks() -> None:
    text = format_card(_card(commute=Commute(car_to_work_peak_min=20)), NOW)

    assert "Travail ? \\(creuse\\) · 20 min \\(pointe 8h\\) · retour ?" in text


# --- Keyboard -------------------------------------------------------------------


def _buttons(markup: InlineKeyboardMarkup) -> list[tuple[str, object]]:
    return [
        (button.text, button.url or button.callback_data or button.copy_text)
        for row in markup.inline_keyboard
        for button in row
    ]


def test_keyboard_has_open_copy_and_status_buttons() -> None:
    buttons = _buttons(build_keyboard(7, str(RAW.url), "court"))

    assert buttons[0] == (
        "Ouvrir l'annonce",
        "https://www.leboncoin.fr/ad/locations/123",
    )
    assert buttons[1][0] == "Copier le message"
    assert ("Contacté ✅", "st:7:contacted") in buttons
    assert ("Pas intéressé ❌", "st:7:dismissed") in buttons


def test_copy_button_is_left_out_when_the_message_is_too_long() -> None:
    long_message = "x" * (COPY_TEXT_LIMIT + 1)

    labels = [
        text for text, _ in _buttons(build_keyboard(7, str(RAW.url), long_message))
    ]

    assert "Copier le message" not in labels
