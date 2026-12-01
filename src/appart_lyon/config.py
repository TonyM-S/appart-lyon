"""Application settings: search criteria and scoring from YAML, secrets from `.env`."""

from pathlib import Path
from string import Formatter
from typing import Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from appart_lyon.models import Site

DEFAULT_ENV_FILE = Path(".env")


class ConfigError(Exception):
    """Raised when settings are missing or invalid. The message is meant for humans."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Criteria(_Strict):
    max_rent_cc: int = Field(gt=0)
    ideal_rent_cc: int = Field(gt=0)
    min_surface_m2: float = Field(gt=0)
    furnished_required: bool
    # Sites whose saved-search alerts are set to "with parking": their listings
    # count as having parking unless the text says otherwise.
    parking_from_alert_filter: frozenset[Site] = frozenset()

    @model_validator(mode="after")
    def _ideal_within_max(self) -> Self:
        if self.ideal_rent_cc > self.max_rent_cc:
            raise ValueError("ideal_rent_cc must not exceed max_rent_cc")
        return self


class Place(_Strict):
    name: str = Field(min_length=1)
    address: str = Field(min_length=1)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class Places(_Strict):
    work: Place
    centre: Place


class LinearComponent(_Strict):
    """Full `weight` at `best`, zero at `worst`, linear in between."""

    weight: int = Field(ge=0)
    best: float
    worst: float

    @model_validator(mode="after")
    def _distinct_bounds(self) -> Self:
        if self.best == self.worst:
            raise ValueError("best and worst must differ")
        return self


class Scoring(_Strict):
    notify_threshold: int = Field(ge=0, le=100)
    rent_weight: int = Field(ge=0)
    rent_zero_cc: int | None = Field(default=None, gt=0)
    """Rent that earns zero rent points; defaults to the hard limit."""
    car_to_work_peak: LinearComponent
    transit_to_centre: LinearComponent
    surface: LinearComponent
    transit_to_work: LinearComponent
    dpe_weight: int = Field(ge=0)
    extras_weight: int = Field(ge=0)

    def total_weight(self) -> int:
        return (
            self.rent_weight
            + self.car_to_work_peak.weight
            + self.transit_to_centre.weight
            + self.surface.weight
            + self.transit_to_work.weight
            + self.dpe_weight
            + self.extras_weight
        )

    @model_validator(mode="after")
    def _weights_sum_to_100(self) -> Self:
        total = self.total_weight()
        if total != 100:
            raise ValueError(f"weights must sum to 100 (got {total})")
        return self


MESSAGE_PLACEHOLDERS = frozenset({"bien", "dossier"})


class MessageConfig(_Strict):
    """Message to landlords. `{bien}` and `{dossier}` are filled per listing."""

    template: str = Field(min_length=1)
    dossier_url: HttpUrl | None = None

    @field_validator("dossier_url", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("template")
    @classmethod
    def _known_placeholders(cls, template: str) -> str:
        try:
            fields = [name for _, name, _, _ in Formatter().parse(template) if name]
        except ValueError as exc:
            raise ValueError(
                f"unbalanced braces in template ({exc}); write {{{{ or }}}} "
                "for a literal brace"
            ) from exc
        unknown = sorted(set(fields) - MESSAGE_PLACEHOLDERS)
        if unknown:
            allowed = ", ".join(f"{{{name}}}" for name in sorted(MESSAGE_PLACEHOLDERS))
            raise ValueError(
                f"unknown placeholder(s) {', '.join(unknown)}; allowed: {allowed}"
            )
        return template


def _default_fetch_sites() -> dict[Site, bool]:
    # SeLoger answered 403 + DataDome captcha on the first try (2026-11-30);
    # Leboncoin uses the same protection; Logic-Immo answered 403 (CloudFront) on
    # 2026-12-01. They stay off unless switched on.
    return {
        Site.LEBONCOIN: False,
        Site.SELOGER: False,
        Site.BIENICI: True,
        Site.PAP: True,
        Site.LOGICIMMO: False,
    }


class PageFetchConfig(_Strict):
    """Opening listing pages: polite spacing and a switch per site."""

    min_spacing_s: float = Field(default=20, ge=0)
    max_spacing_s: float = Field(default=60, ge=0)
    max_per_hour: int = Field(default=20, gt=0)
    sites: dict[Site, bool] = Field(default_factory=_default_fetch_sites)

    @model_validator(mode="after")
    def _spacing_order(self) -> Self:
        if self.min_spacing_s > self.max_spacing_s:
            raise ValueError("min_spacing_s must not exceed max_spacing_s")
        return self

    def enabled(self, site: Site) -> bool:
        return self.sites.get(site, False)


class CommuteSettings(_Strict):
    """Free routing: OSRM for the car (no traffic data), Transitous for transit.

    OSRM knows no traffic, so its times are multiplied by these factors.
    """

    osrm_url: str = "https://router.project-osrm.org"
    transitous_url: str = "https://api.transitous.org"
    transit_enabled: bool = True
    peak_factor: float = Field(default=1.4, ge=1)
    offpeak_factor: float = Field(default=1.1, ge=1)


class AppConfig(_Strict):
    criteria: Criteria
    places: Places
    scoring: Scoring
    message: MessageConfig
    page_fetch: PageFetchConfig = Field(default_factory=PageFetchConfig)
    commute: CommuteSettings = Field(default_factory=CommuteSettings)


class Secrets(BaseSettings):
    """Credentials read from the environment or `.env`. Values never show in repr."""

    model_config = SettingsConfigDict(extra="ignore", frozen=True)

    imap_host: str = Field(min_length=1)
    imap_user: str = Field(min_length=1)
    imap_password: SecretStr
    telegram_bot_token: SecretStr
    telegram_chat_id: int | None = None

    @field_validator("telegram_chat_id", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("imap_password", "telegram_bot_token")
    @classmethod
    def _not_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("must not be empty")
        return value


def _describe(error: ValidationError) -> str:
    lines = []
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"]) or "(root)"
        lines.append(f"  - {location}: {item['msg']}")
    return "\n".join(lines)


def load_config(path: Path) -> AppConfig:
    """Load and validate the YAML config.

    Raises:
        ConfigError: the file is missing, is not valid YAML, or fails validation.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(
            f"Config file not found: {path}. Copy config.example.yaml to start."
        ) from exc

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"Invalid config in {path}:\n{_describe(exc)}") from exc


def load_secrets(env_file: Path | None = DEFAULT_ENV_FILE) -> Secrets:
    """Load secrets from the environment, then `env_file` if given.

    Raises:
        ConfigError: a required variable is missing or empty; the message names it.
    """
    try:
        return Secrets(_env_file=env_file)
    except ValidationError as exc:
        names = sorted({str(item["loc"][0]).upper() for item in exc.errors()})
        raise ConfigError(
            f"Missing or invalid variables in .env: {', '.join(names)}.\n"
            f"{_describe(exc)}\nSee .env.example."
        ) from exc
