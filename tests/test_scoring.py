"""Tests for qbit_cli.scoring."""

from __future__ import annotations

import pytest

from qbit_cli.models import SearchResult
from qbit_cli.scoring import (
    detect_media_kind,
    parse_release_traits,
    rank_recommendations,
    score_search_result,
    score_size_gib,
)

GIB = 1024**3


@pytest.mark.parametrize(
    ("title", "query", "expected"),
    [
        ("Dune.Part.Two.2024.2160p.WEB-DL.mkv", "dune 2024", "movie"),
        ("Severance.S02E03.2160p.ATVP.WEB-DL.mkv", "severance", "episode"),
        ("Breaking_Bad_1x04_1080p_BluRay.mkv", "", "episode"),
        ("Andor.S01.2160p.DSNP.WEB-DL.x265", "", "season"),
        ("The.Wire.Season.1.1080p.BluRay.x265", "", "season"),
        ("Succession.Complete.Series.1080p.WEB-DL", "", "season"),
        ("Blade.Runner.2049.2160p.BluRay.REMUX", "blade runner", "movie"),
    ],
)
def test_detect_media_kind(title: str, query: str, expected: str) -> None:
    assert detect_media_kind(title, query=query) == expected


@pytest.mark.parametrize(
    (
        "title",
        "expected_res",
        "expected_hdr",
        "expected_bit",
        "expected_vid",
        "expected_aud",
        "expected_dts_only",
        "expected_src",
        "expected_junk",
    ),
    [
        (
            "Dune.2021.2160p.UHD.BluRay.x265.DV.HDR10.DDP5.1",
            "2160p",
            "DV+HDR",
            "10b*",
            "x265",
            "EAC3",
            False,
            "BluRay",
            False,
        ),
        (
            "Movie_1080p_BluRay_10bit_x265_DTS-HD.MA.5.1.mkv",
            "1080p",
            "",
            "10b",
            "x265",
            "DTS",
            True,
            "BluRay",
            False,
        ),
        (
            "Movie.2024.2160p.BluRay.REMUX.HDR10+.TrueHD.7.1.DTS-HD.MA",
            "2160p",
            "HDR10+",
            "10b*",
            "",
            "TrueHD",
            False,
            "REMUX",
            False,
        ),
        (
            "Anime.S01E01.1080p.Hi10P.FLAC.x264.mkv",
            "1080p",
            "",
            "10b",
            "x264",
            "FLAC",
            False,
            "",
            False,
        ),
        (
            "Show.S01E02.1080p.Main10.HEVC.AAC2.0.mp4",
            "1080p",
            "",
            "10b",
            "x265",
            "AAC",
            False,
            "",
            False,
        ),
        (
            "Old.Movie.1080p.WEBRip.8bit.x264.AC3.mkv",
            "1080p",
            "",
            "8b",
            "x264",
            "AC3",
            False,
            "WEBRip",
            False,
        ),
        (
            "New.Movie.2026.1080p.HDTS.x264.mp4",
            "1080p",
            "",
            "-",
            "x264",
            "",
            False,
            "",
            True,
        ),
        (
            "Classic.1999.1080p.BluRay.x265.10bit.EAC3.ts",
            "1080p",
            "",
            "10b",
            "x265",
            "EAC3",
            False,
            "BluRay",
            False,
        ),
        (
            "Broadcast.2025.2160p.HDTV.HLG.H265.PCM",
            "2160p",
            "HLG",
            "10b*",
            "x265",
            "PCM",
            False,
            "HDTV",
            False,
        ),
        (
            "Movie.2024.1080p.HDRip.x264.AAC",
            "1080p",
            "",
            "-",
            "x264",
            "AAC",
            False,
            "",
            False,
        ),
        (
            "Movie.2024.2160p.DoVi.AV1.DDP.5.1",
            "2160p",
            "DV",
            "10b*",
            "AV1",
            "EAC3",
            False,
            "",
            False,
        ),
        (
            "Movie.2024.2160p.WEB-DL.Atmos.H.265",
            "2160p",
            "",
            "-",
            "x265",
            "EAC3",
            False,
            "WEB-DL",
            False,
        ),
    ],
)
def test_parse_release_traits(
    title: str,
    expected_res: str,
    expected_hdr: str,
    expected_bit: str,
    expected_vid: str,
    expected_aud: str,
    expected_dts_only: bool,
    expected_src: str,
    expected_junk: bool,
) -> None:
    traits = parse_release_traits(title)
    assert traits.resolution == expected_res
    assert traits.hdr == expected_hdr
    assert traits.bit_depth == expected_bit
    assert traits.video_codec == expected_vid
    assert traits.audio_codec == expected_aud
    assert traits.dts_only is expected_dts_only
    assert traits.source == expected_src
    assert traits.is_junk is expected_junk


