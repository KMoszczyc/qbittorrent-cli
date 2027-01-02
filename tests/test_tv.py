"""Unit tests for TV series parsing, scope filtering, episode assembly, and plans."""

from __future__ import annotations

import pytest

from qbit_cli.models import SearchResult, TvInfo, TvScope
from qbit_cli.tv import (
    assemble_season_episodes,
    build_episode_search_queries,
    build_search_queries,
    build_tv_catalog,
    extract_query_tv_scope,
    filter_results_by_scope,
    is_pack_healthy_for_profile,
    match_episode_release,
    parse_range_spec,
    parse_season_arg,
    parse_selection_input,
    parse_tv_info,
    select_auto_tv_plan,
    should_use_tv_mode,
)

GIB = 1024**3


def _res(
    name: str,
    size_gib: float = 1.2,
    seeds: int = 20,
    url: str = "",
) -> SearchResult:
    return SearchResult(
        file_name=name,
        file_size=int(size_gib * GIB),
        seeders=seeds,
        leechers=2,
        file_url=url or f"magnet:?xt=urn:btih:{abs(hash(name)):040x}"[:60],
        descr_link="",
    )


def _wsrod_nocnej_ciszy_fixture() -> list[SearchResult]:
    """Realistic sample based on the user's `qbit wśród nocnej ciszy` search."""
    return [
        _res(
            "Wsrod nocnej ciszy S01 PL 2160p WEB-DL H265 DDP5.1",
            size_gib=41.6,
            seeds=80,
        ),
        _res("Wsrod Nocnej Ciszy S01 1080p", size_gib=24.4, seeds=57),
        _res(
            "Wsrod nocnej ciszy S01E01 PL 1080p HMAX WEB-DL H265 AC3",
            size_gib=1.2,
            seeds=64,
        ),
        _res(
            "Wsrod nocnej ciszy S01E01 PL 2160p HMAX WEB-DL H265 AC3",
            size_gib=6.6,
            seeds=21,
        ),
        _res(
            "Wsrod nocnej ciszy S01E01-E02 PL m1080p 10bit H265 AC3",
            size_gib=2.6,
            seeds=30,
        ),
        _res(
            "[BEST-TORRENTS COM] Wsrod nocnej ciszy S01E03 PL 1080p H264 AC3",
            size_gib=1.2,
            seeds=12,
        ),
        _res(
            "Wsrod nocnej ciszy S01E03 PL 2160p HMAX WEB-DL H265 AC3",
            size_gib=7.3,
            seeds=21,
        ),
        _res(
            "Wsrod nocnej ciszy S01E04 PL 1080p HMAX WEB-DL H265 AC3",
            size_gib=1.2,
            seeds=78,
        ),
        _res(
            "Wsrod nocnej ciszy S01E04 PL 2160p WEB-DL H265 AC3",
            size_gib=7.7,
            seeds=16,
        ),
        _res(
            "Wsrod nocnej ciszy S01E05 PL 1080p HMAX WEB-DL H265 AC3",
            size_gib=1.2,
            seeds=54,
        ),
        _res(
            "Wsrod nocnej ciszy S01E05 PL 1080p HMAX WEB-DL H265 AC3 alt",
            size_gib=1.2,
            seeds=21,
        ),
        _res(
            "[BEST-TORRENTS COM] Wsrod nocnej ciszy S01E06 PL 1080p H265 AC3",
            size_gib=1.2,
            seeds=29,
        ),
        _res("Wśród nocnej ciszy (1978).avi", size_gib=0.68, seeds=13),
        _res("Wsrod nocnej ciszy S01 400p Ultradox", size_gib=2.2, seeds=1),
        _res("Wsrod Nocnej Ciszy S01 1080p low", size_gib=16.5, seeds=1),
    ]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Wsrod nocnej ciszy S01E04 PL 1080p", TvInfo("episode", (1,), (4,))),
        ("Wsrod nocnej ciszy S01E01-E02 PL 1080p", TvInfo("episode", (1,), (1, 2))),
        ("Show S02E03-05 1080p", TvInfo("episode", (2,), (3, 4, 5))),
        ("Show S01E01E02 1080p", TvInfo("episode", (1,), (1, 2))),
        ("Show 1x04 720p", TvInfo("episode", (1,), (4,))),
        ("Show 2x01-03 1080p", TvInfo("episode", (2,), (1, 2, 3))),
        ("Show Season 2 Episode 7", TvInfo("episode", (2,), (7,))),
        ("Show Sezon 1 Odcinek 3", TvInfo("episode", (1,), (3,))),
        ("Wsrod Nocnej Ciszy S01 1080p", TvInfo("season", (1,))),
        ("Show Season 3 Complete 1080p", TvInfo("season", (3,))),
        ("Show Sezon 2 PL 1080p", TvInfo("season", (2,))),
        ("Show S01-S05 Complete 1080p", TvInfo("complete", (1, 2, 3, 4, 5), (), True)),
        ("Show Seasons 1-3 2160p", TvInfo("complete", (1, 2, 3), (), True)),
        ("Show S01+S02 1080p", TvInfo("complete", (1, 2), (), True)),
        ("Show S01E01-S03E10 1080p", TvInfo("complete", (1, 2, 3), (), True)),
        ("Breaking Bad Complete Series 1080p", TvInfo("complete", (), (), True)),
        ("Wśród nocnej ciszy (1978).avi", TvInfo("other")),
        ("Dune Part Two 2024 2160p x265", TvInfo("other")),
        ("Movie 1080p BluRay x264", TvInfo("other")),
    ],
)
def test_parse_tv_info(title: str, expected: TvInfo) -> None:
    assert parse_tv_info(title) == expected


