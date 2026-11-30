import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from appart_lyon.config import ConfigError, MessageConfig, load_config
from appart_lyon.message import render_message
from appart_lyon.models import ListingDetails, RawListing

EXAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "config.example.yaml"
TEMPLATE = "Bonjour,\n\nVotre {bien} m'intéresse.\n\n{dossier}\n\nCordialement"
DOSSIER_URL = "https://www.dossierfacile.logement.gouv.fr/file/abc123"


def _raw(**overrides: object) -> RawListing:
    fields: dict[str, object] = {
        "site": "leboncoin",
        "url": "https://www.leboncoin.fr/ad/locations/123",
        "title": "Studio meublé avec parking",
        "rent_cc": 690,
        "surface_m2": 32,
        "city": "Bron",
        "received_at": datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    }
    fields.update(overrides)
    return RawListing.model_validate(fields)


def _config(template: str = TEMPLATE, dossier_url: str | None = None) -> MessageConfig:
    return MessageConfig.model_validate(
        {"template": template, "dossier_url": dossier_url}
    )


def test_listing_facts_fill_the_template() -> None:
    text = render_message(_raw(), ListingDetails(), _config())

    assert "Votre studio de 32 m² à Bron m'intéresse." in text


def test_text_surface_overrides_email_surface() -> None:
    text = render_message(_raw(), ListingDetails(surface_m2=31.5), _config())

    assert "studio de 31,5 m² à Bron" in text


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"surface_m2": None}, "Votre studio à Bron m'intéresse."),
        ({"city": None}, "Votre studio de 32 m² m'intéresse."),
        ({"surface_m2": None, "city": None}, "Votre studio m'intéresse."),
    ],
)
def test_missing_facts_still_read_correctly(
    overrides: dict[str, object], expected: str
) -> None:
    text = render_message(_raw(**overrides), ListingDetails(), _config())

    assert expected in text


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("Studio meublé", "studio"),
        ("T2 meublé lumineux", "T2"),
        ("Appartement F3", "T3"),
        ("T1 bis avec parking", "T1 bis"),
        ("Appartement meublé", "appartement"),
        ("Duplex au calme", "duplex"),
        ("Location meublée Bron", "logement"),
    ],
)
def test_property_kind_from_title(title: str, kind: str) -> None:
    text = render_message(
        _raw(title=title, surface_m2=None, city=None), ListingDetails(), _config()
    )

    assert f"Votre {kind} m'intéresse." in text


def test_dossier_link_is_included_when_set() -> None:
    text = render_message(_raw(), ListingDetails(), _config(dossier_url=DOSSIER_URL))

    assert DOSSIER_URL in text


def test_empty_dossier_link_leaves_no_gap() -> None:
    text = render_message(_raw(), ListingDetails(), _config())

    assert "dossier" not in text.lower()
    assert "\n\n\n" not in text
    assert (
        text == "Bonjour,\n\nVotre studio de 32 m² à Bron m'intéresse.\n\nCordialement"
    )


@pytest.mark.parametrize(
    ("template", "error"),
    [
        ("Votre {bein} m'intéresse", "bein"),
        ("Votre {bien} m'intéresse {", "braces"),
        ("Votre {bien[0]} m'intéresse", "bien[0]"),
    ],
)
def test_invalid_template_is_rejected(template: str, error: str) -> None:
    with pytest.raises(ValueError, match=re.escape(error)):
        _config(template=template)


def test_invalid_template_in_config_file_is_a_config_error(tmp_path: Path) -> None:
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8").replace(
        "Votre {bien}", "Votre {bein}"
    )
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match="bein"):
        load_config(path)


def test_example_template_renders_cleanly() -> None:
    config = load_config(EXAMPLE_CONFIG).message

    text = render_message(_raw(), ListingDetails(), config)

    assert "[à compléter]" in text
    assert "{" not in text
    assert "}" not in text
    assert "studio de 32 m² à Bron" in text
