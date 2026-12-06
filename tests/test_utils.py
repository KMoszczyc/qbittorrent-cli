"""Tests for qbit_cli.utils."""

from __future__ import annotations

from datetime import datetime

import pytest

from qbit_cli.models import Destination, SearchResult, TorrentInfo
from qbit_cli.utils import (
    extract_search_id,
    find_new_hashes,
    fmt_eta,
    fmt_size,
    fmt_speed,
    fmt_timestamp,
    is_torrent_link,
    normalize_torrent_link,
    parse_destinations,
    render_progress_bar,
    resolve_destination,
    select_live_torrents,
    sort_search_results,
    sort_torrents,
    truncate,
)


def _torrent(
    hash_: str,
    name: str = "T",
    state: str = "downloading",
    progress: float = 0.5,
    completion_on: int = 0,
) -> TorrentInfo:
    return TorrentInfo(
        hash=hash_,
        name=name,
        size=1000,
        downloaded=int(1000 * progress),
        progress=progress,
        dlspeed=100,
        eta=10,
        state=state,
        ratio=0.0,
        completion_on=completion_on,
        save_path="/media/plex/Movies",
    )


@pytest.mark.parametrize(
    ("raw_json", "expected"),
    [
        ('{"id": 42}', 42),
        ('[{"id": "job-1"}]', "job-1"),
    ],
)
def test_extract_search_id_valid(raw_json: str, expected: int | str) -> None:
    assert extract_search_id(raw_json) == expected


@pytest.mark.parametrize("raw_json", ["{}", "[]", '"bad"'])
def test_extract_search_id_invalid(raw_json: str) -> None:
    with pytest.raises(ValueError):
        extract_search_id(raw_json)


@pytest.mark.parametrize(
    ("num_bytes", "expected"),
    [
        (0, "0 B"),
        (512, "512 B"),
        (1024, "1.0 KB"),
        (1024 * 1024 * 5, "5.0 MB"),
        (1024**3 * 2.5, "2.5 GB"),
        (1024**4, "1.0 TB"),
    ],
)
def test_fmt_size(num_bytes: int | float, expected: str) -> None:
    assert fmt_size(num_bytes) == expected


@pytest.mark.parametrize(
    ("bps", "expected"),
    [
        (0, "0 B/s"),
        (2048, "2.0 KB/s"),
        (10 * 1024 * 1024, "10.0 MB/s"),
    ],
)
def test_fmt_speed(bps: int, expected: str) -> None:
    assert fmt_speed(bps) == expected


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (-1, "∞"),
        (8640000, "∞"),
        (9999999, "∞"),
        (0, "0s"),
        (45, "45s"),
        (125, "2m 5s"),
        (3665, "1h 1m"),
        (90000, "1d 1h"),
    ],
)
def test_fmt_eta(seconds: int, expected: str) -> None:
    assert fmt_eta(seconds) == expected


@pytest.mark.parametrize(
    ("epoch", "expected_dash"),
    [
        (-1, True),
        (0, True),
        (1700000000, False),
    ],
)
def test_fmt_timestamp(epoch: int, expected_dash: bool) -> None:
    result = fmt_timestamp(epoch)
    if expected_dash:
        assert result == "-"
    else:
        assert result == datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M")


@pytest.mark.parametrize(
    ("text", "width", "expected"),
    [
        ("hello", 10, "hello"),
        ("hello", 5, "hello"),
        ("hello world", 5, "hell…"),
        ("hello", 1, "…"),
        ("hello", 0, ""),
    ],
)
def test_truncate(text: str, width: int, expected: str) -> None:
    assert truncate(text, width) == expected


@pytest.mark.parametrize(
    ("progress", "width", "expected"),
    [
        (0.0, 10, "[          ]"),
        (-0.5, 10, "[          ]"),
        (0.5, 10, "[====>     ]"),
        (1.0, 10, "[==========]"),
        (1.5, 10, "[==========]"),
        (0.5, 0, "[]"),
    ],
)
def test_render_progress_bar(progress: float, width: int, expected: str) -> None:
    assert render_progress_bar(progress, width) == expected


