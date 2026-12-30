"""Tests for qbit_cli.display."""

from __future__ import annotations

from io import StringIO
from unittest.mock import MagicMock

import pytest

from qbit_cli.display import (
    format_live_frame,
    partition_search_results,
    print_search_table,
    print_torrents_table,
    select_shown_results,
    should_stop_watching,
    watch_torrents,
)
from qbit_cli.models import SearchResult, TorrentInfo

GIB = 1024**3


def _torrent(
    hash_: str,
    name: str = "Movie.mkv",
    progress: float = 0.5,
    state: str = "downloading",
    completion_on: int = 0,
) -> TorrentInfo:
    return TorrentInfo(
        hash=hash_,
        name=name,
        size=1024 * 1024 * 100,
        downloaded=int(1024 * 1024 * 100 * progress),
        progress=progress,
        dlspeed=1024 * 1024 * 5,
        eta=20,
        state=state,
        ratio=1.25,
        completion_on=completion_on,
        save_path="/media/plex/Movies",
    )


def test_print_search_table_wide(capsys: pytest.CaptureFixture[str]) -> None:
    results = [
        SearchResult(
            "Dune.2024.2160p.DV.HDR.x265.EAC3",
            int(15 * GIB),
            12,
            3,
            "magnet:?xt=1",
            "",
            pub_date=1735689600,
        ),
        SearchResult(
            "Second.mkv",
            2048,
            4,
            1,
            "magnet:?xt=2",
            "",
        ),
    ]
    shown = print_search_table(results, limit=1, term_width=130)
    assert [r.file_name for r in shown] == ["Dune.2024.2160p.DV.HDR.x265.EAC3"]
    out = capsys.readouterr().out
    assert "ID" in out
    assert "Rec" in out
    assert "Tags" in out
    assert "Uploaded" in out
    assert "★ 1" in out
    assert "2025-01-01" in out
    assert "4K DV+HDR 10b* x265 EAC3" in out
    assert "Second.mkv" not in out


def test_print_search_table_narrow_termux(capsys: pytest.CaptureFixture[str]) -> None:
    long_name = (
        "Very.Long.Release.Title.2024.2160p.UHD.BluRay.DV.HDR10.x265.DDP5.1-GROUP.mkv"
    )
    results = [
        SearchResult(long_name, int(14 * GIB), 42, 7, "magnet:?xt=1", "", pub_date=-1),
    ]
    shown = print_search_table(results, limit=5, term_width=70)
    assert len(shown) == 1
    out = capsys.readouterr().out
    assert "compact view" in out
    assert long_name in out
    assert "42▲ 7▼" in out
    assert "4K DV+HDR 10b* x265 EAC3" in out


@pytest.mark.parametrize(
    ("limit", "expected_len"),
    [
        (0, 0),
        (2, 2),
        (20, 20),
    ],
)
def test_select_shown_results_keeps_top_recs_visible(
    limit: int, expected_len: int
) -> None:
    high_seed_rips = [
        SearchResult(
            f"Movie.2001.1080p.Rip.{i}.mkv",
            int(5 * GIB),
            500 - i * 10,
            10,
            f"magnet:?xt=rip{i}",
            "",
        )
        for i in range(20)
    ]
    recs = [
        SearchResult(
            f"Movie.2001.2160p.DV.HDR.x265.EAC3.{i}.mkv",
            int(22 * GIB),
            60 - i * 10,
            5,
            f"magnet:?xt=rec{i}",
            "",
        )
        for i in range(5)
    ]
    extra = [
        SearchResult("Movie.2001.720p.mkv", int(2 * GIB), 10, 1, "magnet:?xt=e1", ""),
        SearchResult("Movie.2001.480p.mkv", int(1 * GIB), 5, 1, "magnet:?xt=e2", ""),
    ]
    all_results = high_seed_rips + recs + extra
    ranks = {rec: idx for idx, rec in enumerate(recs, 1)}

    shown = select_shown_results(all_results, limit, ranks)
    assert len(shown) == expected_len
    if limit == 20:
        assert shown[:5] == recs
        others = shown[5:]
        assert all(r not in recs for r in others)
        assert [r.seeders for r in others] == sorted(
            (r.seeders for r in others), reverse=True
        )


@pytest.mark.parametrize("term_width", [130, 70])
def test_print_search_table_shows_off_page_recommendations(
    capsys: pytest.CaptureFixture[str], term_width: int
) -> None:
    high_seed_rips = [
        SearchResult(
            f"LOTR.2001.1080p.Rip.{i}.mkv",
            int(5.4 * GIB),
            1000 - i * 20,
            10,
            f"magnet:?xt=rip{i}",
            "",
        )
        for i in range(20)
    ]
    recs = [
        SearchResult(
            f"LOTR.2001.2160p.DV.HDR.x265.EAC3.{i}.mkv",
            int(22.0 * GIB),
            60 - i * 5,
            5,
            f"magnet:?xt=rec{i}",
            "",
        )
        for i in range(5)
    ]
    all_results = high_seed_rips + recs
    shown = print_search_table(
        all_results, limit=20, query="lotr", term_width=term_width
    )
    assert len(shown) == 20
    assert shown[:5] == recs
    assert [r.seeders for r in shown[5:]] == sorted(
        (r.seeders for r in shown[5:]), reverse=True
    )
    out = capsys.readouterr().out
    for i in range(1, 6):
        assert f"★ {i}" in out
    assert out.count("-" * 40) >= 2


