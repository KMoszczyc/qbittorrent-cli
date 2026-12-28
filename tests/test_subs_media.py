"""Tests for qbit_cli.subs_media."""

from __future__ import annotations

import hashlib
import json
import struct
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from qbit_cli.models import Destination, SubtitleTrack, VideoMediaInfo
from qbit_cli import subs_media
from qbit_cli.subs_media import (
    check_sidecars_for_languages,
    compute_napiprojekt_hash,
    compute_opensubtitles_hash,
    determine_needed_languages,
    discover_video_files,
    enrich_video_hashes,
    extract_release_group,
    filter_embedded_languages,
    find_existing_sidecar,
    is_within_destinations,
    normalize_language_code,
    parse_frame_rate,
    parse_video_metadata,
    probe_video_subtitles,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("en", "en"),
        ("eng", "en"),
        ("English", "en"),
        ("en-US", "en"),
        ("pl", "pl"),
        ("POL", "pl"),
        ("polski", "pl"),
        ("pl_PL", "pl"),
        ("ger", "de"),
        ("   ", ""),
    ],
)
def test_normalize_language_code(raw: str, expected: str) -> None:
    assert normalize_language_code(raw) == expected


def test_discover_video_files_filters_samples_and_extras(tmp_path: Path) -> None:
    movie_dir = tmp_path / "Dune.2024"
    movie_dir.mkdir()
    main = movie_dir / "Dune.Part.Two.2024.2160p.mkv"
    main.write_bytes(b"video")
    (movie_dir / "Dune.2024.sample.mkv").write_bytes(b"sample")
    (movie_dir / "readme.txt").write_text("hi", encoding="utf-8")
    extras = movie_dir / "Extras"
    extras.mkdir()
    (extras / "Making.Of.mkv").write_bytes(b"extra")

    assert discover_video_files(str(movie_dir)) == [str(main.resolve())]
    assert discover_video_files(str(main)) == [str(main.resolve())]
    assert discover_video_files(str(movie_dir / "readme.txt")) == []
    assert discover_video_files(str(tmp_path / "does-not-exist")) == []


def test_discover_video_files_keeps_sample_if_only_video(tmp_path: Path) -> None:
    only = tmp_path / "clip.sample.mkv"
    only.write_bytes(b"video")
    assert discover_video_files(str(tmp_path)) == [str(only.resolve())]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/media/plex/Movies/Dune.2024/Dune.mkv", True),
        ("/media/plex/Series/Show/S01E01.mkv", True),
        ("/media/plex/Movies", True),
        ("/media/plex/MoviesOther/x.mkv", False),
        ("/home/user/Downloads/ubuntu.iso", False),
        ("", False),
    ],
)
def test_is_within_destinations_posix(path: str, expected: bool) -> None:
    dests = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    assert is_within_destinations(path, dests) is expected


def test_compute_opensubtitles_hash_and_napiprojekt_hash(tmp_path: Path) -> None:
    small = tmp_path / "tiny.mkv"
    small.write_bytes(b"abc")
    assert compute_opensubtitles_hash(str(small)) == ("", 3)
    assert compute_napiprojekt_hash(str(small)) == hashlib.md5(b"abc").hexdigest()

    empty = tmp_path / "empty.mkv"
    empty.write_bytes(b"")
    assert compute_napiprojekt_hash(str(empty)) == ""

    head = struct.pack("<8192Q", *range(8192))
    tail = struct.pack("<8192Q", *range(100, 8292))
    big = tmp_path / "big.mkv"
    big.write_bytes(head + tail)
    expected_sum = (
        len(head) + len(tail) + sum(range(8192)) + sum(range(100, 8292))
    ) & (0xFFFFFFFFFFFFFFFF)
    os_hash, size = compute_opensubtitles_hash(str(big))
    assert size == len(head) + len(tail)
    assert os_hash == f"{expected_sum:016x}"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("24000/1001", 23.976),
        ("25/1", 25.0),
        ("29.97", 29.97),
        ("0/0", 23.976),
        ("invalid", 23.976),
    ],
)
def test_parse_frame_rate(raw: str, expected: float) -> None:
    assert parse_frame_rate(raw) == expected