@pytest.mark.parametrize(
    ("info", "expected_label"),
    [
        (TvInfo("complete", (1, 2, 3), (), True), "S01-S03"),
        (TvInfo("complete", (1, 3), (), True), "S01,S03"),
        (TvInfo("complete", (), (), True), "Complete"),
        (TvInfo("season", (2,)), "S02"),
        (TvInfo("episode", (1,), (4,)), "E04"),
        (TvInfo("episode", (1,), (1, 2, 3)), "E01-E03"),
        (TvInfo("episode", (1,), (1, 3)), "E01,E03"),
        (TvInfo("other"), ""),
    ],
)
def test_tv_info_label(info: TvInfo, expected_label: str) -> None:
    assert info.label() == expected_label
    assert info.is_tv is (info.kind != "other")


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("1", (1,)),
        ("1-3", (1, 2, 3)),
        ("1,3,5", (1, 3, 5)),
        ("2, 4-5, 2", (2, 4, 5)),
    ],
)
def test_parse_range_spec_valid(spec: str, expected: tuple[int, ...]) -> None:
    assert parse_range_spec(spec) == expected


@pytest.mark.parametrize("spec", ["", "0", "3-1", "abc", "1,,2", "1-"])
def test_parse_range_spec_invalid(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_range_spec(spec)


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (None, (None, False)),
        ("all", (None, True)),
        ("COMPLETE", (None, True)),
        ("2", ((2,), False)),
        ("1-3", ((1, 2, 3), False)),
    ],
)
def test_parse_season_arg(
    spec: str | None, expected: tuple[tuple[int, ...] | None, bool]
) -> None:
    assert parse_season_arg(spec) == expected


@pytest.mark.parametrize(
    ("query", "s_arg", "e_arg", "prefer_eps", "expected_scope"),
    [
        ("dune 2024", None, None, False, TvScope()),
        ("show s01", None, None, False, TvScope(seasons=(1,), explicit=True)),
        (
            "show s01e04",
            None,
            None,
            False,
            TvScope(seasons=(1,), episodes=(4,), explicit=True),
        ),
        (
            "show s01",
            "2",
            "3-4",
            True,
            TvScope(seasons=(2,), episodes=(3, 4), prefer_episodes=True, explicit=True),
        ),
        (
            "show",
            "all",
            None,
            False,
            TvScope(all_seasons=True, explicit=True),
        ),
    ],
)
def test_extract_query_tv_scope(
    query: str,
    s_arg: str | None,
    e_arg: str | None,
    prefer_eps: bool,
    expected_scope: TvScope,
) -> None:
    assert extract_query_tv_scope(query, s_arg, e_arg, prefer_eps) == expected_scope


