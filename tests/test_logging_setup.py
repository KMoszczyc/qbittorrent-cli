"""Tests for qbit_cli.logging_setup."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

import pytest

from qbit_cli.config import default_qbit_log_path
from qbit_cli.logging_setup import LOGGER_NAME, configure_logging, resolve_log_path


@pytest.fixture(autouse=True)
def _cleanup_qbit_logger():
    yield
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


@pytest.mark.parametrize(
    ("explicit", "env_val", "expected_mode"),
    [
        ("/custom/path.log", "/env/path.log", "explicit"),
        (None, "/env/path.log", "env"),
        (None, None, "default"),
    ],
)
def test_resolve_log_path(
    monkeypatch: pytest.MonkeyPatch,
    explicit: str | None,
    env_val: str | None,
    expected_mode: str,
) -> None:
    if env_val is not None:
        monkeypatch.setenv("QBIT_LOG_PATH", env_val)
    else:
        monkeypatch.delenv("QBIT_LOG_PATH", raising=False)

    result = resolve_log_path(explicit)
    if expected_mode == "explicit":
        assert result == "/custom/path.log"
    elif expected_mode == "env":
        assert result == "/env/path.log"
    else:
        assert result == default_qbit_log_path()


@pytest.mark.parametrize("verbose", [False, True])
def test_configure_logging_file_and_stderr(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    verbose: bool,
) -> None:
    log_file = tmp_path / "nested" / "qbit.log"
    logger = configure_logging(str(log_file), verbose=verbose)
    logger.debug("debug marker")
    logger.info("info marker")

    # Re-configuring must not duplicate handlers or lines.
    logger = configure_logging(str(log_file), verbose=verbose)
    logger.info("second marker")

    file_handlers = [
        h
        for h in logger.handlers
        if isinstance(h, logging.handlers.RotatingFileHandler)
    ]
    assert len(file_handlers) == 1
    assert file_handlers[0].baseFilename == str(log_file)

    content = log_file.read_text(encoding="utf-8")
    assert "debug marker" in content
    assert content.count("info marker") == 1
    assert content.count("second marker") == 1

    err = capsys.readouterr().err
    if verbose:
        assert "debug marker" in err
        assert "second marker" in err
    else:
        assert err == ""


def test_configure_logging_falls_back_to_null_handler_on_oserror(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _boom(*_args, **_kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(logging.handlers, "RotatingFileHandler", _boom)
    logger = configure_logging(str(tmp_path / "qbit.log"), verbose=False)
    assert len(logger.handlers) == 1
    assert isinstance(logger.handlers[0], logging.NullHandler)
