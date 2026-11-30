"""Generic landlord message built from the configured template."""

import re

from appart_lyon.config import MessageConfig
from appart_lyon.enrich.extract import normalize_text
from appart_lyon.models import ListingDetails, RawListing
from appart_lyon.scoring import effective_surface

_DOSSIER_SENTENCE = "Mon dossier complet et vérifié est consultable ici : {url}"
_DEFAULT_KIND = "logement"
# Checked in order: the first match names the property.
_KINDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bstudio\b"), "studio"),
    (re.compile(r"\b[tf]1 ?bis\b"), "T1 bis"),
    (re.compile(r"\b[tf]([1-6])\b"), "T{0}"),
    (re.compile(r"\bduplex\b"), "duplex"),
    (re.compile(r"\bloft\b"), "loft"),
    (re.compile(r"\bmaison\b"), "maison"),
    (re.compile(r"\bappartement\b"), "appartement"),
)
_BLANK_LINES = re.compile(r"\n{3,}")


def _kind(title: str) -> str:
    normalized = normalize_text(title)
    for pattern, label in _KINDS:
        if match := pattern.search(normalized):
            return label.format(*match.groups())
    return _DEFAULT_KIND


def _format_surface(surface: float) -> str:
    return f"{surface:g}".replace(".", ",")


def _describe_property(raw: RawListing, details: ListingDetails) -> str:
    parts = [_kind(raw.title)]
    surface = effective_surface(raw, details)
    if surface is not None:
        parts.append(f"de {_format_surface(surface)} m²")
    if raw.city:
        parts.append(f"à {raw.city}")
    return " ".join(parts)


def render_message(
    raw: RawListing, details: ListingDetails, config: MessageConfig
) -> str:
    """Fill the template; empty parts leave no gap behind."""
    dossier = (
        _DOSSIER_SENTENCE.format(url=config.dossier_url) if config.dossier_url else ""
    )
    text = config.template.format(
        bien=_describe_property(raw, details), dossier=dossier
    )
    lines = "\n".join(line.rstrip() for line in text.splitlines())
    return _BLANK_LINES.sub("\n\n", lines).strip()