@pytest.mark.parametrize(
    ("query", "scope", "expected"),
    [
        ("show", TvScope(seasons=(1,), explicit=True), ["show S01", "show"]),
        (
            "show",
            TvScope(seasons=(1,), episodes=(4,), explicit=True),
            ["show S01E04", "show"],
        ),
        ("show s01", TvScope(seasons=(1,), explicit=True), ["show s01"]),
        (
            "show",
            TvScope(seasons=(1, 2), explicit=True),
            ["show"],
        ),
        ("show", TvScope(all_seasons=True, explicit=True), ["show"]),
        ("dune 2024", TvScope(), ["dune 2024"]),
    ],
)
def test_build_search_queries(query: str, scope: TvScope, expected: list[str]) -> None:
    assert build_search_queries(query, scope) == expected


def test_should_use_tv_mode() -> None:
    tv_results = _wsrod_nocnej_ciszy_fixture()
    assert should_use_tv_mode(tv_results, TvScope()) is True
    assert should_use_tv_mode(tv_results, TvScope(), flat=True) is False

    movie_results = [
        _res("Dune 2024 2160p WEB-DL"),
        _res("Dune 2024 1080p BluRay"),
        _res("Dune Part Two 2024 1080p"),
    ]
    assert should_use_tv_mode(movie_results, TvScope()) is False
    assert should_use_tv_mode(movie_results, TvScope(explicit=True)) is True


def test_filter_results_by_scope() -> None:
    items = [
        _res("Show S01-S02 Complete 1080p"),
        _res("Show S01 1080p"),
        _res("Show S02 1080p"),
        _res("Show S01E01-E02 1080p"),
        _res("Show S01E03 1080p"),
        _res("Show S02E01 1080p"),
        _res("Show Movie (1999)"),
    ]
    s1 = filter_results_by_scope(items, TvScope(seasons=(1,), explicit=True))
    s1_names = [r.file_name for r in s1]
    assert "Show S01-S02 Complete 1080p" in s1_names
    assert "Show S01 1080p" in s1_names
    assert "Show S01E01-E02 1080p" in s1_names
    assert "Show S02 1080p" not in s1_names
    assert "Show Movie (1999)" not in s1_names

    s1e2 = filter_results_by_scope(
        items, TvScope(seasons=(1,), episodes=(2,), explicit=True)
    )
    assert [r.file_name for r in s1e2] == ["Show S01E01-E02 1080p"]


def test_assemble_season_episodes_handles_multi_ep_without_duplicating_e01() -> None:
    fixture = _wsrod_nocnej_ciszy_fixture()
    plan = assemble_season_episodes(
        fixture, season=1, query="wsrod nocnej ciszy", priority="quality"
    )
    assert plan is not None
    assert plan.plan_id == "S1E"
    assert len(plan.slots) == 5
    labels = [s.label for s in plan.slots]
    assert labels == ["E01-E02", "E03", "E04", "E05", "E06"]
    assert plan.missing_episodes == ()
    assert plan.warning == ""
    # E05 slot should have its alternate candidate attached as fallback
    e05_slot = next(s for s in plan.slots if s.label == "E05")
    assert len(e05_slot.candidates) >= 2


def test_assemble_season_episodes_detects_missing_gaps() -> None:
    eps = [
        _res("Show S01E01 1080p WEB-DL H265 AC3", 1.2, 40),
        _res("Show S01E03 1080p WEB-DL H265 AC3", 1.2, 35),
        _res("Show S01E04 1080p WEB-DL H265 AC3", 1.2, 30),
    ]
    plan = assemble_season_episodes(eps, season=1, query="show", priority="quality")
    assert plan is not None
    assert plan.missing_episodes == (2,)
    assert "E02" in plan.warning


