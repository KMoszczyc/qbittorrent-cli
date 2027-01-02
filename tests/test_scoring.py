"""Tests for qbit_cli.scoring."""

from __future__ import annotations

import pytest

from qbit_cli.models import SearchResult
from qbit_cli.scoring import (
    detect_media_kind,
    is_acceptable_episode_candidate,
    parse_release_traits,
    rank_recommendations,
    resolve_priority,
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
        int(24 * GIB),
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
    fifth = SearchResult(
        "Movie.2025.720p.x264",
        int(2 * GIB),
        8,
        1,
        "magnet:?xt=urn:btih:7",
        "",
    )
    sixth = SearchResult(
        "Movie.2025.480p.x264",
        int(1 * GIB),
        5,
        1,
        "magnet:?xt=urn:btih:8",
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
        int(24 * GIB),
        0,
        0,
        "magnet:?xt=urn:btih:6",
        "",
    )

    ranks, candidates = rank_recommendations(
        [dead, junk, sixth, fifth, fourth, third, second, best], query="movie 2025"
    )
    assert [c.file_url for c in candidates] == [
        best.file_url,
        second.file_url,
        third.file_url,
        fourth.file_url,
        fifth.file_url,
        sixth.file_url,
    ]
    assert ranks[best] == 1
    assert ranks[second] == 2
    assert ranks[third] == 3
    assert ranks[fourth] == 4
    assert ranks[fifth] == 5
    assert sixth not in ranks
    assert junk not in ranks
    assert dead not in ranks


@pytest.mark.parametrize(
    ("priority", "remux", "expected"),
    [
        ("fast", True, "fast"),
        ("small", False, "small"),
        ("quality", False, "quality"),
        (None, True, "remux"),
        (None, False, "quality"),
    ],
)
def test_resolve_priority(priority: str | None, remux: bool, expected: str) -> None:
    assert resolve_priority(priority=priority, remux=remux) == expected


def test_resolve_priority_invalid_raises() -> None:
    with pytest.raises(ValueError, match="Unknown priority"):
        resolve_priority(priority="bogus")


@pytest.mark.parametrize(
    ("title", "expected_edition", "expected_remastered", "expected_token"),
    [
        ("Movie.2002.REMASTERED.2160p.BluRay.x265", "", True, "RM"),
        ("Movie.2002.4K.REMASTER.2160p.HDR.x265", "", True, "RM"),
        ("Movie.2002.RESTORED.1080p.BluRay.x264", "", True, "RM"),
        ("Movie.2002.EXTENDED.REMASTERED.2160p.HDR.x265", "EXT", True, "EXT RM"),
        ("Movie.2002.Extended.RM4K.1080p.BluRay.x265", "EXT", True, "EXT RM"),
        ("Movie.2002.1080p.BluRay.x265", "", False, ""),
    ],
)
def test_parse_release_traits_remastered(
    title: str,
    expected_edition: str,
    expected_remastered: bool,
    expected_token: str,
) -> None:
    traits = parse_release_traits(title)
    assert traits.edition == expected_edition
    assert traits.remastered is expected_remastered
    if expected_token:
        assert expected_token in traits.format_tags()
    else:
        assert "RM" not in traits.format_tags()


def test_lotr_extended_23gb_beats_starved_11_12gb_4k() -> None:
    opt_18 = SearchResult(
        "The Lord of the Rings The Two Towers 2002 Extended 2160p BluRay DV HDR x265 AC3",
        int(12.5 * GIB),
        86,
        5,
        "magnet:?xt=urn:btih:18",
        "",
    )
    opt_19 = SearchResult(
        "The Lord of the Rings The Two Towers 2002 Extended 2160p BluRay HDR 10bit x265 AAC",
        int(23.3 * GIB),
        58,
        4,
        "magnet:?xt=urn:btih:19",
        "",
    )
    opt_20 = SearchResult(
        "The Lord of the Rings The Two Towers 2002 Extended 2160p BluRay DV HDR 10bit x265 EAC3",
        int(11.3 * GIB),
        36,
        3,
        "magnet:?xt=urn:btih:20",
        "",
    )
    s19 = score_search_result(opt_19, query="lord of the rings two towers")
    assert s19 > score_search_result(opt_18, query="lord of the rings two towers")
    assert s19 > score_search_result(opt_20, query="lord of the rings two towers")


def test_good_1080p_beats_starved_and_sdr_4k() -> None:
    good_4k = SearchResult(
        "Film.2024.2160p.BluRay.DV.HDR.10bit.x265.EAC3",
        int(24 * GIB),
        40,
        2,
        "magnet:?xt=urn:btih:a",
        "",
    )
    good_1080p = SearchResult(
        "Film.2024.1080p.BluRay.10bit.x265.EAC3",
        int(14 * GIB),
        40,
        2,
        "magnet:?xt=urn:btih:b",
        "",
    )
    starved_4k = SearchResult(
        "Film.2024.2160p.BluRay.HDR.10bit.x265.EAC3",
        int(8 * GIB),
        40,
        2,
        "magnet:?xt=urn:btih:c",
        "",
    )
    sdr_4k = SearchResult(
        "Film.2024.2160p.BluRay.x265.EAC3",
        int(11 * GIB),
        40,
        2,
        "magnet:?xt=urn:btih:d",
        "",
    )
    assert score_search_result(good_4k) > score_search_result(good_1080p)
    assert score_search_result(good_1080p) > score_search_result(starved_4k)
    assert score_search_result(good_1080p) > score_search_result(sdr_4k)


@pytest.mark.parametrize(
    ("priority", "expected_url"),
    [
        ("quality", "magnet:?xt=quality"),
        ("remux", "magnet:?xt=remux"),
        ("fast", "magnet:?xt=fast"),
        ("small", "magnet:?xt=small"),
    ],
)
def test_priority_profiles_select_expected_winner(
    priority: str, expected_url: str
) -> None:
    candidates = [
        SearchResult(
            "Film.2024.2160p.BluRay.HDR.10bit.x265.EAC3",
            int(24 * GIB),
            20,
            2,
            "magnet:?xt=quality",
            "",
        ),
        SearchResult(
            "Film.2024.2160p.UHD.BluRay.REMUX.DV.HDR.TrueHD",
            int(68 * GIB),
            18,
            2,
            "magnet:?xt=remux",
            "",
        ),
        SearchResult(
            "Film.2024.1080p.WEB-DL.x265.EAC3",
            int(9 * GIB),
            900,
            40,
            "magnet:?xt=fast",
            "",
        ),
        SearchResult(
            "Film.2024.1080p.BluRay.10bit.x265.AAC",
            int(4.5 * GIB),
            60,
            4,
            "magnet:?xt=small",
            "",
        ),
    ]
    _, ordered = rank_recommendations(candidates, priority=priority)
    assert ordered[0].file_url == expected_url


@pytest.mark.parametrize("priority", ["quality", "remux", "fast", "small"])
def test_dts_only_penalized_in_all_profiles(priority: str) -> None:
    eac3 = SearchResult(
        "Film.2024.2160p.BluRay.HDR.10bit.x265.EAC3",
        int(20 * GIB),
        30,
        2,
        "magnet:?xt=1",
        "",
    )
    dts = SearchResult(
        "Film.2024.2160p.BluRay.HDR.10bit.x265.DTS",
        int(20 * GIB),
        30,
        2,
        "magnet:?xt=2",
        "",
    )
    assert score_search_result(eac3, priority=priority) > score_search_result(
        dts, priority=priority
    )


def test_remastered_acts_as_tie_breaker() -> None:
    plain = SearchResult(
        "Film.2005.2160p.BluRay.HDR.10bit.x265.EAC3",
        int(22 * GIB),
        40,
        2,
        "magnet:?xt=1",
        "",
    )
    remastered = SearchResult(
        "Film.2005.REMASTERED.2160p.BluRay.HDR.10bit.x265.EAC3",
        int(22 * GIB),
        40,
        2,
        "magnet:?xt=2",
        "",
    )
    assert score_search_result(remastered) > score_search_result(plain)
    assert score_search_result(remastered) - score_search_result(
        plain
    ) == pytest.approx(6.0)


@pytest.mark.parametrize(
    ("title", "expected_dual", "expected_dub", "expected_tag_part"),
    [
        (
            "[Judas] Frieren - 05 [1080p][HEVC x265 10bit][Dual-Audio][Multi-Subs].mkv",
            True,
            False,
            "DUAL",
        ),
        (
            "[Ember] Frieren - 05 [1080p][Multi Audio][EAC3].mkv",
            True,
            False,
            "DUAL",
        ),
        (
            "[Group] Frieren - 05 [1080p][ENG DUB][AAC].mkv",
            False,
            True,
            "DUB",
        ),
        (
            "[SubsPlease] Frieren - 05 (1080p) [ABCDEF12].mkv",
            False,
            False,
            "",
        ),
    ],
)
def test_parse_release_traits_anime_audio_flags(
    title: str, expected_dual: bool, expected_dub: bool, expected_tag_part: str
) -> None:
    traits = parse_release_traits(title)
    assert traits.is_dual_audio is expected_dual
    assert traits.is_english_dub is expected_dub
    tags = traits.format_tags()
    if expected_tag_part:
        assert expected_tag_part in tags
    else:
        assert "DUAL" not in tags
        assert "DUB" not in tags


def test_score_search_result_anime_size_and_audio_preference() -> None:
    dual = SearchResult(
        "[Judas] Frieren - 05 [1080p][x265][10bit][Dual-Audio][AAC].mkv",
        int(1.1 * GIB),
        30,
        2,
        "magnet:?xt=urn:btih:1",
        "",
    )
    dub = SearchResult(
        "[Group] Frieren - 05 [1080p][x265][10bit][ENG DUB][AAC].mkv",
        int(1.1 * GIB),
        30,
        2,
        "magnet:?xt=urn:btih:2",
        "",
    )
    sub = SearchResult(
        "[SubsPlease] Frieren - 05 (1080p) [x265][10bit][AAC].mkv",
        int(1.1 * GIB),
        30,
        2,
        "magnet:?xt=urn:btih:3",
        "",
    )
    s_dual = score_search_result(dual, query="Frieren", is_anime=True)
    s_dub = score_search_result(dub, query="Frieren", is_anime=True)
    s_sub = score_search_result(sub, query="Frieren", is_anime=True)
    assert s_dual > s_dub > s_sub
    assert s_sub > 60.0


@pytest.mark.parametrize(
    ("title", "size_gib", "seeds", "is_anime", "expected"),
    [
        ("Show.S02E01.2160p.WEB-DL.HDR.x265.EAC3", 3.5, 20, False, True),
        ("Show.S02E01.1080p.WEB-DL.x264.EAC3", 1.8, 20, False, True),
        ("Show.S02E01.720p.WEB-DL.x264.AAC", 0.9, 50, False, False),
        ("Show.S02E01.480p.WEB-DL.x264.AAC", 0.4, 50, False, False),
        ("Show.S02E01.1080p.CAM.x264.AAC", 1.5, 50, False, False),
        ("Show.S02E01.1080p.WEB-DL.DTS", 2.0, 20, False, False),
        ("Show.S02E01.1080p.WEB-DL.x265.EAC3", 0.25, 20, False, False),
        ("Show.S02E01.2160p.WEB-DL.HDR.x265.EAC3", 0.7, 20, False, False),
        ("Show.S02E01.1080p.WEB-DL.x265.EAC3", 2.0, 0, False, False),
        ("[SubsPlease] Frieren - 05 (1080p).mkv", 1.2, 50, True, True),
        ("[SubsPlease] Frieren - 05 (720p).mkv", 0.6, 50, True, False),
        ("[SubsPlease] Frieren - 05 (1080p).mkv", 0.1, 50, True, False),
    ],
)
def test_is_acceptable_episode_candidate(
    title: str, size_gib: float, seeds: int, is_anime: bool, expected: bool
) -> None:
    item = SearchResult(
        title,
        int(size_gib * GIB),
        seeds,
        1,
        "magnet:?xt=urn:btih:abc",
        "",
    )
    assert is_acceptable_episode_candidate(item, is_anime=is_anime) is expected
