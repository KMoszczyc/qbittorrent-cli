"""Tests for qbit_cli.config."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from qbit_cli.config import (
    DEFAULT_LANGUAGES,
    DEFAULT_PLEX_URL,
    SubsConfig,
    default_config_dir,
    default_config_path,
    default_log_path,
    default_qbit_log_path,
    default_token_cache_path,
    load_cached_token,
    load_config,
    parse_languages,
    save_cached_token,
    save_config,
)


def test_default_paths_use_xdg_config_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/custom-xdg")
    assert default_config_dir() == os.path.join("/tmp/custom-xdg", "qbit-cli")
    assert default_config_path().endswith(os.path.join("qbit-cli", "config.json"))
    assert default_token_cache_path().endswith(
        os.path.join("qbit-cli", "token_cache.json")
    )
    assert default_log_path().endswith(os.path.join("qbit-cli", "qsubs.log"))
    assert default_qbit_log_path().endswith(os.path.join("qbit-cli", "qbit.log"))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, DEFAULT_LANGUAGES),
        ("", DEFAULT_LANGUAGES),
        ("en,pl", ("en", "pl")),
        (" EN , PL , en , en-US ", ("en", "pl")),
        (["pl", "de_DE", "PL"], ("pl", "de")),
    ],
)
def test_parse_languages(raw: object, expected: tuple[str, ...]) -> None:
    assert parse_languages(raw) == expected  # type: ignore[arg-type]


def test_save_and_load_config_with_env_overrides(tmp_path: Path) -> None:
    cfg_path = str(tmp_path / "nested" / "config.json")
    cfg = SubsConfig(
        opensubtitles_api_key="os-key",
        opensubtitles_username="user",
        opensubtitles_password="pw",
        subdl_api_key="subdl-key",
        plex_url="http://localhost:32400/",
        plex_token="plex-tok",
        languages=("pl", "en"),
        log_path="/tmp/qsubs.log",
    )
    saved = save_config(cfg, cfg_path)
    assert saved == cfg_path
    if os.name == "posix":
        mode = stat.S_IMODE(os.stat(cfg_path).st_mode)
        assert mode == 0o600

    loaded = load_config(cfg_path, env={})
    assert loaded.opensubtitles_api_key == "os-key"
    assert loaded.plex_url == "http://localhost:32400"
    assert loaded.languages == ("pl", "en")

    overridden = load_config(
        cfg_path,
        env={
            "QSUBS_SUBDL_API_KEY": "env-subdl",
            "QSUBS_PLEX_TOKEN": "env-plex",
            "QSUBS_LANGUAGES": "pl",
        },
    )
    assert overridden.subdl_api_key == "env-subdl"
    assert overridden.plex_token == "env-plex"
    assert overridden.languages == ("pl",)
    assert overridden.opensubtitles_api_key == "os-key"


def test_load_config_missing_file_returns_defaults(tmp_path: Path) -> None:
    cfg = load_config(str(tmp_path / "missing.json"), env={})
    assert cfg.plex_url == DEFAULT_PLEX_URL
    assert cfg.languages == DEFAULT_LANGUAGES


def test_load_config_rejects_non_object(tmp_path: Path) -> None:
    bad = tmp_path / "config.json"
    bad.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        load_config(str(bad), env={})


def test_token_cache_round_trip_and_expiry(tmp_path: Path) -> None:
    cache_path = str(tmp_path / "token_cache.json")
    assert load_cached_token(cache_path, now=100.0) == ("", "")

    save_cached_token("jwt-123", "https://api.opensubtitles.com/", 200.0, cache_path)
    assert load_cached_token(cache_path, now=150.0) == (
        "jwt-123",
        "https://api.opensubtitles.com",
    )
    assert load_cached_token(cache_path, now=200.0) == ("", "")

    Path(cache_path).write_text("{corrupt", encoding="utf-8")
    assert load_cached_token(cache_path, now=150.0) == ("", "")