@pytest.mark.parametrize(
    ("sort_by", "expected_names"),
    [
        ("seeders", ["HighSeeds", "MidSize", "Alpha"]),
        ("name", ["Alpha", "HighSeeds", "MidSize"]),
        ("size", ["MidSize", "Alpha", "HighSeeds"]),
    ],
)
def test_sort_search_results(sort_by: str, expected_names: list[str]) -> None:
    items = [
        SearchResult("Alpha", 500, 1, 0, "u1", ""),
        SearchResult("HighSeeds", 100, 50, 5, "u2", ""),
        SearchResult("MidSize", 1000, 10, 1, "u3", ""),
    ]
    sorted_items = sort_search_results(items, sort_by)
    assert [r.file_name for r in sorted_items] == expected_names


def test_sort_torrents_newest_completed_first() -> None:
    t1 = _torrent("1", name="Older", state="uploading", progress=1.0, completion_on=100)
    t2 = _torrent("2", name="Newer", state="uploading", progress=1.0, completion_on=200)
    t3 = _torrent("3", name="Alpha", state="uploading", progress=1.0, completion_on=200)
    assert [t.hash for t in sort_torrents([t1, t2, t3])] == ["3", "2", "1"]


def test_find_new_hashes() -> None:
    before = {"a", "b"}
    current = [_torrent("a"), _torrent("b"), _torrent("c"), _torrent("")]
    assert find_new_hashes(before, current) == {"c"}


def test_select_live_torrents_prioritizes_targets_and_downloading() -> None:
    target = _torrent("t1", state="downloading", progress=0.2)
    other_dl = _torrent("t2", state="stalledDL", progress=0.4)
    seeding = _torrent("t3", state="uploading", progress=1.0)
    paused = _torrent("t4", state="pausedDL", progress=0.1)

    selected = select_live_torrents([seeding, other_dl, paused, target], {"t1"})
    assert [t.hash for t in selected] == ["t1", "t2"]


def test_parse_destinations() -> None:
    parsed = parse_destinations({"1": ("Movies", "/media/plex/Movies")})
    assert parsed["1"].label == "Movies"
    assert parsed["1"].path == "/media/plex/Movies"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  magnet:?xt=urn:btih:abc  ", "magnet:?xt=urn:btih:abc"),
        ('"magnet:?xt=urn:btih:abc"', "magnet:?xt=urn:btih:abc"),
        ("  'https://example.com/a.torrent'  ", "https://example.com/a.torrent"),
        ('  "  https://example.com/a.torrent  " ', "https://example.com/a.torrent"),
        ('"unmatched', '"unmatched'),
    ],
)
def test_normalize_torrent_link(raw: str, expected: str) -> None:
    assert normalize_torrent_link(raw) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("magnet:?xt=urn:btih:123456", True),
        ("MAGNET:?xt=urn:btih:123456&dn=Ubuntu", True),
        ('"https://example.com/ubuntu.torrent"', True),
        ("http://localhost:8080/test.torrent", True),
        ("magnet:", False),
        ("magnet:?", False),
        ("https://", False),
        ("ftp://example.com/file.torrent", False),
        ("ubuntu 24.04", False),
        ("magnet:?xt=1 extra", False),
        ("", False),
    ],
)
def test_is_torrent_link(text: str, expected: bool) -> None:
    assert is_torrent_link(text) is expected


@pytest.mark.parametrize(
    ("selector", "expected_path"),
    [
        ("1", "/media/plex/Movies"),
        (" 2 ", "/media/plex/Series"),
        ("movies", "/media/plex/Movies"),
        ("SERIES", "/media/plex/Series"),
        ("unknown", None),
        ("", None),
    ],
)
def test_resolve_destination(selector: str, expected_path: str | None) -> None:
    destinations = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    resolved = resolve_destination(destinations, selector)
    assert (resolved.path if resolved else None) == expected_path
