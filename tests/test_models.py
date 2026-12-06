"""Tests for qbit_cli.models."""

from __future__ import annotations

import pytest

from qbit_cli.models import SearchResult, TorrentInfo


@pytest.mark.parametrize(
    ("raw", "expected_url"),
    [
        (
            {
                "fileName": "Movie.mkv",
                "fileSize": 1024,
                "nbSeeders": 10,
                "nbLeechers": 2,
                "fileUrl": "magnet:?xt=urn:btih:abc",
                "descrLink": "https://example.com/1",
            },
            "magnet:?xt=urn:btih:abc",
        ),
        (
            {
                "fileName": None,
                "fileSize": None,
                "nbSeeders": None,
                "nbLeechers": None,
                "fileUrl": "",
                "descrLink": "https://example.com/fallback",
            },
            "https://example.com/fallback",
        ),
    ],
)
def test_search_result_from_api_and_download_url(raw: dict, expected_url: str) -> None:
    result = SearchResult.from_api(raw)
    assert result.download_url == expected_url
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