@pytest.mark.parametrize(
    ("size_gib", "media_kind", "remux", "expected_min", "expected_max"),
    [
        (0.0, "movie", False, 0.0, 0.0),
        (15.0, "movie", False, 35.0, 35.0),
        (3.0, "movie", False, -15.0, -15.0),
        (80.0, "movie", False, -25.0, -25.0),
        (75.0, "movie", True, 35.0, 35.0),
        (3.0, "episode", False, 35.0, 35.0),
        (30.0, "season", False, 35.0, 35.0),
        (120.0, "season", True, 35.0, 35.0),
    ],
)
def test_score_size_gib(
    size_gib: float,
    media_kind: str,
    remux: bool,
    expected_min: float,
    expected_max: float,
) -> None:
    score = score_size_gib(size_gib, media_kind=media_kind, remux=remux)
    assert expected_min <= score <= expected_max


def test_score_search_result_image_quality_over_starved_4k() -> None:
    good_4k = SearchResult(
        "Dune.2024.2160p.WEB-DL.DV.HDR.x265.DDP5.1",
        int(15 * GIB),
        40,
        5,
        "magnet:?xt=urn:btih:1",
        "",
    )
    good_1080p = SearchResult(
        "Dune.2024.1080p.BluRay.10bit.x265.EAC3",
        int(13 * GIB),
        40,
        5,
        "magnet:?xt=urn:btih:2",
        "",
    )
    starved_4k = SearchResult(
        "Dune.2024.2160p.WEBRip.x265.AAC",
        int(3.8 * GIB),
        40,
        5,
        "magnet:?xt=urn:btih:3",
        "",
    )
    assert score_search_result(good_4k) > score_search_result(good_1080p)
    assert score_search_result(good_1080p) > score_search_result(starved_4k)


def test_score_search_result_penalizes_dts_only() -> None:
    eac3 = SearchResult(
        "Film.2024.2160p.BluRay.10bit.x265.EAC3",
        int(14 * GIB),
        30,
        2,
        "magnet:?xt=urn:btih:1",
        "",
    )
    dts_only = SearchResult(
        "Film.2024.2160p.BluRay.10bit.x265.DTS-HD.MA.5.1",
        int(14 * GIB),
        30,
        2,
        "magnet:?xt=urn:btih:2",
        "",
    )
    assert score_search_result(eac3) > score_search_result(dts_only)


def test_score_search_result_remux_profile_flips_winner() -> None:
    encode = SearchResult(
        "Blade.Runner.2049.2160p.BluRay.HDR.x265.DDP5.1",
        int(16 * GIB),
        50,
        3,
        "magnet:?xt=urn:btih:1",
        "",
    )
    remux = SearchResult(
        "Blade.Runner.2049.2160p.UHD.BluRay.REMUX.DV.HDR.TrueHD.7.1",
        int(75 * GIB),
        20,
        2,
        "magnet:?xt=urn:btih:2",
        "",
    )
    assert score_search_result(encode, remux=False) > score_search_result(
        remux, remux=False
    )
    assert score_search_result(remux, remux=True) > score_search_result(
        encode, remux=True
    )


def test_score_search_result_scales_for_tv_episodes() -> None:
    ep_3gb = SearchResult(
        "Severance.S02E03.2160p.WEB-DL.DV.HDR.x265.DDP5.1",
        int(3.2 * GIB),
        50,
        5,
        "magnet:?xt=urn:btih:1",
        "",
    )
    ep_16gb = SearchResult(
        "Severance.S02E03.2160p.WEB-DL.DV.HDR.x265.DDP5.1",
        int(16.0 * GIB),
        50,
        5,
        "magnet:?xt=urn:btih:2",
        "",
    )
    assert score_search_result(ep_3gb, query="severance s02e03") > score_search_result(
        ep_16gb, query="severance s02e03"
    )


