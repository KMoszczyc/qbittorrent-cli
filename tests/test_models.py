"""Tests for qbit_cli.models."""

from __future__ import annotations

import pytest

from qbit_cli.models import (
    AddTorrentResult,
    ReleaseTraits,
    SearchResult,
    TorrentInfo,
    _parse_pub_date,
)


@pytest.mark.parametrize(
    ("raw", "expected_url", "expected_pub", "expected_engine", "expected_plugin"),
    [
        (
            {
                "fileName": "Movie.mkv",
                "fileSize": 1024,
                "nbSeeders": 10,
                "nbLeechers": 2,
                "fileUrl": "magnet:?xt=urn:btih:abc",
                "descrLink": "https://example.com/1",
                "pubDate": 1735689600,
                "engineName": "1337x",
            },
            "magnet:?xt=urn:btih:abc",
            1735689600,
            "1337x",
            False,
        ),
        (
            {
                "fileName": None,
                "fileSize": None,
                "nbSeeders": None,
                "nbLeechers": None,
                "fileUrl": "",
                "descrLink": "https://example.com/fallback",
                "pub_date": 1700000000,
                "engineName": "limetorrents",
            },
            "https://example.com/fallback",
            1700000000,
            "limetorrents",
            True,
        ),
        (
            {
                "fileName": "NoMeta.mkv",
                "fileSize": 500,
                "nbSeeders": 1,
                "nbLeechers": 0,
                "fileUrl": "https://example.com/a.torrent",
                "descrLink": "",
            },
            "https://example.com/a.torrent",
            -1,
            "",
            False,
        ),
    ],
)
def test_search_result_from_api_and_download_url(
    raw: dict,
    expected_url: str,
    expected_pub: int,
    expected_engine: str,
    expected_plugin: bool,
) -> None:
    result = SearchResult.from_api(raw)
    assert result.download_url == expected_url
    assert result.pub_date == expected_pub
    assert result.engine_name == expected_engine
    assert result.use_plugin_downloader is expected_plugin
    assert result.file_size >= 0
    assert result.seeders >= 0
    assert result.leechers >= 0


@pytest.mark.parametrize(
    ("raw", "expected_completed", "expected_downloading", "expected_dl"),
    [
        (
            {
                "hash": "h1",
                "name": "Active",
                "size": 1000,
                "completed": 400,
                "progress": 0.4,
                "dlspeed": 500,
                "eta": 120,
                "state": "downloading",
                "ratio": 0.1,
                "completion_on": -1,
                "save_path": "/media/plex/Movies",
            },
            False,
            True,
            400,
        ),
        (
            {
                "hash": "h2",
                "name": "Meta",
                "total_size": 2000,
                "downloaded": 500,
                "progress": 0.25,
                "state": "metaDL",
            },
            False,
            True,
            500,
        ),
        (
            {
                "hash": "h3",
                "name": "FallbackDownloaded",
                "size": 1000,
                "progress": 0.5,
                "state": "stalledDL",
            },
            False,
            True,
            500,
        ),
        (
            {
                "hash": "h4",
                "name": "Done",
                "size": 1000,
                "completed": 1000,
                "progress": 1.0,
                "state": "uploading",
                "completion_on": 1700000000,
            },
            True,
            False,
            1000,
        ),
        (
            {
                "hash": "h5",
                "name": "PausedIncomplete",
                "size": 1000,
                "progress": 0.3,
                "state": "pausedDL",
            },
            False,
            False,
            300,
        ),
    ],
)
def test_torrent_info_from_api_and_states(
    raw: dict,
    expected_completed: bool,
    expected_downloading: bool,
    expected_dl: int,
) -> None:
    torrent = TorrentInfo.from_api(raw)
    assert torrent.is_completed is expected_completed
    assert torrent.is_downloading is expected_downloading
    assert torrent.downloaded == expected_dl