def test_probe_video_subtitles_parses_json_and_handles_missing_binary() -> None:
    fake_output = json.dumps(
        {
            "streams": [
                {"codec_type": "video", "avg_frame_rate": "24000/1001"},
                {
                    "codec_type": "subtitle",
                    "codec_name": "dvd_subtitle",
                    "tags": {"language": "eng", "title": "English VOBSUB"},
                    "disposition": {"forced": 0, "hearing_impaired": 0},
                },
                {
                    "codec_type": "subtitle",
                    "codec_name": "subrip",
                    "tags": {"language": "pol", "title": "Polish SDH"},
                    "disposition": {"forced": 0, "hearing_impaired": 1},
                },
            ]
        }
    )
    mock_proc = subprocess.CompletedProcess(
        args=["ffprobe"], returncode=0, stdout=fake_output, stderr=""
    )
    with patch("subprocess.run", return_value=mock_proc):
        tracks, fps = probe_video_subtitles("movie.mkv")
    assert fps == 23.976
    assert len(tracks) == 2
    assert tracks[0].codec == "dvd_subtitle"
    assert tracks[0].language == "en"
    assert not tracks[0].is_safe_text
    assert tracks[1].codec == "subrip"
    assert tracks[1].language == "pl"
    assert tracks[1].hearing_impaired is True
    assert tracks[1].is_safe_text

    with patch("subprocess.run", side_effect=FileNotFoundError):
        assert probe_video_subtitles("movie.mkv") == ((), 23.976)


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        ("Dune.Part.Two.2024.2160p.WEB-DL.DDP5.1.H265-FLUX", "FLUX"),
        ("LOTR.2001.EXTENDED.1080p.BluRay.x265-FraMeSToR", "FraMeSToR"),
        ("Show.S01E01.1080p.WEB-DL", ""),
        ("Movie.2020.1080p.BluRay.x264", ""),
    ],
)
def test_extract_release_group(stem: str, expected: str) -> None:
    assert extract_release_group(stem) == expected


@pytest.mark.parametrize(
    ("path", "title", "year", "season", "episode", "group"),
    [
        (
            "/media/Movies/Dune.Part.Two.2024.2160p.WEB-DL.x265-FLUX.mkv",
            "Dune Part Two",
            2024,
            None,
            None,
            "FLUX",
        ),
        (
            "/media/Series/Severance/Severance.S02E03.1080p.WEB-DL.DDP5.1-NTb.mkv",
            "Severance",
            None,
            2,
            3,
            "NTb",
        ),
        (
            "/media/Series/Dark/Dark.1x05.720p.HDTV.x264-LOL.mkv",
            "Dark",
            None,
            1,
            5,
            "LOL",
        ),
    ],
)
def test_parse_video_metadata(
    path: str,
    title: str,
    year: int | None,
    season: int | None,
    episode: int | None,
    group: str,
) -> None:
    info = parse_video_metadata(path, probe=False, compute_hashes=False)
    assert info.title == title
    assert info.year == year
    assert info.season == season
    assert info.episode == episode
    assert info.release_group == group


def test_find_existing_sidecar_and_determine_needed_languages(tmp_path: Path) -> None:
    video_file = tmp_path / "LOTR.2001.mkv"
    video_file.write_bytes(b"v")
    en_sidecar = tmp_path / "LOTR.2001.en.sdh.srt"
    en_sidecar.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")

    assert find_existing_sidecar(str(video_file), "en") == str(en_sidecar)
    assert find_existing_sidecar(str(video_file), "pl") is None

    info = VideoMediaInfo(
        path=str(video_file),
        title="LOTR",
        embedded_tracks=(
            SubtitleTrack(codec="dvd_subtitle", language="pl"),
            SubtitleTrack(codec="ass", language="fr"),
        ),
    )
    needed, skipped = determine_needed_languages(info, ("en", "pl", "fr"))
    assert needed == ["pl", "fr"]
    assert len(skipped) == 1
    assert skipped[0].status == "skipped_sidecar"

    needed_force, skipped_force = determine_needed_languages(
        info, ("en", "pl"), force=True
    )
    assert needed_force == ["en", "pl"]
    assert skipped_force == []