def test_is_pack_healthy_for_profile_respects_small_priority() -> None:
    fixture = _wsrod_nocnej_ciszy_fixture()
    ep_plan = assemble_season_episodes(
        fixture, season=1, query="wsrod nocnej ciszy", priority="small"
    )
    big_4k_pack = _res(
        "Wsrod nocnej ciszy S01 PL 2160p WEB-DL H265 DDP5.1", size_gib=41.6, seeds=80
    )
    dead_pack = _res("Wsrod nocnej ciszy S01 1080p", size_gib=16.5, seeds=1)
    assert is_pack_healthy_for_profile(
        big_4k_pack, ep_plan, "wsrod nocnej ciszy", "quality"
    )
    assert not is_pack_healthy_for_profile(
        big_4k_pack, ep_plan, "wsrod nocnej ciszy", "small"
    )
    assert not is_pack_healthy_for_profile(
        dead_pack, ep_plan, "wsrod nocnej ciszy", "quality"
    )


def test_build_tv_catalog_and_auto_plan_single_season() -> None:
    fixture = _wsrod_nocnej_ciszy_fixture()
    catalog = build_tv_catalog(
        fixture, query="wsrod nocnej ciszy", priority="quality", scope=TvScope()
    )
    assert catalog.is_tv is True
    assert catalog.detected_seasons == (1,)
    assert [p.plan_id for p in catalog.plans] == ["S1", "S1E"]
    assert len(catalog.other_results) == 1
    assert "1978" in catalog.other_results[0].file_name

    auto_quality = select_auto_tv_plan(
        catalog, TvScope(), "wsrod nocnej ciszy", "quality"
    )
    assert auto_quality is not None
    assert auto_quality.plan_id == "S1"

    auto_ep = select_auto_tv_plan(
        catalog, TvScope(prefer_episodes=True), "wsrod nocnej ciszy", "quality"
    )
    assert auto_ep is not None
    assert auto_ep.plan_id == "S1E"

    small_catalog = build_tv_catalog(
        fixture, query="wsrod nocnej ciszy", priority="small", scope=TvScope()
    )
    auto_small = select_auto_tv_plan(
        small_catalog, TvScope(), "wsrod nocnej ciszy", "small"
    )
    assert auto_small is not None
    assert auto_small.plan_id == "S1E"


def test_build_tv_catalog_multi_season_mix_and_single_ep_omits_plans() -> None:
    items = [
        _res("Show S01 1080p WEB-DL H265 AC3", size_gib=15.0, seeds=40),
        _res("Show S02E01 1080p WEB-DL H265 AC3", size_gib=1.5, seeds=25),
        _res("Show S02E02 1080p WEB-DL H265 AC3", size_gib=1.5, seeds=22),
    ]
    catalog = build_tv_catalog(items, query="show", priority="quality", scope=TvScope())
    assert [p.plan_id for p in catalog.plans] == ["A", "S1", "S2E"]
    assert catalog.single_episode is False
    assert catalog.plans[0].title == "All seasons (best mix)"
    assert len(catalog.plans[0].slots) == 3

    single_ep_scope = TvScope(seasons=(2,), episodes=(1,), explicit=True)
    single_ep_catalog = build_tv_catalog(
        items, query="show", priority="quality", scope=single_ep_scope
    )
    assert single_ep_catalog.plans == ()
    assert single_ep_catalog.single_episode is True
    auto_single = select_auto_tv_plan(
        single_ep_catalog, single_ep_scope, "show", "quality"
    )
    assert auto_single is not None
    assert auto_single.plan_id == "E"