@pytest.mark.parametrize(
    ("raw", "expected_failed", "expected_meta", "expected_live"),
    [
        (
            {"hash": "1", "state": "metaDL", "size": 0, "num_seeds": 0},
            False,
            False,
            False,
        ),
        (
            {"hash": "2", "state": "stalledDL", "size": 1000, "num_seeds": 0},
            False,
            True,
            False,
        ),
        (
            {"hash": "3", "state": "stalledDL", "size": 1000, "num_seeds": 2},
            False,
            True,
            True,
        ),
        (
            {
                "hash": "4",
                "state": "stalledDL",
                "size": 1000,
                "num_complete": 4,
            },
            False,
            True,
            True,
        ),
        (
            {
                "hash": "5",
                "state": "stalledDL",
                "size": 1000,
                "availability": 1.0,
            },
            False,
            True,
            True,
        ),
        (
            {
                "hash": "6",
                "state": "error",
                "size": 1000,
                "num_seeds": 5,
            },
            True,
            True,
            False,
        ),
        (
            {
                "hash": "7",
                "state": "uploading",
                "size": 1000,
                "progress": 1.0,
            },
            False,
            True,
            True,
        ),
    ],
)
def test_torrent_info_swarm_properties(
    raw: dict,
    expected_failed: bool,
    expected_meta: bool,
    expected_live: bool,
) -> None:
    torrent = TorrentInfo.from_api(raw)
    assert torrent.is_failed_state is expected_failed
    assert torrent.metadata_ready is expected_meta
    assert torrent.has_live_swarm is expected_live


@pytest.mark.parametrize(
    ("traits", "expected"),
    [
        (
            ReleaseTraits(
                resolution="2160p",
                hdr="DV+HDR",
                bit_depth="10b*",
                video_codec="x265",
                audio_codec="EAC3",
            ),
            "4K DV+HDR 10b* x265 EAC3",
        ),
        (
            ReleaseTraits(
                resolution="1080p",
                bit_depth="10b",
                video_codec="x265",
                audio_codec="DTS",
                has_dts=True,
                dts_only=True,
            ),
            "1080p 10b x265 DTS!",
        ),
        (
            ReleaseTraits(
                resolution="2160p",
                edition="EXT",
                hdr="DV+HDR",
                bit_depth="10b*",
                video_codec="x265",
                audio_codec="EAC3",
            ),
            "4K EXT DV+HDR 10b* x265 EAC3",
        ),
        (
            ReleaseTraits(
                resolution="2160p",
                source="REMUX",
                edition="DC",
                hdr="HDR",
                bit_depth="10b*",
                audio_codec="TrueHD",
            ),
            "4K REMUX DC HDR 10b* TrueHD",
        ),
        (
            ReleaseTraits(is_junk=True, resolution="1080p"),
            "JUNK 1080p",
        ),
        (ReleaseTraits(), "-"),
    ],
)
def test_release_traits_format_tags(traits: ReleaseTraits, expected: str) -> None:
    assert traits.format_tags() == expected


@pytest.mark.parametrize(
    ("raw_val", "expected"),
    [
        (1720000000, 1720000000),
        (1720000000000, 1720000000),
        ("1720000000.5", 1720000000),
        ("2024-07-03T12:00:00Z", 1720008000),
        ("Wed, 03 Jul 2024 12:00:00 +0000", 1720008000),
        (-1, -1),
        (0, -1),
        ("", -1),
        (None, -1),
        (True, -1),
        ("not-a-date", -1),
    ],
)
def test_parse_pub_date_formats(raw_val: object, expected: int) -> None:
    assert _parse_pub_date(raw_val) == expected


def test_search_result_from_api_added_fallback() -> None:
    item = SearchResult.from_api({"fileName": "Film.2024.mkv", "added": 1720000000})
    assert item.pub_date == 1720000000


