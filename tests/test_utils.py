"""Tests for qbit_cli.utils."""

from __future__ import annotations

import base64
from datetime import datetime

import pytest

from qbit_cli.models import Destination, SearchResult, TorrentInfo
from qbit_cli.utils import (
    extract_btih,
    extract_search_id,
    find_new_hashes,
    find_torrent_by_hash,
    probe_existing_torrent,
    fmt_eta,
    fmt_size,
    fmt_speed,
    fmt_timestamp,
    filter_torrents_by_query,
    fmt_upload_date,
    fmt_upload_year,
    fold_diacritics,
    infer_auto_destination,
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

GIB = 1024**3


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
    ("pub_date", "expected"),
    [
        (-1, "-"),
        (0, "-"),
        (1735689600, datetime.fromtimestamp(1735689600).strftime("%Y")),
    ],
)
def test_fmt_upload_year(pub_date: int, expected: str) -> None:
    assert fmt_upload_year(pub_date) == expected


@pytest.mark.parametrize(
    ("pub_date", "expected"),
    [
        (-1, "-"),
        (0, "-"),
        (1720000000, datetime.fromtimestamp(1720000000).strftime("%Y-%m-%d")),
    ],
)
def test_fmt_upload_date(pub_date: int, expected: str) -> None:
    assert fmt_upload_date(pub_date) == expected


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


@pytest.mark.parametrize(
    ("priority", "expected_url"),
    [
        ("quality", "magnet:?xt=quality"),
        ("fast", "magnet:?xt=fast"),
    ],
)
def test_sort_search_results_best(priority: str, expected_url: str) -> None:
    high_seeds_cam = SearchResult(
        "Movie.2025.HDCAM", int(2 * GIB), 500, 10, "magnet:?xt=cam", ""
    )
    quality_4k = SearchResult(
        "Movie.2025.2160p.DV.HDR.x265.EAC3",
        int(22 * GIB),
        25,
        2,
        "magnet:?xt=quality",
        "",
    )
    fast_1080 = SearchResult(
        "Movie.2025.1080p.WEB-DL.x265.EAC3",
        int(8 * GIB),
        800,
        20,
        "magnet:?xt=fast",
        "",
    )
    sorted_items = sort_search_results(
        [high_seeds_cam, fast_1080, quality_4k],
        "best",
        query="movie 2025",
        priority=priority,
    )
    assert sorted_items[0].file_url == expected_url


def test_sort_torrents_newest_completed_first() -> None:
    t1 = _torrent("1", name="Older", state="uploading", progress=1.0, completion_on=100)
    t2 = _torrent("2", name="Newer", state="uploading", progress=1.0, completion_on=200)
    t3 = _torrent("3", name="Alpha", state="uploading", progress=1.0, completion_on=200)
    assert [t.hash for t in sort_torrents([t1, t2, t3])] == ["3", "2", "1"]


@pytest.mark.parametrize(
    ("query", "expected_hashes"),
    [
        ("", ["1", "2", "3"]),
        ("lord", ["1", "2"]),
        ("two towers", ["1"]),
        ("LORD_OF", ["1", "2"]),
        ("nonexistent", []),
    ],
)
def test_filter_torrents_by_query(query: str, expected_hashes: list[str]) -> None:
    torrents = [
        _torrent("1", name="The.Lord.of.the.Rings.The.Two.Towers.2002.mkv"),
        _torrent("2", name="The-Lord-of-the-Rings-Fellowship.mkv"),
        _torrent("3", name="Dune.Part.Two.2024.mkv"),
    ]
    assert [
        t.hash for t in filter_torrents_by_query(torrents, query)
    ] == expected_hashes


def test_find_new_hashes() -> None:
    before = {"a", "b"}
    current = [_torrent("a"), _torrent("b"), _torrent("c"), _torrent("")]
    assert find_new_hashes(before, current) == {"c"}


@pytest.mark.parametrize(
    ("expected_hash", "expected_match"),
    [
        ("abc123", "abc123"),
        ("ABC123", "abc123"),
        ("v1hash", "primary"),
        ("V1HASH", "primary"),
        ("", None),
        ("   ", None),
        ("missing", None),
    ],
)
def test_find_torrent_by_hash(expected_hash: str, expected_match: str | None) -> None:
    torrents = [
        _torrent("abc123"),
        TorrentInfo(
            hash="primary",
            name="T2",
            size=1000,
            downloaded=500,
            progress=0.5,
            dlspeed=100,
            eta=10,
            state="downloading",
            ratio=0.0,
            completion_on=0,
            save_path="/media/plex/Movies",
            infohash_v1="v1hash",
        ),
    ]
    found = find_torrent_by_hash(torrents, expected_hash)
    assert (found.hash if found else None) == expected_match


@pytest.mark.parametrize(
    ("state", "expected_hash", "expect_none", "expect_ok", "expect_hashes"),
    [
        ("downloading", "abc123", False, True, {"abc123"}),
        ("uploading", "V1HASH", False, True, {"primary"}),
        ("error", "abc123", False, False, set()),
        ("downloading", None, True, False, set()),
        ("downloading", "missing", True, False, set()),
    ],
)
def test_probe_existing_torrent(
    state: str,
    expected_hash: str | None,
    expect_none: bool,
    expect_ok: bool,
    expect_hashes: set[str],
) -> None:
    torrents = [
        _torrent("abc123", state=state),
        TorrentInfo(
            hash="primary",
            name="T2",
            size=1000,
            downloaded=500,
            progress=0.5,
            dlspeed=100,
            eta=10,
            state="uploading",
            ratio=0.0,
            completion_on=0,
            save_path="/media/plex/Movies",
            infohash_v1="v1hash",
        ),
    ]
    probe = probe_existing_torrent(torrents, expected_hash)
    if expect_none:
        assert probe is None
    else:
        assert probe is not None
        assert probe.already_existed is True
        assert probe.ok is expect_ok
        assert probe.hashes == expect_hashes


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
    ("link", "expected"),
    [
        (
            "magnet:?xt=urn:btih:0123456789ABCDEF0123456789abcdef01234567&dn=Test",
            "0123456789abcdef0123456789abcdef01234567",
        ),
        (
            "magnet:?xt=urn:btih:"
            + base64.b32encode(bytes.fromhex("a" * 40)).decode("ascii"),
            "a" * 40,
        ),
        ("magnet:?xt=urn:btih:short", None),
        ("https://example.com/file.torrent", None),
    ],
)
def test_extract_btih(link: str, expected: str | None) -> None:
    assert extract_btih(link) == expected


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


@pytest.mark.parametrize(
    ("query", "title", "expected_path"),
    [
        ("dune 2024", "Dune.2024.2160p.mkv", "/media/plex/Movies"),
        ("severance", "Severance.S02E01.2160p.mkv", "/media/plex/Series"),
        ("andor s01", "Andor.Season.1.1080p", "/media/plex/Series"),
    ],
)
def test_infer_auto_destination(query: str, title: str, expected_path: str) -> None:
    destinations = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    chosen = infer_auto_destination(destinations, query, title)
    assert chosen is not None
    assert chosen.path == expected_path


def test_infer_auto_destination_empty() -> None:
    assert infer_auto_destination({}, "dune") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("wśród nocnej ciszy", "wsrod nocnej ciszy"),
        ("Łódź Źdźbło", "Lodz Zdzblo"),
        ("Straße Øresund Æon", "Strasse Oresund AEon"),
        ("dune 2024", "dune 2024"),
    ],
)
def test_fold_diacritics(text: str, expected: str) -> None:
    assert fold_diacritics(text) == expected