@pytest.mark.parametrize(
    ("include_seeded", "expected_total"),
    [
        (True, 2),
        (False, 2),
    ],
)
def test_partition_search_results_zero_seeder_handling(
    include_seeded: bool, expected_total: int
) -> None:
    dead = [
        SearchResult(f"Dead.{i}.mkv", int(5 * GIB), 0, 0, f"magnet:?xt=d{i}", "")
        for i in range(2)
    ]
    if include_seeded:
        seeded = [
            SearchResult(
                f"Live.{i}.mkv", int(10 * GIB), 10 - i, 1, f"magnet:?xt=l{i}", ""
            )
            for i in range(2)
        ]
        results = seeded + dead
        ranks = {seeded[1]: 1}
        pinned, others = partition_search_results(results, limit=10, ranks=ranks)
        assert pinned == [seeded[1]]
        assert others == [seeded[0]]
    else:
        pinned, others = partition_search_results(dead, limit=10, ranks={})
        assert pinned == []
        assert len(others) == expected_total


def test_print_torrents_table(capsys: pytest.CaptureFixture[str]) -> None:
    torrents = [
        _torrent(
            "h1", "Done.mkv", progress=1.0, state="uploading", completion_on=1700000000
        ),
        _torrent(
            "h2", "Active.mkv", progress=0.25, state="downloading", completion_on=0
        ),
    ]
    shown = print_torrents_table(torrents, limit=None)
    assert len(shown) == 2
    out = capsys.readouterr().out
    assert "ID" in out
    assert "Done.mkv" in out
    assert "Active.mkv" in out
    assert "25.0%" in out
    assert "Total: 2 torrent(s)" in out


@pytest.mark.parametrize(
    ("torrents", "targets", "expected_substrings"),
    [
        ([], set(), ["No active downloads."]),
        (
            [_torrent("t1", "Dune.mkv", progress=0.5, state="downloading")],
            {"t1"},
            ["* Dune.mkv", "50.0%", "5.0 MB/s", "ETA 20s", "downloading"],
        ),
    ],
)
def test_format_live_frame(
    torrents: list[TorrentInfo],
    targets: set[str],
    expected_substrings: list[str],
) -> None:
    frame = format_live_frame(torrents, targets, term_width=100)
    for substr in expected_substrings:
        assert substr in frame


@pytest.mark.parametrize(
    ("torrents", "targets", "expected"),
    [
        ([_torrent("t1", progress=0.5, state="downloading")], {"t1"}, False),
        ([_torrent("t1", progress=1.0, state="uploading")], {"t1"}, True),
        ([_torrent("other", progress=0.2, state="downloading")], {"t1"}, True),
        ([_torrent("t1", progress=0.5, state="downloading")], set(), False),
        ([_torrent("t1", progress=1.0, state="uploading")], set(), True),
    ],
)
def test_should_stop_watching(
    torrents: list[TorrentInfo], targets: set[str], expected: bool
) -> None:
    assert should_stop_watching(torrents, targets) is expected


def test_watch_torrents_runs_until_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("qbit_cli.display.time.sleep", lambda _: None)
    client = MagicMock()
    client.get_torrents.side_effect = [
        [_torrent("t1", "Dune.mkv", progress=0.5, state="downloading")],
        [_torrent("t1", "Dune.mkv", progress=1.0, state="uploading")],
    ]
    buf = StringIO()
    watch_torrents(client, {"t1"}, poll_interval=0.01, stream=buf, is_tty=False)
    output = buf.getvalue()
    assert "50.0%" in output
    assert "100.0%" in output
    assert "Download complete!" in output


