"""Formatting, sorting, and selection helpers for qbit CLI."""

from __future__ import annotations

import json
from datetime import datetime
from urllib.parse import urlsplit

from qbit_cli.models import Destination, SearchResult, TorrentInfo

ETA_INFINITY_THRESHOLD = 8640000


def extract_search_id(raw_json: str) -> int | str:
    """Extract the search job id from /api/v2/search/start response JSON."""
    payload = json.loads(raw_json)
    search_id = None
    if isinstance(payload, list) and payload:
        search_id = payload[0].get("id")
    elif isinstance(payload, dict):
        search_id = payload.get("id")
    if search_id is None:
        raise ValueError(f"Unexpected search start response: {raw_json}")
    return search_id


def fmt_size(num_bytes: int | float) -> str:
    """Format a byte count into a human-readable unit string."""
    size = max(0.0, float(num_bytes or 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return "0 B"


def fmt_speed(bytes_per_sec: int | float) -> str:
    """Format a transfer speed in bytes/sec."""
    return f"{fmt_size(bytes_per_sec)}/s"


def fmt_eta(seconds: int) -> str:
    """Format an ETA duration in seconds, returning ∞ for unknown/infinite values."""
    if seconds < 0 or seconds >= ETA_INFINITY_THRESHOLD:
        return "∞"
    if seconds < 60:
        return f"{seconds}s"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m {secs}s"


def fmt_timestamp(epoch: int) -> str:
    """Format a Unix epoch timestamp as YYYY-MM-DD HH:MM, or '-' if unset."""
    if epoch <= 0:
        return "-"
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M")


def truncate(text: str, width: int) -> str:
    """Truncate text to at most width characters with a trailing ellipsis."""
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def render_progress_bar(progress: float, width: int = 24) -> str:
    """Render an ASCII progress bar for a [0.0, 1.0] progress fraction."""
    if width <= 0:
        return "[]"
    clamped = max(0.0, min(1.0, float(progress or 0.0)))
    filled = round(clamped * width)
    if filled >= width:
        bar = "=" * width
    elif filled <= 0:
        bar = " " * width
    else:
        bar = ("=" * (filled - 1)) + ">" + (" " * (width - filled))
    return f"[{bar}]"


def sort_search_results(
    results: list[SearchResult], sort_by: str
) -> list[SearchResult]:
    """Sort search results by seeders, name, or size."""
    if sort_by == "name":
        return sorted(results, key=lambda r: r.file_name.lower())
    if sort_by == "size":
        return sorted(results, key=lambda r: r.file_size, reverse=True)
    return sorted(results, key=lambda r: r.seeders, reverse=True)


def sort_torrents(torrents: list[TorrentInfo]) -> list[TorrentInfo]:
    """Sort torrents newest-completed first, then alphabetically by name."""
    return sorted(torrents, key=lambda t: (-t.completion_on, t.name.lower()))


def find_new_hashes(
    before_hashes: set[str], current_torrents: list[TorrentInfo]
) -> set[str]:
    """Return torrent hashes present now that were not in before_hashes."""
    return {t.hash for t in current_torrents if t.hash and t.hash not in before_hashes}


def select_live_torrents(
    all_torrents: list[TorrentInfo], target_hashes: set[str]
) -> list[TorrentInfo]:
    """Select target torrents plus any other currently downloading torrents."""
    targets = [t for t in all_torrents if t.hash in target_hashes]
    others = [
        t for t in all_torrents if t.hash not in target_hashes and t.is_downloading
    ]
    return targets + others


def parse_destinations(raw: dict[str, tuple[str, str]]) -> dict[str, Destination]:
    """Convert raw destination config mapping into Destination objects."""
    return {
        key: Destination(key=str(key), label=label, path=path)
        for key, (label, path) in raw.items()
    }


def normalize_torrent_link(raw: str) -> str:
    """Strip surrounding whitespace and matching outer quotes from a torrent link."""
    link = raw.strip()
    if len(link) >= 2 and link[0] == link[-1] and link[0] in {'"', "'"}:
        link = link[1:-1].strip()
    return link


def is_torrent_link(text: str) -> bool:
    """Return True when text is a valid magnet or http(s) torrent URL."""
    link = normalize_torrent_link(text)
    if not link or any(ch.isspace() for ch in link):
        return False
    parsed = urlsplit(link)
    scheme = parsed.scheme.lower()
    if scheme == "magnet":
        return bool(parsed.query)
    if scheme in {"http", "https"}:
        return bool(parsed.netloc)
    return False


def resolve_destination(
    destinations: dict[str, Destination], selector: str
) -> Destination | None:
    """Look up a destination by key or case-insensitive label."""
    token = selector.strip()
    if not token:
        return None
    if token in destinations:
        return destinations[token]
    lowered = token.lower()
    for dest in destinations.values():
        if dest.label.lower() == lowered:
            return dest
    return None