@pytest.mark.parametrize(
    ("title", "expected_edition"),
    [
        ("Lord.of.the.Rings.2001.EXTENDED.2160p.BluRay.x265", "EXT"),
        ("Lord.of.the.Rings.2001.Ext.Rem.2160p.x265", "EXT"),
        ("Gladiator.2000.Extended.Cut.2160p.HDR.x265", "EXT"),
        ("Blade.Runner.1982.Final.Cut.2160p.DV.x265", "DC"),
        ("Aliens.1986.Director's Cut.1080p.BluRay.x265", "DC"),
        ("Kingdom.of.Heaven.2005.Directors.Cut.2160p.x265", "DC"),
        ("Batman.v.Superman.2016.Ultimate.Edition.2160p", "DC"),
        ("Dune.Part.Two.2024.2160p.WEB-DL.DV.HDR.x265", ""),
        ("Lord.of.the.Rings.2001.THEATRICAL.1080p.mkv", ""),
    ],
)
def test_parse_release_traits_edition(title: str, expected_edition: str) -> None:
    assert parse_release_traits(title).edition == expected_edition


@pytest.mark.parametrize(
    ("size_gib", "remux", "extended", "expected"),
    [
        (24.0, False, True, 35.0),
        (139.0, True, True, 35.0),
    ],
)
def test_score_size_gib_extended_widens_movie_bounds(
    size_gib: float, remux: bool, extended: bool, expected: float
) -> None:
    assert (
        score_size_gib(size_gib, media_kind="movie", remux=remux, extended=extended)
        == expected
    )


def test_score_search_result_favors_extended_and_directors_cut() -> None:
    theatrical = SearchResult(
        "LOTR.2001.2160p.HDR.x265.EAC3",
        int(15 * GIB),
        150,
        5,
        "magnet:?xt=urn:btih:1",
        "",
    )
    extended = SearchResult(
        "LOTR.2001.EXTENDED.2160p.HDR.x265.EAC3",
        int(15 * GIB),
        150,
        5,
        "magnet:?xt=urn:btih:2",
        "",
    )
    directors_cut = SearchResult(
        "LOTR.2001.Directors.Cut.2160p.HDR.x265.EAC3",
        int(15 * GIB),
        150,
        5,
        "magnet:?xt=urn:btih:3",
        "",
    )
    tiny_extended = SearchResult(
        "LOTR.2001.EXTENDED.1080p.x264",
        int(1.4 * GIB),
        400,
        10,
        "magnet:?xt=urn:btih:4",
        "",
    )
    assert score_search_result(extended) > score_search_result(theatrical)
    assert score_search_result(directors_cut) > score_search_result(theatrical)
    assert score_search_result(theatrical) > score_search_result(tiny_extended)


def test_score_search_result_prefers_well_seeded_over_barely_seeded() -> None:
    low_seed = SearchResult(
        "LOTR.2001.2160p.HDR.x265.EAC3",
        int(14.7 * GIB),
        3,
        1,
        "magnet:?xt=urn:btih:1",
        "",
    )
    high_seed = SearchResult(
        "LOTR.2001.2160p.HDR",
        int(14.7 * GIB),
        190,
        10,
        "magnet:?xt=urn:btih:2",
        "",
    )
    assert score_search_result(high_seed) > score_search_result(low_seed)


def test_rank_recommendations_excludes_junk_and_zero_seeds() -> None:
    best = SearchResult(
        "Movie.2025.2160p.DV.HDR.x265.EAC3",
        int(15 * GIB),
        30,
        2,
        "magnet:?xt=urn:btih:1",
        "",
    )
    second = SearchResult(
        "Movie.2025.1080p.BluRay.10bit.x265.EAC3",
        int(12 * GIB),
        25,
        2,
        "magnet:?xt=urn:btih:2",
        "",
    )
    third = SearchResult(
        "Movie.2025.1080p.WEB-DL.x264.AAC",
        int(8 * GIB),
        20,
        1,
        "magnet:?xt=urn:btih:3",
        "",
    )
    fourth = SearchResult(
        "Movie.2025.720p.HDTV.x264",
        int(3 * GIB),
        10,
        1,
        "magnet:?xt=urn:btih:4",
        "",
    )
    junk = SearchResult(
        "Movie.2025.1080p.HDCAM.x264",
        int(12 * GIB),
        500,
        50,
        "magnet:?xt=urn:btih:5",
        "",
    )
    dead = SearchResult(
        "Movie.2025.2160p.DV.HDR.x265.EAC3",
        int(15 * GIB),
        0,
        0,
        "magnet:?xt=urn:btih:6",
        "",
    )

    ranks, candidates = rank_recommendations(
        [dead, junk, fourth, third, second, best], query="movie 2025"
    )
    assert [c.file_url for c in candidates] == [
        best.file_url,
        second.file_url,
        third.file_url,
        fourth.file_url,
    ]
    assert ranks[best] == 1
    assert ranks[second] == 2
    assert ranks[third] == 3
    assert fourth not in ranks
    assert junk not in ranks
    assert dead not in ranks
