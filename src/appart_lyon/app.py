"""Entry point: `uv run appart-lyon`, started at login by Task Scheduler.

One process: Telegram long polling (buttons, `/chatid`) plus a scan every 5
minutes. All blocking work (IMAP, browser, HTTP, its own SQLite connection) runs
on a single worker thread, so the Playwright browser and that connection always
stay on the thread that created them. Cards go out from 07:00 to 23:30; the daily
summary at 19:00.
"""

import asyncio
import contextlib
import imaplib
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from importlib.metadata import version
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx
from telegram.ext import Application

from appart_lyon.config import (
    AppConfig,
    ConfigError,
    Secrets,
    load_config,
    load_secrets,
)
from appart_lyon.enrich.commute import CommuteService
from appart_lyon.enrich.geocode import Geocoder
from appart_lyon.enrich.page import PageFetcher, PlaywrightBrowser, RateLimiter
from appart_lyon.ingest import IngestReport, ingest_new_emails
from appart_lyon.ingest.imap import Mailbox
from appart_lyon.ingest.redirects import RedirectResolver
from appart_lyon.maps import MapMaker, TclNetworkSource
from appart_lyon.notify.telegram import TelegramNotifier, build_application
from appart_lyon.pipeline import Scanner, send_pending
from appart_lyon.schedule import PARIS, heartbeat_due, heartbeat_text, is_active
from appart_lyon.store import Store

SCAN_EVERY_S = 300
DATA_DIR = Path("data")
DB_PATH = DATA_DIR / "appart.db"
LOG_PATH = Path("logs") / "app.log"
PROJECT_URL = "https://github.com/TonyM-S/appart-lyon"
# Name, version and a contact: required by the Transitous and OSM usage policies.
USER_AGENT = f"appart-lyon/{version('appart-lyon')} (+{PROJECT_URL})"

logger = logging.getLogger("appart_lyon")


def _log_handlers(log_path: Path) -> list[logging.Handler]:
    """Rotating file, plus the console when there is one (not under pythonw)."""
    log_path.parent.mkdir(exist_ok=True)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            log_path, maxBytes=2_000_000, backupCount=5, encoding="utf-8"
        )
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    return handlers


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=_log_handlers(LOG_PATH),
    )
    # httpx logs every request URL at INFO, tracking tokens included.
    logging.getLogger("httpx").setLevel(logging.WARNING)


class Worker:
    """Everything that blocks. Only ever called from the one worker thread."""

    def __init__(self, config: AppConfig, secrets: Secrets) -> None:
        self._config = config
        self._secrets = secrets
        self._scanner: Scanner | None = None

    def scan(self, now: datetime) -> None:
        report = self._ensure_scanner().scan(now)
        logger.info("scan: %s", report)

    def _ensure_scanner(self) -> Scanner:
        if self._scanner is None:
            store = Store(DB_PATH)
            client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=20)
            browser = PlaywrightBrowser()
            maps = MapMaker(
                browser,
                TclNetworkSource(client, DATA_DIR / "tcl"),
                self._config.places,
                DATA_DIR / "maps",
            )
            self._scanner = Scanner(
                store=store,
                config=self._config,
                ingest=lambda st: self._ingest(st, client),
                fetcher=PageFetcher(
                    browser,
                    self._config.page_fetch,
                    RateLimiter.from_config(self._config.page_fetch),
                ),
                geocoder=Geocoder(client),
                commute=CommuteService(
                    client,
                    self._config.places,
                    store,
                    self._config.commute,
                ),
                mapper=maps,
            )
        return self._scanner

    def _ingest(self, store: Store, client: httpx.Client) -> IngestReport:
        connection = imaplib.IMAP4_SSL(self._secrets.imap_host, timeout=60)
        try:
            connection.login(
                self._secrets.imap_user, self._secrets.imap_password.get_secret_value()
            )
            return ingest_new_emails(
                Mailbox(connection), store, RedirectResolver(client)
            )
        finally:
            with contextlib.suppress(imaplib.IMAP4.error, OSError):
                connection.logout()


async def _run_forever(
    application: Application, config: AppConfig, secrets: Secrets, chat_id: int
) -> None:
    store = Store(DB_PATH)
    notifier = TelegramNotifier(application.bot, chat_id)
    worker = Worker(config, secrets)
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scan")
    loop = asyncio.get_running_loop()
    last_heartbeat = store.get_meta("heartbeat_day")
    heartbeat_day = date.fromisoformat(last_heartbeat) if last_heartbeat else None
    while True:
        now = datetime.now(UTC).astimezone(PARIS)
        try:
            await loop.run_in_executor(executor, worker.scan, now)
            if is_active(now):
                sent = await send_pending(store, notifier, config, now)
                if sent:
                    logger.info("%s card(s) sent", sent)
            if heartbeat_due(now, heartbeat_day):
                await notifier.send_text(
                    heartbeat_text(
                        store.daily_counts(now.date()), store.last_email_at(), now
                    )
                )
                heartbeat_day = now.date()
                store.set_meta("heartbeat_day", heartbeat_day.isoformat())
        except Exception:
            logger.exception("scan cycle failed; next one in %s s", SCAN_EVERY_S)
        await asyncio.sleep(SCAN_EVERY_S)


def main() -> None:
    _setup_logging()
    try:
        config = load_config(Path("config.yaml"))
        secrets = load_secrets()
    except ConfigError as exc:
        logger.error("%s", exc)
        sys.exit(2)
    DB_PATH.parent.mkdir(exist_ok=True)

    chat_id = secrets.telegram_chat_id
    token = secrets.telegram_bot_token.get_secret_value()
    with Store(DB_PATH) as callbacks_store:
        application = build_application(token, chat_id or 0, callbacks_store)
        if chat_id is None:
            logger.error(
                "TELEGRAM_CHAT_ID is empty: send /chatid to the bot, put the "
                "number in .env and restart. Only /chatid works until then."
            )
        else:

            async def start_loop(app: Application) -> None:
                app.create_task(_run_forever(app, config, secrets, chat_id))

            application.post_init = start_loop
        logger.info("appart-lyon started")
        application.run_polling()


if __name__ == "__main__":
    main()