@pytest.mark.parametrize(
    (
        "raw",
        "expected_ok",
        "expected_hashes",
        "expected_success",
        "expected_pending",
        "expected_failure",
        "expected_conflict",
    ),
    [
        ("Ok.", True, (), 1, 0, 0, False),
        (" ok. \n", True, (), 1, 0, 0, False),
        (
            '{"added_torrent_ids":["2BA288f93fe20b98ca77ebb2aba7a27aeffbfafe"],'
            '"failure_count":0,"pending_count":0,"success_count":1}',
            True,
            ("2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe",),
            1,
            0,
            0,
            False,
        ),
        (
            '{"added_torrent_ids":[],"failure_count":0,"pending_count":1,"success_count":0}',
            True,
            (),
            0,
            1,
            0,
            False,
        ),
        (
            '{"added_torrent_ids":[],"failure_count":1,"pending_count":0,"success_count":0}',
            False,
            (),
            0,
            0,
            1,
            True,
        ),
        ("Conflict", False, (), 0, 0, 0, True),
        ("HTTP 409: Conflict", False, (), 0, 0, 0, True),
        ("Fails.", False, (), 0, 0, 0, False),
        ("", False, (), 0, 0, 0, False),
        ('{"unexpected": 1}', False, (), 0, 0, 0, False),
        ("{malformed", False, (), 0, 0, 0, False),
    ],
)
def test_add_torrent_result_from_api(
    raw: str,
    expected_ok: bool,
    expected_hashes: tuple[str, ...],
    expected_success: int,
    expected_pending: int,
    expected_failure: int,
    expected_conflict: bool,
) -> None:
    result = AddTorrentResult.from_api(raw)
    assert result.ok is expected_ok
    assert result.added_hashes == expected_hashes
    assert result.success_count == expected_success
    assert result.pending_count == expected_pending
    assert result.failure_count == expected_failure
    assert result.conflict is expected_conflict
    if not expected_ok:
        assert result.reason


def test_torrent_info_content_path_and_subtitle_models() -> None:
    from qbit_cli.models import (
        SubtitleCandidate,
        SubtitleDownloadResult,
        SubtitleTrack,
        TorrentInfo,
        VideoMediaInfo,
    )

    info = TorrentInfo.from_api(
        {
            "hash": "abc",
            "name": "Movie.mkv",
            "save_path": "/media/plex/Movies",
            "content_path": "/media/plex/Movies/Movie.mkv",
        }
    )
    assert info.content_path == "/media/plex/Movies/Movie.mkv"

    assert SubtitleTrack(codec="subrip", language="en").is_safe_text is True
    assert SubtitleTrack(codec="srt", language="pl").is_safe_text is True
    assert SubtitleTrack(codec="webvtt", language="en").is_safe_text is True
    assert SubtitleTrack(codec="mov_text", language="en").is_safe_text is True
    assert SubtitleTrack(codec="dvd_subtitle", language="en").is_safe_text is False
    assert SubtitleTrack(codec="hdmv_pgs_subtitle", language="pl").is_safe_text is False
    assert SubtitleTrack(codec="ass", language="en").is_safe_text is False

    movie = VideoMediaInfo(path="/m.mkv", title="M")
    ep = VideoMediaInfo(path="/s.mkv", title="S", season=1, episode=2)
    assert movie.is_episode is False
    assert ep.is_episode is True

    cand = SubtitleCandidate(
        provider="subdl",
        language="en",
        release_name="M.WEB-DL",
        download_id="id1",
        extra=(("k", "v"),),
    )
    assert cand.extra_dict() == {"k": "v"}

    res = SubtitleDownloadResult(
        video_path="/m.mkv", language="en", status="downloaded", provider="subdl"
    )
    assert res.status == "downloaded"

    from qbit_cli.models import CheckResult

    chk = CheckResult(name="Plex", status="ok", detail="2 library section(s) found")
    assert chk.name == "Plex"
    assert chk.status == "ok"


@pytest.mark.parametrize(
    ("seeders", "file_size", "expected"),
    [
        (-1, 0, True),
        (-1, -1, True),
        (-1, 1024, False),
        (0, 0, False),
        (10, 2048, False),
    ],
)
def test_search_result_is_plugin_error(
    seeders: int, file_size: int, expected: bool
) -> None:
    result = SearchResult(
        file_name="Jackett: api key error!",
        file_size=file_size,
        seeders=seeders,
        leechers=0,
        file_url="",
        descr_link="",
    )
    assert result.is_plugin_error is expected