@pytest.mark.parametrize(
    ("raw", "max_id", "plan_ids", "expected_kind", "expected_plan", "expected_idx"),
    [
        ("", 10, {"S1", "S1E"}, "quit", "", ()),
        ("q", 10, {"S1", "S1E"}, "quit", "", ()),
        ("r", 10, {"S1", "S1E"}, "raw", "", ()),
        ("s1e", 10, {"S1", "S1E"}, "plan", "S1E", ()),
        ("a", 10, {"A", "S1"}, "plan", "A", ()),
        ("5", 10, {"S1"}, "indices", "", (5,)),
        ("1,3,5", 10, {"S1"}, "indices", "", (1, 3, 5)),
        ("2-4", 10, {"S1"}, "indices", "", (2, 3, 4)),
        ("1,3-5,3", 10, {"S1"}, "indices", "", (1, 3, 4, 5)),
        ("11", 10, {"S1"}, "invalid", "", ()),
        ("xyz", 10, {"S1"}, "invalid", "", ()),
        ("4-2", 10, {"S1"}, "invalid", "", ()),
    ],
)
def test_parse_selection_input(
    raw: str,
    max_id: int,
    plan_ids: set[str],
    expected_kind: str,
    expected_plan: str,
    expected_idx: tuple[int, ...],
) -> None:
    action = parse_selection_input(raw, max_id, plan_ids)
    assert action.kind == expected_kind
    assert action.plan_id == expected_plan
    assert action.indices == expected_idx


@pytest.mark.parametrize(
    ("title", "season", "episode", "is_anime", "abs_ep", "expected"),
    [
        ("Severance.S02E05.2160p.WEB-DL.HDR.x265", 2, 5, False, None, True),
        ("Severance.S02E06.2160p.WEB-DL.HDR.x265", 2, 5, False, None, False),
        ("Severance.S02.COMPLETE.2160p.WEB-DL", 2, 5, False, None, False),
        ("[SubsPlease] Frieren - 05 (1080p) [12345678].mkv", 1, 5, False, None, False),
        ("[SubsPlease] Frieren - 05 (1080p) [12345678].mkv", 1, 5, True, None, True),
        ("[SubsPlease] Frieren - 05v2 (1080p) [12345678].mkv", 1, 5, True, None, True),
        ("[SubsPlease] Frieren - 05.5 (1080p) [12345678].mkv", 1, 5, True, None, False),
        ("[Group] Show S2 - 05 (1080p).mkv", 2, 5, True, None, True),
        ("[Group] Show S3 - 05 (1080p).mkv", 2, 5, True, None, False),
        ("[SubsPlease] Show - 29 (1080p).mkv", 2, 5, True, 29, True),
        ("[Group] Show - 05 Batch (1080p)", 1, 5, True, None, False),
        ("[Group] Show - 05 NCOP (1080p).mkv", 1, 5, True, None, False),
        ("[Group] Show - 05 OVA (1080p).mkv", 1, 5, True, None, False),
    ],
)
def test_match_episode_release(
    title: str,
    season: int,
    episode: int,
    is_anime: bool,
    abs_ep: int | None,
    expected: bool,
) -> None:
    assert (
        match_episode_release(
            title, season, episode, is_anime=is_anime, absolute_episode=abs_ep
        )
        is expected
    )


@pytest.mark.parametrize(
    ("titles", "season", "episode", "is_anime", "abs_ep", "expected"),
    [
        (["Severance"], 2, 5, False, None, ["Severance S02E05"]),
        (
            ["Frieren", "Sousou no Frieren"],
            1,
            5,
            True,
            None,
            [
                "Frieren S01E05",
                "Frieren 05",
                "Sousou no Frieren S01E05",
                "Sousou no Frieren 05",
            ],
        ),
        (
            ["Show"],
            2,
            5,
            True,
            29,
            ["Show S02E05", "Show 05", "Show 29"],
        ),
    ],
)
def test_build_episode_search_queries(
    titles: list[str],
    season: int,
    episode: int,
    is_anime: bool,
    abs_ep: int | None,
    expected: list[str],
) -> None:
    assert (
        build_episode_search_queries(
            titles, season, episode, is_anime=is_anime, absolute_episode=abs_ep
        )
        == expected
    )
