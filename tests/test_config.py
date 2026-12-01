from pathlib import Path

import pytest

from appart_lyon.config import AppConfig, ConfigError, load_config, load_secrets

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_CONFIG = REPO_ROOT / "config.example.yaml"

REQUIRED_ENV = {
    "IMAP_HOST": "imap.example.com",
    "IMAP_USER": "alerts@example.com",
    "IMAP_PASSWORD": "app-password",
    "TELEGRAM_BOT_TOKEN": "123:abc",
}


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _example_with(old: str, new: str, tmp_path: Path) -> Path:
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    assert old in text, f"fixture assumption broken: {old!r} not in example config"
    return _write(tmp_path, text.replace(old, new, 1))


def test_example_config_loads() -> None:
    config = load_config(EXAMPLE_CONFIG)

    assert isinstance(config, AppConfig)
    assert config.criteria.max_rent_cc == 800
    assert config.criteria.ideal_rent_cc == 650
    assert config.places.work.name == "Travail"
    assert config.scoring.total_weight() == 100


def test_missing_config_file_names_the_path(tmp_path: Path) -> None:
    missing = tmp_path / "nope.yaml"

    with pytest.raises(ConfigError, match=r"nope\.yaml"):
        load_config(missing)


def test_invalid_yaml_is_a_config_error(tmp_path: Path) -> None:
    path = _write(tmp_path, "criteria: [unclosed")

    with pytest.raises(ConfigError, match="YAML"):
        load_config(path)


def test_weights_not_summing_to_100_are_rejected(tmp_path: Path) -> None:
    path = _example_with("rent_weight: 25", "rent_weight: 26", tmp_path)

    with pytest.raises(ConfigError, match="sum to 100"):
        load_config(path)


def test_ideal_rent_above_max_is_rejected(tmp_path: Path) -> None:
    path = _example_with("ideal_rent_cc: 650", "ideal_rent_cc: 900", tmp_path)

    with pytest.raises(ConfigError, match="ideal_rent_cc"):
        load_config(path)


def test_linear_component_with_equal_bounds_is_rejected(tmp_path: Path) -> None:
    path = _example_with("best: 20\n    worst: 45", "best: 45\n    worst: 45", tmp_path)

    with pytest.raises(ConfigError, match="best and worst"):
        load_config(path)


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    path = _example_with("criteria:", "criteria:\n  max_rnet_cc: 700", tmp_path)

    with pytest.raises(ConfigError, match="max_rnet_cc"):
        load_config(path)


def test_secrets_load_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in REQUIRED_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    secrets = load_secrets(env_file=None)

    assert secrets.imap_host == "imap.example.com"
    assert secrets.imap_password.get_secret_value() == "app-password"
    assert secrets.telegram_chat_id is None


def test_missing_secret_error_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in REQUIRED_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("IMAP_PASSWORD")

    with pytest.raises(ConfigError, match="IMAP_PASSWORD"):
        load_secrets(env_file=None)


def test_secret_values_never_appear_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in REQUIRED_ENV.items():
        monkeypatch.setenv(name, value)

    secrets = load_secrets(env_file=None)

    assert "app-password" not in repr(secrets)
    assert "123:abc" not in repr(secrets)
