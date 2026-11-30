import pytest

from appart_lyon.enrich.extract import extract_details
from appart_lyon.models import Extra, LocationPrecision, ParkingStatus

# --- Parking --------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Studio meublé avec place de parking en sous-sol sécurisée.",
        "Parking privatif inclus dans le loyer.",
        "Le logement dispose d'un garage fermé.",
        "Vendu avec un box fermé au sous-sol",
        "Stationnement privatif dans la résidence.",
        "Parking : oui",
        "Résidence calme, proche commerces, parking.",
        "Emplacement de parking extérieur attribué.",
        "PLACE DE PARKING COUVERTE",
    ],
)
def test_parking_present(text: str) -> None:
    details = extract_details("Studio meublé", text)

    assert details.parking is ParkingStatus.YES
    assert details.parking_evidence is not None
    assert "park" in details.parking_evidence.lower() or any(
        word in details.parking_evidence.lower()
        for word in ("garage", "box", "stationnement")
    )


@pytest.mark.parametrize(
    "text",
    [
        "Pas de parking.",
        "Logement sans parking, stationnement dans la rue.",
        "Aucune place de stationnement.",
        "Parking : non",
        "Parking non inclus.",
    ],
)
def test_parking_explicitly_absent(text: str) -> None:
    assert extract_details("Studio", text).parking is ParkingStatus.NO


@pytest.mark.parametrize(
    "text",
    [
        "Stationnement facile dans la rue.",
        "Parking possible en supplément à 50 m.",
        "Proche parking public et métro.",
        "Possibilité de louer un parking dans la résidence voisine.",
        "Stationnement gratuit dans le quartier.",
        "Box internet fibre incluse.",
        "Garage à vélos dans la cour.",
        "Parking vélo sécurisé.",
        "À 5 minutes du parc relais.",
        "Bel appartement lumineux au 3e étage.",
    ],
)
def test_parking_traps_are_unknown(text: str) -> None:
    details = extract_details("Studio", text)

    assert details.parking is ParkingStatus.UNKNOWN
    assert details.parking_evidence is None


def test_explicit_absence_wins_over_a_positive_mention() -> None:
    text = "Pas de parking pour ce lot. Garage fermé disponible pour le T3 voisin."

    assert extract_details("Studio", text).parking is ParkingStatus.NO


def test_parking_found_in_title() -> None:
    details = extract_details("Studio meublé 32 m² avec parking", "")

    assert details.parking is ParkingStatus.YES


def test_evidence_is_the_original_clause_trimmed() -> None:
    text = "Charmant studio. Place de parking en sous-sol sécurisée, accès badge !"

    details = extract_details("Studio", text)

    assert details.parking_evidence == "Place de parking en sous-sol sécurisée"


# --- Furnished ------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "text", "expected"),
    [
        ("Studio meublé", "", True),
        ("T1 MEUBLE", "", True),
        ("Studio", "Location meublée, entièrement équipée.", True),
        ("Studio non meublé", "", False),
        ("Studio", "Location vide.", False),
        ("Studio", "Cuisine équipée.", None),
    ],
)
def test_furnished(title: str, text: str, expected: bool | None) -> None:
    assert extract_details(title, text).furnished is expected


# --- Surface --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Studio de 32 m² refait à neuf", 32.0),
        ("Surface : 31,5 m2", 31.5),
        ("Appartement 45m2", 45.0),
        ("Superficie 28 mètres carrés", 28.0),
        ("Cave de 3 m², studio de 30 m²", 30.0),
        ("Résidence de 2000 m² de jardin", None),
        ("Aucune surface", None),
    ],
)
def test_surface(text: str, expected: float | None) -> None:
    assert extract_details("Studio", text).surface_m2 == expected


# --- Rent -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Loyer : 690 € charges comprises", 690),
        ("Loyer 720€ CC", 720),
        ("1 050 € charges incluses", 1050),
        ("650 € + 60 € de charges", 710),
        ("Loyer hors charges 600 €, charges 45 €", 645),
        ("Loyer 650 €/mois + 50 € de provisions sur charges", 700),
        ("Loyer 650 € hors charges", None),
        ("Dépôt de garantie 1300 €", None),
    ],
)
def test_rent_charges_included(text: str, expected: int | None) -> None:
    assert extract_details("Studio", text).rent_cc == expected


# --- DPE ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DPE : D", "D"),
        ("DPE classe E", "E"),
        ("Classe énergie : C", "C"),
        ("Diagnostic de performance énergétique : B.", "B"),
        ("Étiquette énergie G", "G"),
        ("DPE en cours", None),
        ("DPE vierge", None),
        ("Classe A de l'immeuble", None),
    ],
)
def test_dpe(text: str, expected: str | None) -> None:
    assert extract_details("Studio", text).dpe == expected


# --- Floor and lift -------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "floor", "lift"),
    [
        ("Situé au 3e étage avec ascenseur", 3, True),
        ("Au 2ème étage sans ascenseur", 2, False),
        ("1er étage", 1, None),
        ("Rez-de-chaussée sur cour", 0, None),
        ("RDC", 0, None),
        ("Étage : 4", 4, None),
        ("Pas d'ascenseur", None, False),
        ("Quartier vivant", None, None),
    ],
)
def test_floor_and_lift(text: str, floor: int | None, lift: bool | None) -> None:
    details = extract_details("Studio", text)

    assert details.floor == floor
    assert details.lift is lift


# --- Extras ---------------------------------------------------------------


def test_extras() -> None:
    text = "Très lumineux, au calme, avec balcon et petite terrasse."

    details = extract_details("Studio", text)

    assert details.extras == {
        Extra.BALCONY,
        Extra.TERRACE,
        Extra.QUIET,
        Extra.BRIGHT,
    }


def test_no_extras() -> None:
    assert extract_details("Studio", "Cuisine équipée.").extras == frozenset()


# --- Location hint --------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "precision", "fragment"),
    [
        (
            "Situé 12 rue Paul Bert, proche métro.",
            LocationPrecision.ADDRESS,
            "12 rue Paul Bert",
        ),
        (
            "Au 3 bis avenue Jean Jaurès.",
            LocationPrecision.ADDRESS,
            "3 bis avenue Jean Jaurès",
        ),
        (
            "Rue de la République, à deux pas du centre.",
            LocationPrecision.STREET,
            "Rue de la République",
        ),
        (
            "Dans le quartier Monplaisir, au calme.",
            LocationPrecision.NEIGHBOURHOOD,
            "Monplaisir",
        ),
        ("Proche Part-Dieu.", LocationPrecision.NEIGHBOURHOOD, "Part-Dieu"),
        ("Joli studio refait.", None, None),
    ],
)
def test_location_hint(
    text: str, precision: LocationPrecision | None, fragment: str | None
) -> None:
    hint = extract_details("Studio", text).location_hint

    if precision is None:
        assert hint is None
    else:
        assert hint is not None
        assert hint.precision is precision
        assert hint.text == fragment


def test_most_precise_location_wins() -> None:
    text = "Quartier Monplaisir. Adresse : 8 rue Saint-Maurice."

    hint = extract_details("Studio", text).location_hint

    assert hint is not None
    assert hint.precision is LocationPrecision.ADDRESS


# --- Robustness -----------------------------------------------------------


def test_empty_input_gives_all_unknown() -> None:
    details = extract_details("", "")

    assert details.parking is ParkingStatus.UNKNOWN
    assert details.furnished is None
    assert details.surface_m2 is None
    assert details.rent_cc is None
    assert details.dpe is None
    assert details.floor is None
    assert details.lift is None
    assert details.extras == frozenset()
    assert details.location_hint is None