def test_determine_needed_languages_skips_only_non_forced_safe_text() -> None:
    info = VideoMediaInfo(
        path="/nonexistent/movie.mkv",
        title="Movie",
        embedded_tracks=(
            SubtitleTrack(codec="subrip", language="en", forced=False),
            SubtitleTrack(codec="subrip", language="pl", forced=True),
        ),
    )
    needed, skipped = determine_needed_languages(info, ("en", "pl"))
    assert needed == ["pl"]
    assert len(skipped) == 1
    assert skipped[0].language == "en"
    assert skipped[0].status == "skipped_embedded"


@pytest.mark.parametrize(
    ("langs", "force", "expected_remaining", "expected_skipped"),
    [
        (("en", "pl"), False, ["pl"], ["en"]),
        (("en", "pl"), True, ["en", "pl"], []),
        (("EN", " "), False, [], ["en"]),
    ],
)
def test_check_sidecars_for_languages(
    tmp_path: Path,
    langs: tuple[str, ...],
    force: bool,
    expected_remaining: list[str],
    expected_skipped: list[str],
) -> None:
    video = tmp_path / "Movie.2024.mkv"
    video.write_bytes(b"v")
    (tmp_path / "Movie.2024.en.srt").write_text("hi", encoding="utf-8")

    remaining, skipped = check_sidecars_for_languages(str(video), langs, force=force)
    assert remaining == expected_remaining
    assert [r.language for r in skipped] == expected_skipped
    assert all(r.status == "skipped_sidecar" for r in skipped)


@pytest.mark.parametrize(
    ("candidate_langs", "force", "expected_needed", "expected_skipped"),
    [
        (["en", "pl"], False, ["pl"], ["en"]),
        (["en", "pl"], True, ["en", "pl"], []),
    ],
)
def test_filter_embedded_languages(
    candidate_langs: list[str],
    force: bool,
    expected_needed: list[str],
    expected_skipped: list[str],
) -> None:
    info = VideoMediaInfo(
        path="/nonexistent/movie.mkv",
        title="Movie",
        embedded_tracks=(
            SubtitleTrack(codec="subrip", language="en", forced=False),
            SubtitleTrack(codec="subrip", language="pl", forced=True),
        ),
    )
    needed, skipped = filter_embedded_languages(info, candidate_langs, force=force)
    assert needed == expected_needed
    assert [r.language for r in skipped] == expected_skipped
    assert all(r.status == "skipped_embedded" for r in skipped)


@pytest.mark.parametrize(
    ("need_os", "need_napi", "expect_os_call", "expect_napi_call"),
    [
        (True, False, True, False),
        (True, True, True, True),
        (False, True, False, True),
        (False, False, False, False),
    ],
)
def test_enrich_video_hashes_computes_only_requested(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    need_os: bool,
    need_napi: bool,
    expect_os_call: bool,
    expect_napi_call: bool,
) -> None:
    video = tmp_path / "Movie.2024.mkv"
    video.write_bytes(b"video-bytes")
    calls: list[str] = []

    def fake_os(path: str) -> tuple[str, int]:
        calls.append("os")
        return "oshash123", 11

    def fake_napi(path: str) -> str:
        calls.append("napi")
        return "napihash456"

    monkeypatch.setattr(subs_media, "compute_opensubtitles_hash", fake_os)
    monkeypatch.setattr(subs_media, "compute_napiprojekt_hash", fake_napi)

    base = VideoMediaInfo(path=str(video), title="Movie")
    enriched = enrich_video_hashes(base, need_os_hash=need_os, need_napi_hash=need_napi)
    expected_calls = []
    if expect_os_call:
        expected_calls.append("os")
    if expect_napi_call:
        expected_calls.append("napi")
    assert calls == expected_calls
    assert enriched.file_size == 11
    assert enriched.os_hash == ("oshash123" if expect_os_call else "")
    assert enriched.napi_hash == ("napihash456" if expect_napi_call else "")
