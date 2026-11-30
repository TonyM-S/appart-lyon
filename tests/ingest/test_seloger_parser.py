import email
from datetime import UTC, datetime
from pathlib import Path

from appart_lyon.ingest.parsers.seloger import parse_seloger
from appart_lyon.models import Site

FIXTURES = Path(__file__).parents[1] / "fixtures" / "emails"
RECEIVED = datetime(2026, 11, 30, 20, 4, tzinfo=UTC)


def _block(n: str, *, price: str, kind: str, criteria: str, location: str) -> str:
    def anchor(field: str, text: str) -> str:
        return (
            f'<a href="https://click.by.seloger.com/?qs={field}{n}" '
            f'name="ad{field}{n}"><span><strong>{text}</strong></span></a>'
        )

    return (
        anchor("price", price)
        + anchor("type", kind)
        + anchor("criteria", criteria)
        + anchor("location", location)
    )


def _fixture_html() -> str:
    message = email.message_from_bytes((FIXTURES / "seloger_alert_1.eml").read_bytes())
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            assert isinstance(payload, bytes)
            return payload.decode("utf-8")
    raise AssertionError("fixture has no HTML part")


def test_broadened_search_suggestion_is_skipped() -> None:
    # The real alert's only listing carries the "Recherche élargie" badge: it does
    # not match the saved search (so not its parking filter either).
    assert parse_seloger(_fixture_html(), RECEIVED) == []


def test_only_the_broadened_block_is_skipped() -> None:
    html = (
        _block(
            "1_1",
            price="650 €/mois charges comprises",
            kind="Studio meublé",
            criteria="1 pièce · 31 m²",
            location="Bron (69500)",
        )
        + "<span> Recherche élargie </span>"
        + _block(
            "2_1",
            price="700 €/mois charges comprises",
            kind="T2 meublé",
            criteria="2 pièces · 40 m²",
            location="Vénissieux (69200)",
        )
    )

    assert [x.city for x in parse_seloger(html, RECEIVED)] == ["Bron"]


def test_real_alert_fields_are_read() -> None:
    html = _fixture_html().replace("Recherche élargie", "")
    listings = parse_seloger(html, RECEIVED)

    assert len(listings) == 1
    listing = listings[0]
    assert listing.site is Site.SELOGER
    assert listing.title == "Chambre en colocation appartement meublé"
    assert listing.rent_cc == 507
    assert listing.surface_m2 == 70
    assert listing.city == "Villeurbanne"
    assert listing.url.host == "click.by.seloger.com"
    assert listing.received_at == RECEIVED


def test_several_listings_in_one_email_are_all_read() -> None:
    html = _block(
        "1_1",
        price="690 €/mois charges comprises",
        kind="Appartement meublé",
        criteria="2 pièces · 34 m²",
        location="Monplaisir, Lyon 8ème (69008)",
    ) + _block(
        "2_1",
        price="1\N{NARROW NO-BREAK SPACE}050 €/mois charges comprises",
        kind="Maison",
        criteria="4 pièces · 92,5 m²",
        location="Bron (69500)",
    )

    listings = parse_seloger(html, RECEIVED)

    assert [(x.rent_cc, x.surface_m2, x.city) for x in listings] == [
        (690, 34, "Lyon 8ème"),
        (1050, 92.5, "Bron"),
    ]


def test_rent_without_charges_is_left_unknown() -> None:
    html = _block(
        "1_1",
        price="600 €/mois hors charges",
        kind="Studio meublé",
        criteria="1 pièce · 31 m²",
        location="Villeurbanne (69100)",
    )

    (listing,) = parse_seloger(html, RECEIVED)

    assert listing.rent_cc is None


def test_missing_criteria_and_location_still_give_a_listing() -> None:
    html = (
        '<a href="https://click.by.seloger.com/?qs=X" name="adtype1_1">Studio</a>'
        '<a href="https://click.by.seloger.com/?qs=Y" name="adprice1_1">'
        "640 € charges comprises</a>"
    )

    (listing,) = parse_seloger(html, RECEIVED)

    assert (listing.title, listing.rent_cc, listing.surface_m2, listing.city) == (
        "Studio",
        640,
        None,
        None,
    )


def test_block_without_a_title_is_skipped() -> None:
    html = (
        '<a href="https://click.by.seloger.com/?qs=Y" name="adprice1_1">'
        "640 € charges comprises</a>"
    )

    assert parse_seloger(html, RECEIVED) == []


def test_marketing_email_without_listings_gives_nothing() -> None:
    assert parse_seloger("<p>Nouvelle recherche sauvegardée</p>", RECEIVED) == []
