"""Rule-based extraction of listing facts from French listing text.

Every rule errs on the side of "unknown": a missed fact costs a half-score or an
exclusion, a wrong fact sends a bad listing or hides a good one.
"""

import re
import unicodedata
from collections.abc import Iterable

from appart_lyon.models import (
    Extra,
    ListingDetails,
    LocationHint,
    LocationPrecision,
    ParkingStatus,
)

_EVIDENCE_MAX_CHARS = 120
_MIN_SURFACE_M2 = 8.0
_MAX_SURFACE_M2 = 300.0
_MIN_RENT_EUR = 100
_MAX_RENT_EUR = 5000

# Clauses: listing texts pack unrelated facts into one sentence with commas.
_CLAUSE_SPLIT = re.compile(r"[.!?;\n•|,]+|\s[-–—]\s")


def normalize_text(text: str) -> str:
    """Lowercase, accent-free, apostrophes unified, whitespace collapsed."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    unified = stripped.replace("’", "'").replace("‘", "'")
    return " ".join(unified.lower().split())


def _clauses(*texts: str) -> list[str]:
    return [
        clause.strip()
        for text in texts
        for clause in _CLAUSE_SPLIT.split(text)
        if clause.strip()
    ]


def _any(patterns: Iterable[re.Pattern[str]], text: str) -> bool:
    return any(pattern.search(text) for pattern in patterns)


# --- Parking ---------------------------------------------------------------

_PARKING_ABSENT = tuple(
    re.compile(pattern)
    for pattern in (
        r"\b(?:sans|pas de|aucun|aucune)\s+(?:place\s+de\s+|emplacement\s+de\s+)?"
        r"(?:parking|stationnement|garage|box)\b",
        r"\b(?:parking|garage|stationnement)\s*:\s*(?:non|aucun|aucune|neant)\b",
        r"\bparking non (?:inclus|compris|fourni|disponible)\b",
    )
)
_PARKING_PRESENT = tuple(
    re.compile(pattern)
    for pattern in (
        r"\bplaces? de (?:parking|stationnement|garage)\b",
        r"\bemplacements? de (?:parking|stationnement)\b",
        r"\bparkings?\b",
        r"\bgarages?\b",
        r"\bbox\b",
        r"\bstationnement (?:privatif|prive|reserve|attribue)\b",
        r"\bcarport\b",
    )
)
# A clause mentioning parking with one of these is about parking elsewhere,
# optional, for bikes, or not parking at all ("box internet").
_PARKING_NOT_ON_PREMISES = tuple(
    re.compile(pattern)
    for pattern in (
        r"\bvelos?\b",
        r"\bbox (?:internet|fibre|wifi|tv|adsl)\b",
        r"\bproche\b",
        r"\bproximite\b",
        r"\ba cote\b",
        r"\bpres d",
        r"\bnon loin\b",
        r"\ba \d+ ?(?:m|min|minutes?|metres?)\b",
        r"\bpublics?\b",
        r"\brelais\b",
        r"\bpossibilite\b",
        r"\ben option\b",
        r"\ben supplement\b",
        r"\ben sus\b",
        r"\ba louer\b",
        r"\bpayant\b",
        r"\bdans la rue\b",
        r"\bfacile\b",
        r"\bvoisine?s?\b",
    )
)


def _evidence(clause: str) -> str:
    if len(clause) <= _EVIDENCE_MAX_CHARS:
        return clause
    return clause[: _EVIDENCE_MAX_CHARS - 1].rstrip() + "…"


def _parking(clauses: list[str]) -> tuple[ParkingStatus, str | None]:
    evidence: str | None = None
    for clause in clauses:
        normalized = normalize_text(clause)
        if _any(_PARKING_ABSENT, normalized):
            return ParkingStatus.NO, None
        if (
            evidence is None
            and _any(_PARKING_PRESENT, normalized)
            and not _any(_PARKING_NOT_ON_PREMISES, normalized)
        ):
            evidence = _evidence(clause)
    if evidence is None:
        return ParkingStatus.UNKNOWN, None
    return ParkingStatus.YES, evidence


# --- Furnished -------------------------------------------------------------

_UNFURNISHED = re.compile(
    r"\bnon[- ]meublee?s?\b|\b(?:location|logement|appartement|studio) vide\b"
)
_FURNISHED = re.compile(r"\bmeublee?s?\b")


def _furnished(text: str) -> bool | None:
    if _UNFURNISHED.search(text):
        return False
    if _FURNISHED.search(text):
        return True
    return None


# --- Numbers ---------------------------------------------------------------

# "1 050", "1.050" or "690".
_AMOUNT = r"(\d{1,2}[ .]\d{3}|\d{2,4})"
_EURO = r"(?:€|euros?\b|eur\b)"
_PER_MONTH = r"(?:\s*/\s*mois|\s*par mois)?"


def _to_int(raw: str) -> int:
    return int(raw.replace(" ", "").replace(".", ""))


_SURFACE = re.compile(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:m2\b|m\^2|metres? carres?)")


def _surface(text: str) -> float | None:
    for match in _SURFACE.finditer(text):
        value = float(match.group(1).replace(",", "."))
        if _MIN_SURFACE_M2 <= value <= _MAX_SURFACE_M2:
            return value
    return None


_RENT_INCLUDED = re.compile(
    rf"{_AMOUNT}\s*{_EURO}{_PER_MONTH}\s*"
    r"(?:cc\b|c\.c\b|toutes charges comprises|charges comprises|charges incluses"
    r"|tcc\b)"
)
_RENT_PLUS_CHARGES = re.compile(
    rf"{_AMOUNT}\s*{_EURO}?{_PER_MONTH}\s*(?:hc\b|hors charges)?\s*\+\s*"
    rf"{_AMOUNT}\s*{_EURO}?\s*(?:de\s+)?(?:provisions?\s+(?:sur|pour|de)\s+)?charges"
)
_RENT_THEN_CHARGES = re.compile(
    rf"(?:hc|hors charges)\s*:?\s*{_AMOUNT}\s*{_EURO}[^\d]{{0,40}}?"
    rf"\bcharges\s*:?\s*{_AMOUNT}\s*{_EURO}"
)


def _rent_cc(text: str) -> int | None:
    rent: int | None = None
    if match := _RENT_INCLUDED.search(text):
        rent = _to_int(match.group(1))
    elif match := _RENT_PLUS_CHARGES.search(text) or _RENT_THEN_CHARGES.search(text):
        rent = _to_int(match.group(1)) + _to_int(match.group(2))
    if rent is None or not _MIN_RENT_EUR <= rent <= _MAX_RENT_EUR:
        return None
    return rent


# --- DPE, floor, lift, extras ----------------------------------------------

_DPE = re.compile(
    r"\b(?:dpe|classe (?:energie|energetique)|diagnostic de performance energetique"
    r"|etiquette (?:energie|energetique)|performance energetique)"
    r"\s*(?::|=|-)?\s*(?:classe\s+)?([a-g])\b"
)


def _dpe(text: str) -> str | None:
    match = _DPE.search(text)
    return match.group(1).upper() if match else None


_GROUND_FLOOR = re.compile(r"\b(?:rdc|rez[- ]de[- ]chaussee)\b")
_NTH_FLOOR = re.compile(r"\b(\d{1,2})\s*(?:e|eme|er|ere|ieme|°)\s+etage\b")
_FLOOR_FIELD = re.compile(r"\betage\s*:?\s*(\d{1,2})\b")


def _floor(text: str) -> int | None:
    if _GROUND_FLOOR.search(text):
        return 0
    match = _NTH_FLOOR.search(text) or _FLOOR_FIELD.search(text)
    return int(match.group(1)) if match else None


_NO_LIFT = re.compile(r"\b(?:sans|pas d'\s*|pas de|aucun)\s*ascenseur\b")
_LIFT = re.compile(r"\bascenseur\b")


def _lift(text: str) -> bool | None:
    if _NO_LIFT.search(text):
        return False
    if _LIFT.search(text):
        return True
    return None


_EXTRAS = {
    Extra.BALCONY: re.compile(r"\bbalcons?\b"),
    Extra.TERRACE: re.compile(r"\bterrasses?\b"),
    Extra.QUIET: re.compile(r"\bcalme\b"),
    Extra.BRIGHT: re.compile(r"\b(?:lumineux|lumineuse|ensoleillee?)\b"),
}


def _extras(text: str) -> frozenset[Extra]:
    return frozenset(
        extra for extra, pattern in _EXTRAS.items() if pattern.search(text)
    )


# --- Location --------------------------------------------------------------

_STREET_TYPE = (
    r"(?i:rue|avenue|av\.|boulevard|bd|cours|place|chemin|allée|allee|impasse|quai"
    r"|route|montée|montee)"
)
_PARTICLE = r"(?:(?i:de la|de l['’]|du|des|de|d['’])\s*)?"
_PROPER_NAME = r"[A-ZÀ-Ý][\w'’\-]*(?:\s+[A-ZÀ-Ý][\w'’\-]*){0,3}"
_ADDRESS = re.compile(
    rf"\b(\d{{1,4}}(?:\s?(?i:bis|ter))?,?\s+{_STREET_TYPE}\s+{_PARTICLE}{_PROPER_NAME})"
)
_STREET = re.compile(rf"\b({_STREET_TYPE}\s+{_PARTICLE}{_PROPER_NAME})")

_NEIGHBOURHOODS = (
    "Part-Dieu",
    "Monplaisir",
    "Gerland",
    "Croix-Rousse",
    "Brotteaux",
    "Guillotière",
    "Jean Macé",
    "Confluence",
    "Vaise",
    "Gratte-Ciel",
    "Charpennes",
    "Montchat",
    "Sans Souci",
    "Mermoz",
    "Grange Blanche",
    "Bachut",
    "Saxe-Gambetta",
    "Ainay",
    "Perrache",
    "Villette",
    "Laënnec",
    "Parilly",
    "États-Unis",
    "Masséna",
    "Cordeliers",
    "Hôtel de Ville",
    "Vieux Lyon",
    "Tête d'Or",
    "Cusset",
    "Flachet",
    "Croix-Luizet",
    "Carré de Soie",
    "Grand Clément",
)
_NEIGHBOURHOOD_PATTERNS = tuple(
    (
        name,
        re.compile(
            r"\b"
            + "[- ]".join(
                re.escape(part) for part in re.split(r"[- ]", normalize_text(name))
            )
            + r"\b"
        ),
    )
    for name in _NEIGHBOURHOODS
)


def _location_hint(text: str, normalized: str) -> LocationHint | None:
    if match := _ADDRESS.search(text):
        return LocationHint(text=match.group(1), precision=LocationPrecision.ADDRESS)
    if match := _STREET.search(text):
        return LocationHint(text=match.group(1), precision=LocationPrecision.STREET)
    for name, pattern in _NEIGHBOURHOOD_PATTERNS:
        if pattern.search(normalized):
            return LocationHint(text=name, precision=LocationPrecision.NEIGHBOURHOOD)
    return None


# --- Entry point -------------------------------------------------------------


def extract_details(title: str, description: str) -> ListingDetails:
    """Read listing facts from its title and description (French)."""
    full_text = f"{title}\n{description}"
    normalized = normalize_text(full_text)
    parking, evidence = _parking(_clauses(title, description))
    return ListingDetails(
        parking=parking,
        parking_evidence=evidence,
        furnished=_furnished(normalized),
        surface_m2=_surface(normalized),
        rent_cc=_rent_cc(normalized),
        dpe=_dpe(normalized),
        floor=_floor(normalized),
        lift=_lift(normalized),
        extras=_extras(normalized),
        location_hint=_location_hint(full_text, normalized),
    )
