"""State persistence, locking, staged backoff, existing-media scan, and cron management for qtv."""

from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import tempfile
from collections.abc import Sequence

from qbit_cli.models import TorrentInfo, TrackedSeason
from qbit_cli.tv import match_episode_release, parse_tv_info
from qbit_cli.utils import fold_diacritics

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

CRON_MARKER_START = "# >>> qbittorrent-cli qtv >>>"
CRON_MARKER_END = "# <<< qbittorrent-cli qtv <<<"

_UNSAFE_FOLDER_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")
_NORM_TOKEN_RE = re.compile(r"[a-z0-9]+")
_VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".mov", ".wmv", ".m2ts", ".ts")


def load_tracked_seasons(path: str) -> list[TrackedSeason]:
    """Load tracked seasons from tracked.json, returning an empty list if absent."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, dict):
        return []
    items = raw.get("seasons")
    if not isinstance(items, list):
        return []
    seasons: list[TrackedSeason] = []
    for entry in items:
        if isinstance(entry, dict):
            try:
                seasons.append(TrackedSeason.from_dict(entry))
            except (KeyError, TypeError, ValueError):
                continue
    return seasons


def save_tracked_seasons(path: str, seasons: Sequence[TrackedSeason]) -> None:
    """Atomically write tracked seasons JSON to disk with secure POSIX permissions."""
    target = os.path.abspath(path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = {
        "version": 1,
        "seasons": [s.to_dict() for s in seasons],
    }
    fd, tmp_path = tempfile.mkstemp(prefix=".tracked_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def next_track_id(seasons: Sequence[TrackedSeason]) -> int:
    """Return the next unused positive integer tracking ID."""
    return max((s.track_id for s in seasons), default=0) + 1


class FileLock:
    """Non-blocking advisory file lock preventing overlapping cron runs."""

    def __init__(self, lock_path: str) -> None:
        self.lock_path = lock_path
        self._handle = None
        self.acquired = False

    def __enter__(self) -> FileLock:
        parent = os.path.dirname(os.path.abspath(self.lock_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        handle = open(self.lock_path, "a+", encoding="utf-8")
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                self.acquired = False
                return self
        self._handle = handle
        self.acquired = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._handle is not None:
            if fcntl is not None:
                try:
                    fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            self._handle.close()
            self._handle = None
        self.acquired = False


def compute_backoff_seconds(attempts: int, hours_since_air: float) -> float:
    """Return staged retry delay in seconds based on time elapsed since air."""
    if hours_since_air < 1.0 or attempts <= 2:
        return 15 * 60.0
    if hours_since_air < 4.0:
        return 30 * 60.0
    if hours_since_air < 24.0:
        return 60 * 60.0
    if hours_since_air < 72.0:
        return 3 * 3600.0
    if hours_since_air < 168.0:
        return 6 * 3600.0
    return 12 * 3600.0


def sanitize_folder_name(title: str) -> str:
    """Sanitize a show title for safe cross-platform directory naming."""
    cleaned = _UNSAFE_FOLDER_CHARS_RE.sub("", title)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" .")
    return cleaned or "Show"


def build_season_save_path(series_root: str, title: str, season: int) -> str:
    """Build '<Series>/<Show Name>/Season XX' preserving POSIX separators when given."""
    show_folder = sanitize_folder_name(title)
    season_folder = f"Season {season:02d}"
    if "/" in series_root and "\\" not in series_root:
        return posixpath.join(
            series_root.rstrip("/") or "/", show_folder, season_folder
        )
    return os.path.join(series_root, show_folder, season_folder)


def _title_tokens(text: str) -> set[str]:
    return set(_NORM_TOKEN_RE.findall(fold_diacritics(text).lower()))


def _matches_show_name(name: str, show_token_sets: Sequence[set[str]]) -> bool:
    name_tokens = _title_tokens(name)
    if not name_tokens:
        return False
    return any(tokens and tokens.issubset(name_tokens) for tokens in show_token_sets)


def detect_existing_episodes(
    tracked: TrackedSeason,
    torrents: Sequence[TorrentInfo],
    series_root: str,
) -> set[int]:
    """Find episode numbers already present in qBittorrent or on disk under Series."""
    show_token_sets = [
        _title_tokens(t) for t in (tracked.title, *tracked.aliases) if t.strip()
    ]
    found: set[int] = set()
    known_eps = sorted(tracked.episodes.keys())
    if not known_eps:
        return found

    def _scan_label(label: str, *, require_show_match: bool) -> None:
        if require_show_match and not _matches_show_name(label, show_token_sets):
            return
        info = parse_tv_info(label)
        if info.kind in {"season", "complete"} and tracked.season in info.seasons:
            found.update(known_eps)
            return
        for ep_num in known_eps:
            ep = tracked.episodes[ep_num]
            if match_episode_release(
                label,
                tracked.season,
                ep_num,
                is_anime=tracked.is_anime,
                absolute_episode=ep.absolute_episode,
            ):
                found.add(ep_num)

    for torrent in torrents:
        if torrent.name:
            _scan_label(torrent.name, require_show_match=True)

    scan_dirs: list[tuple[str, bool]] = []
    if tracked.save_path and os.path.isdir(tracked.save_path):
        scan_dirs.append((tracked.save_path, False))
    show_dir = os.path.dirname(tracked.save_path) if tracked.save_path else ""
    if show_dir and os.path.isdir(show_dir) and show_dir != series_root:
        scan_dirs.append((show_dir, False))
    if series_root and os.path.isdir(series_root):
        try:
            for entry in os.listdir(series_root):
                if _matches_show_name(entry, show_token_sets):
                    full = os.path.join(series_root, entry)
                    if os.path.isdir(full):
                        scan_dirs.append((full, False))
                    elif entry.lower().endswith(_VIDEO_EXTENSIONS):
                        _scan_label(entry, require_show_match=False)
        except OSError:
            pass

    visited: set[str] = set()
    for base_dir, require_match in scan_dirs:
        real = os.path.realpath(base_dir)
        if real in visited:
            continue
        visited.add(real)
        try:
            for _root, _dirs, files in os.walk(base_dir):
                for fname in files:
                    if fname.lower().endswith(_VIDEO_EXTENSIONS):
                        _scan_label(fname, require_show_match=require_match)
        except OSError:
            continue

    return found


def render_cron_block(script_path: str, python_bin: str = "python3") -> str:
    """Render the managed 15-minute crontab block for qtv."""
    abs_script = os.path.abspath(script_path)
    return "\n".join(
        [
            CRON_MARKER_START,
            f'*/15 * * * * {python_bin} "{abs_script}" --cron >/dev/null 2>&1',
            CRON_MARKER_END,
        ]
    )


def remove_crontab_block(existing: str) -> str:
    """Remove any existing managed qtv block from crontab text."""
    lines = existing.splitlines()
    kept: list[str] = []
    skipping = False
    for line in lines:
        stripped = line.strip()
        if stripped == CRON_MARKER_START:
            skipping = True
            continue
        if stripped == CRON_MARKER_END and skipping:
            skipping = False
            continue
        if not skipping:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept) + ("\n" if kept else "")


def merge_crontab_text(existing: str, block: str) -> str:
    """Replace or append the managed qtv crontab block cleanly."""
    cleaned = remove_crontab_block(existing)
    if cleaned:
        return f"{cleaned}\n{block.strip()}\n"
    return f"{block.strip()}\n"


def _read_current_crontab() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["crontab", "-l"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return False, "crontab command not found on this system."
    if proc.returncode == 0:
        return True, proc.stdout
    stderr_low = (proc.stderr or "").lower()
    if "no crontab" in stderr_low:
        return True, ""
    return False, (proc.stderr or proc.stdout or "Failed to read crontab.").strip()


def _write_crontab(content: str) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["crontab", "-"],
            input=content,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return False, "crontab command not found on this system."
    if proc.returncode != 0:
        return False, (
            proc.stderr or proc.stdout or "Failed to update crontab."
        ).strip()
    return True, ""


def install_user_cron(
    script_path: str, python_bin: str = "python3"
) -> tuple[bool, str]:
    """Install or update the 15-minute qtv cron job in the current user's crontab."""
    ok, current_or_err = _read_current_crontab()
    if not ok:
        return False, current_or_err
    block = render_cron_block(script_path, python_bin=python_bin)
    merged = merge_crontab_text(current_or_err, block)
    ok_write, err_write = _write_crontab(merged)
    if not ok_write:
        return False, err_write
    return True, block


def uninstall_user_cron() -> tuple[bool, str]:
    """Remove the managed qtv cron job from the current user's crontab."""
    ok, current_or_err = _read_current_crontab()
    if not ok:
        return False, current_or_err
    if CRON_MARKER_START not in current_or_err:
        return True, "No qtv cron job was installed."
    updated = remove_crontab_block(current_or_err)
    ok_write, err_write = _write_crontab(updated)
    if not ok_write:
        return False, err_write
    return True, "Removed qtv cron job."
