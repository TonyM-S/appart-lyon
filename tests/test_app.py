import logging.handlers
from pathlib import Path

import pytest

from appart_lyon.app import PROJECT_URL, USER_AGENT


def test_user_agent_names_the_app_its_version_and_a_contact() -> None:
    name, _, rest = USER_AGENT.partition("/")
    app_version = rest.split(" ")[0]

    assert name == "appart-lyon"
    assert app_version[0].isdigit()
    assert PROJECT_URL in USER_AGENT


def test_without_a_console_logs_only_go_to_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys

    from appart_lyon import app

    monkeypatch.setattr(sys, "stdout", None)
    handlers = app._log_handlers(tmp_path / "app.log")

    assert [type(h) for h in handlers] == [logging.handlers.RotatingFileHandler]
    for handler in handlers:
        handler.close()


def test_with_a_console_logs_also_go_to_it(tmp_path: Path) -> None:
    from appart_lyon import app

    handlers = app._log_handlers(tmp_path / "app.log")

    assert logging.StreamHandler in [type(h) for h in handlers]
    for handler in handlers:
        handler.close()
