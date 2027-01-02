"""Configuration and OpenSubtitles token cache management for qsubs."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

DEFAULT_LANGUAGES: tuple[str, ...] = ("en", "pl")
DEFAULT_PLEX_URL = "http://127.0.0.1:32400"
DEFAULT_CONFIG_DIR_NAME = "qbit-cli"

_ENV_MAP: dict[str, str] = {
    "opensubtitles_api_key": "QSUBS_OPENSUBTITLES_API_KEY",
    "opensubtitles_username": "QSUBS_OPENSUBTITLES_USER",
    "opensubtitles_password": "QSUBS_OPENSUBTITLES_PASS",
    "subdl_api_key": "QSUBS_SUBDL_API_KEY",
    "plex_url": "QSUBS_PLEX_URL",
    "plex_token": "QSUBS_PLEX_TOKEN",
    "log_path": "QSUBS_LOG_PATH",
}


def default_config_dir() -> str:
    """Return the default config directory respecting XDG_CONFIG_HOME."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return os.path.join(base, DEFAULT_CONFIG_DIR_NAME)


def default_config_path() -> str:
    """Return the default path to config.json."""
    return os.path.join(default_config_dir(), "config.json")


def default_token_cache_path() -> str:
    """Return the default path to token_cache.json."""
    return os.path.join(default_config_dir(), "token_cache.json")


def default_log_path() -> str:
    """Return the default path to qsubs.log."""
    return os.path.join(default_config_dir(), "qsubs.log")


def default_qbit_log_path() -> str:
    """Return the default path to qbit.log."""
    return os.path.join(default_config_dir(), "qbit.log")


def default_tracked_path() -> str:
    """Return the default path to tracked.json for qtv."""
    return os.path.join(default_config_dir(), "tracked.json")


def default_qtv_log_path() -> str:
    """Return the default path to qtv.log."""
    return os.path.join(default_config_dir(), "qtv.log")


def default_qtv_lock_path() -> str:
    """Return the default path to qtv.lock."""
    return os.path.join(default_config_dir(), "qtv.lock")


def parse_languages(raw: str | Iterable[str] | None) -> tuple[str, ...]:
    """Normalize language codes into a deduplicated lowercase tuple."""
    if raw is None:
        return DEFAULT_LANGUAGES
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        code = str(item).strip().lower()
        if not code:
            continue
        code = code.replace("_", "-").split("-", 1)[0]
        if code and code not in seen:
            seen.add(code)
            result.append(code)
    return tuple(result) if result else DEFAULT_LANGUAGES


@dataclass(frozen=True)
class SubsConfig:
    """Subtitle provider and Plex integration settings."""

    opensubtitles_api_key: str = ""
    opensubtitles_username: str = ""
    opensubtitles_password: str = ""
    subdl_api_key: str = ""
    plex_url: str = DEFAULT_PLEX_URL
    plex_token: str = ""
    languages: tuple[str, ...] = DEFAULT_LANGUAGES
    log_path: str = ""

    def to_dict(self) -> dict[str, object]:
        """Serialize configuration to a JSON-compatible dictionary."""
        return {
            "opensubtitles_api_key": self.opensubtitles_api_key,
            "opensubtitles_username": self.opensubtitles_username,
            "opensubtitles_password": self.opensubtitles_password,
            "subdl_api_key": self.subdl_api_key,
            "plex_url": self.plex_url,
            "plex_token": self.plex_token,
            "languages": list(self.languages),
            "log_path": self.log_path,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> SubsConfig:
        """Build a SubsConfig from a parsed JSON mapping."""
        raw_plex_url = str(data.get("plex_url") or DEFAULT_PLEX_URL).strip()
        raw_langs = data.get("languages")
        langs = (
            parse_languages(raw_langs)
            if isinstance(raw_langs, (str, list, tuple))
            else DEFAULT_LANGUAGES
        )
        return cls(
            opensubtitles_api_key=str(data.get("opensubtitles_api_key") or "").strip(),
            opensubtitles_username=str(
                data.get("opensubtitles_username") or ""
            ).strip(),
            opensubtitles_password=str(data.get("opensubtitles_password") or ""),
            subdl_api_key=str(data.get("subdl_api_key") or "").strip(),
            plex_url=raw_plex_url.rstrip("/") or DEFAULT_PLEX_URL,
            plex_token=str(data.get("plex_token") or "").strip(),
            languages=langs,
            log_path=str(data.get("log_path") or "").strip(),
        )


def load_config(
    path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> SubsConfig:
    """Load SubsConfig from JSON file and apply QSUBS_* environment overrides."""
    target = path or default_config_path()
    data: dict[str, object] = {}
    if os.path.isfile(target):
        with open(target, encoding="utf-8") as handle:
            parsed = json.load(handle)
        if not isinstance(parsed, dict):
            raise ValueError(f"Expected JSON object in config file: {target}")
        data.update(parsed)

    environ = os.environ if env is None else env
    for field_name, env_name in _ENV_MAP.items():
        val = environ.get(env_name)
        if val is not None and val != "":
            data[field_name] = val

    env_langs = environ.get("QSUBS_LANGUAGES")
    if env_langs is not None and env_langs.strip():
        data["languages"] = parse_languages(env_langs)

    return SubsConfig.from_dict(data)


def _write_secure_json(target: str, payload: Mapping[str, object]) -> None:
    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
    if os.name == "posix":
        os.chmod(target, 0o600)


def save_config(config: SubsConfig, path: str | None = None) -> str:
    """Persist SubsConfig as JSON with restricted permissions on POSIX."""
    target = path or default_config_path()
    _write_secure_json(target, config.to_dict())
    return target


def load_cached_token(
    path: str | None = None,
    now: float | None = None,
) -> tuple[str, str]:
    """Return (token, base_url) from cache when present and unexpired."""
    target = path or default_token_cache_path()
    if not os.path.isfile(target):
        return "", ""
    try:
        with open(target, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    token = str(payload.get("token") or "").strip()
    base_url = str(payload.get("base_url") or "").strip().rstrip("/")
    try:
        expires_at = float(payload.get("expires_at") or 0.0)
    except (TypeError, ValueError):
        return "", ""
    current_time = time.time() if now is None else now
    if not token or expires_at <= current_time:
        return "", ""
    return token, base_url


def save_cached_token(
    token: str,
    base_url: str,
    expires_at: float,
    path: str | None = None,
) -> None:
    """Persist an OpenSubtitles JWT token and its expiration timestamp."""
    target = path or default_token_cache_path()
    _write_secure_json(
        target,
        {
            "token": token,
            "base_url": base_url.rstrip("/"),
            "expires_at": float(expires_at),
        },
    )
