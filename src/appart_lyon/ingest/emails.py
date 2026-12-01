"""Route an alert email to its site's parser. Never raises: bad email, no listings."""

import email
import email.policy
import logging
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime

from appart_lyon.ingest.parsers import Parser
from appart_lyon.ingest.parsers.seloger import parse_logicimmo, parse_seloger
from appart_lyon.models import RawListing

logger = logging.getLogger(__name__)

# Sender domain (or parent domain) -> parser. Sites are added as their alerts arrive.
PARSERS: dict[str, Parser] = {
    "seloger.com": parse_seloger,
    "logic-immo.com": parse_logicimmo,
}


def listings_from_email(raw: bytes) -> list[RawListing]:
    try:
        message = email.message_from_bytes(raw, policy=email.policy.default)
        if not isinstance(message, EmailMessage):
            return []
        sender = parseaddr(str(message.get("From", "")))[1].lower()
        domain = sender.rpartition("@")[2]
        parser = _parser_for(domain)
        if parser is None:
            logger.info("email from %r ignored: not a known alert sender", domain)
            return []
        html = _html_body(message)
        if html is None:
            logger.info("email from %r has no HTML part, ignored", domain)
            return []
        return parser(html, _received_at(message))
    except Exception:
        logger.exception("email could not be parsed, skipped")
        return []


def _parser_for(domain: str) -> Parser | None:
    for known, parser in PARSERS.items():
        if domain == known or domain.endswith("." + known):
            return parser
    return None


def _html_body(message: EmailMessage) -> str | None:
    part = message.get_body(preferencelist=("html",))
    if part is None:
        return None
    content = part.get_content()
    return content if isinstance(content, str) else None


def _received_at(message: EmailMessage) -> datetime:
    header = message.get("Date")
    if header:
        try:
            parsed = parsedate_to_datetime(str(header))
        except (TypeError, ValueError):
            parsed = None
        if parsed is not None:
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.now(UTC)