def test_watch_torrents_handles_ctrl_c(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise_interrupt(_: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("qbit_cli.display.time.sleep", _raise_interrupt)
    client = MagicMock()
    client.get_torrents.return_value = [
        _torrent("t1", "Dune.mkv", progress=0.3, state="downloading")
    ]
    buf = StringIO()
    watch_torrents(client, {"t1"}, poll_interval=0.01, stream=buf, is_tty=True)
    output = buf.getvalue()
    assert "Detached. Downloads continue in qBittorrent." in output
    assert "\033[?25l" in output
    assert "\033[?25h" in output


@pytest.mark.parametrize("term_width", [120, 72])
def test_print_tv_search_view_wide_and_narrow(
    capsys: pytest.CaptureFixture[str], term_width: int
) -> None:
    from qbit_cli.display import print_tv_search_view
    from qbit_cli.models import TvScope
    from qbit_cli.tv import build_tv_catalog

    items = [
        SearchResult(
            "Show S01 2160p WEB-DL H265 AC3", 40 * GIB, 80, 5, "magnet:?1", ""
        ),
        SearchResult(
            "Show S01E01 1080p WEB-DL H265 AC3", int(1.2 * GIB), 60, 2, "magnet:?2", ""
        ),
        SearchResult(
            "Show S01E01 720p H264 AC3 v2", int(0.9 * GIB), 20, 1, "magnet:?3", ""
        ),
        SearchResult(
            "Show S01E01 720p H264 AC3 v3", int(0.9 * GIB), 10, 1, "magnet:?4", ""
        ),
        SearchResult(
            "Show S01E02 1080p WEB-DL H265 AC3", int(1.2 * GIB), 50, 2, "magnet:?5", ""
        ),
        SearchResult("Show (1978).avi", int(0.7 * GIB), 12, 1, "magnet:?6", ""),
    ]
    catalog = build_tv_catalog(items, query="show", priority="quality", scope=TvScope())
    shown, plans = print_tv_search_view(
        catalog,
        limit=20,
        query="show",
        priority="quality",
        per_episode_cap=2,
        term_width=term_width,
    )
    out = capsys.readouterr().out
    assert "Quick Plans" in out
    assert "S1" in plans and "S1E" in plans
    assert "Season Packs:" in out
    assert "Episodes — Season 1" in out
    assert "Other / Movies:" in out
    # per_episode_cap=2 hides the 3rd E01 duplicate
    assert len(shown) == 5
    assert "Show S01E01 720p H264 AC3 v3" not in [r.file_name for r in shown]


def test_print_plan_preview_shows_warning(capsys: pytest.CaptureFixture[str]) -> None:
    from qbit_cli.display import print_plan_preview
    from qbit_cli.tv import assemble_season_episodes

    items = [
        SearchResult(
            "Show S01E01 1080p WEB-DL H265 AC3", int(1.2 * GIB), 40, 2, "magnet:?1", ""
        ),
        SearchResult(
            "Show S01E03 1080p WEB-DL H265 AC3", int(1.2 * GIB), 35, 2, "magnet:?2", ""
        ),
    ]
    plan = assemble_season_episodes(items, season=1, query="show", priority="quality")
    assert plan is not None
    print_plan_preview(plan, query="show")
    out = capsys.readouterr().out
    assert "Plan S1E" in out
    assert "E01" in out and "E03" in out
    assert "missing E02" in out


@pytest.mark.parametrize(
    ("explicit_cap", "distinct_episodes", "remaining", "expected"),
    [
        (2, 1, 35, 2),
        (0, 5, 35, 0),
        (None, 1, 0, 0),
        (None, 1, 35, 35),
        (None, 2, 35, 5),
        (None, 3, 35, 5),
        (None, 8, 35, 4),
        (None, 10, 35, 3),
        (None, 20, 35, 2),
    ],
)
def test_resolve_episode_cap(
    explicit_cap: int | None,
    distinct_episodes: int,
    remaining: int,
    expected: int,
) -> None:
    from qbit_cli.display import _resolve_episode_cap

    assert _resolve_episode_cap(explicit_cap, distinct_episodes, remaining) == expected


def test_print_tv_search_view_single_episode_uses_ranked_table(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from qbit_cli.display import print_tv_search_view
    from qbit_cli.models import TvScope
    from qbit_cli.tv import build_tv_catalog

    items = [
        SearchResult(
            f"Harry Potter S01E02 2160p AMZN WEB-DL DDP5.1 H265 v{i}",
            int(6.5 * GIB),
            500 - i * 10,
            5,
            f"magnet:?4k{i}",
            "",
        )
        for i in range(4)
    ] + [
        SearchResult(
            f"Harry Potter S01E02 1080p WEB-DL H264 AAC v{i}",
            int(1.8 * GIB),
            200 - i * 10,
            3,
            f"magnet:?1080{i}",
            "",
        )
        for i in range(4)
    ]
    scope = TvScope(seasons=(1,), episodes=(2,), explicit=True)
    catalog = build_tv_catalog(
        items, query="harry potter s01e02", priority="quality", scope=scope
    )
    shown, plans = print_tv_search_view(
        catalog,
        limit=6,
        query="harry potter s01e02",
        priority="quality",
        term_width=120,
    )
    out = capsys.readouterr().out
    assert plans == {}
    assert "Episodes — Season 1 (E02):" in out
    assert "★ 1" in out
    assert len(shown) == 6
    assert "Showing 6 of 8 results" in out


def test_print_tv_search_view_multi_episode_adaptive_cap(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from qbit_cli.display import print_tv_search_view
    from qbit_cli.models import TvScope
    from qbit_cli.tv import build_tv_catalog

    items = [
        SearchResult(
            f"Show S01E0{ep} 1080p WEB-DL H265 v{v}",
            int(1.5 * GIB),
            100 - v,
            2,
            f"magnet:?{ep}_{v}",
            "",
        )
        for ep in (1, 2)
        for v in range(6)
    ]
    catalog = build_tv_catalog(items, query="show", priority="quality", scope=TvScope())
    shown, _plans = print_tv_search_view(
        catalog,
        limit=35,
        query="show",
        priority="quality",
        term_width=120,
    )
    out = capsys.readouterr().out
    assert "top 5 per episode" in out
    assert len(shown) == 10
