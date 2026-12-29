"""Formatting, sorting, and selection helpers for qbit CLI."""

from __future__ import annotations

import base64
import binascii
import json
import re
import unicodedata
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from qbit_cli.models import Destination, ProbeResult, SearchResult, TorrentInfo
from qbit_cli.scoring import detect_media_kind, score_search_result

ETA_INFINITY_THRESHOLD = 8640000
_BTIH_RE = re.compile(r"^urn:btih:([A-Za-z0-9]+)$", re.IGNORECASE)
_HEX_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_LATIN_FOLD_TABLE = str.maketrans(
    {
        "ł": "l",
        "Ł": "L",
        "đ": "d",
        "Đ": "D",
        "ø": "o",
        "Ø": "O",
        "ß": "ss",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
    }
)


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


def fmt_upload_year(pub_date: int) -> str:
    """Format a tracker pubDate Unix timestamp as YYYY, or '-' if unavailable."""
    if pub_date <= 0:
        return "-"
    return datetime.fromtimestamp(pub_date).strftime("%Y")


def fmt_upload_date(pub_date: int) -> str:
    """Format a tracker pubDate Unix timestamp as YYYY-MM-DD, or '-' if unavailable."""
    if pub_date <= 0:
        return "-"
    try:
        return datetime.fromtimestamp(pub_date).strftime("%Y-%m-%d")
    except (OSError, OverflowError, ValueError):
        return "-"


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
    results: list[SearchResult],
    sort_by: str,
    query: str = "",
    remux: bool = False,
    *,
    priority: str | None = None,
) -> list[SearchResult]:
    """Sort search results by seeders, name, size, or quality score ('best')."""
    if sort_by == "name":
        return sorted(results, key=lambda r: r.file_name.lower())
    if sort_by == "size":
        return sorted(results, key=lambda r: r.file_size, reverse=True)
    if sort_by == "best":
        return sorted(
            results,
            key=lambda r: (
                score_search_result(r, query=query, remux=remux, priority=priority),
                r.seeders,
            ),
            reverse=True,
        )
    return sorted(results, key=lambda r: r.seeders, reverse=True)


def sort_torrents(torrents: list[TorrentInfo]) -> list[TorrentInfo]:
    """Sort torrents newest-completed first, then alphabetically by name."""
    return sorted(torrents, key=lambda t: (-t.completion_on, t.name.lower()))


def filter_torrents_by_query(
    torrents: list[TorrentInfo], query: str
) -> list[TorrentInfo]:
    """Filter torrents whose name contains all whitespace/separator-split query tokens (case-insensitive)."""
    tokens = [tok for tok in re.split(r"[\s._-]+", query.strip().lower()) if tok]
    if not tokens:
        return list(torrents)
    return [
        item for item in torrents if all(tok in item.name.lower() for tok in tokens)
    ]


def find_new_hashes(
    before_hashes: set[str], current_torrents: list[TorrentInfo]
) -> set[str]:
    """Return torrent hashes present now that were not in before_hashes."""
    return {t.hash for t in current_torrents if t.hash and t.hash not in before_hashes}


def find_torrent_by_hash(
    torrents: list[TorrentInfo], expected_hash: str
) -> TorrentInfo | None:
    """Find a torrent matching expected_hash by primary hash or v1 infohash.

    Args:
        torrents: Current torrents from qBittorrent.
        expected_hash: Expected lowercase/uppercase hex torrent hash.

    Returns:
        Matching TorrentInfo if present, otherwise None.
    """
    target = expected_hash.strip().lower()
    if not target:
        return None
    for torrent in torrents:
        if torrent.hash.lower() == target or torrent.infohash_v1.lower() == target:
            return torrent
    return None


def probe_existing_torrent(
    torrents: list[TorrentInfo], expected_hash: str | None
) -> ProbeResult | None:
    """Build an already-existed ProbeResult when expected_hash is already in qBittorrent.

    Args:
        torrents: Current torrents from qBittorrent.
        expected_hash: Expected hex torrent hash, if known.

    Returns:
        ProbeResult with already_existed=True if found, otherwise None.
    """
    if not expected_hash:
        return None
    existing = find_torrent_by_hash(torrents, expected_hash)
    if existing is None:
        return None
    if existing.is_failed_state:
        return ProbeResult(
            ok=False,
            hashes=set(),
            already_existed=True,
            reason=f"Existing torrent in '{existing.state}' state",
        )
    return ProbeResult(
        ok=True,
        hashes={existing.hash},
        already_existed=True,
    )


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


def extract_btih(link: str) -> str | None:
    """Extract a lowercase 40-char hex infohash v1 from a magnet link, if present."""
    normalized = normalize_torrent_link(link)
    parsed = urlsplit(normalized)
    if parsed.scheme.lower() != "magnet":
        return None
    for xt in parse_qs(parsed.query).get("xt", []):
        match = _BTIH_RE.match(xt.strip())
        if not match:
            continue
        raw_hash = match.group(1)
        if _HEX_RE.match(raw_hash):
            return raw_hash.lower()
        if len(raw_hash) == 32:
            try:
                return base64.b32decode(raw_hash.upper()).hex().lower()
            except binascii.Error:
                return None
    return None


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


def infer_auto_destination(
    destinations: dict[str, Destination], query: str, title: str = ""
) -> Destination | None:
    """Select Series for TV patterns or Movies otherwise, falling back to first entry."""
    if not destinations:
        return None
    media_kind = detect_media_kind(title, query=query)
    preferred_labels = (
        ("series", "tv", "shows")
        if media_kind in {"episode", "season"}
        else ("movies", "movie")
    )
    for label in preferred_labels:
        match = resolve_destination(destinations, label)
        if match is not None:
            return match
    return next(iter(destinations.values()))


def fold_diacritics(text: str) -> str:
    """Fold diacritics and stroked Latin letters to plain ASCII equivalents."""
    normalized = unicodedata.normalize("NFKD", text.translate(_LATIN_FOLD_TABLE))
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))
