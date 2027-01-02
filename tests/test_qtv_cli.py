"""Parameterized tests for the qtv CLI interface."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from qbit_cli import qtv_cli
from qbit_cli.models import (
    DONE_ARCHIVE_SECONDS,
    EpisodeSchedule,
    ShowCandidate,
    TrackedEpisode,
    TrackedSeason,
)
from qbit_cli.qtv_service import SyncReport
from qbit_cli.qtv_state import load_tracked_seasons, save_tracked_seasons


def test_format_tracked_status_wide_and_narrow() -> None:
    now = 100_000.0
    seasons = [
        TrackedSeason(
            track_id=1,
            title="Severance",
            season=2,
            provider="tvmaze",
            provider_id="1",
            save_path="/media/plex/Series/Severance/Season 02",
            expects_4k=True,
            episodes={
                1: TrackedEpisode(episode=1, state="downloaded"),
                2: TrackedEpisode(
                    episode=2,
                    state="waiting_quality",
                    airstamp=now - 3600,
                    first_fallback_seen_at=now - 7200,
                ),
            },
        ),
        TrackedSeason(
            track_id=2,
            title="Old Show",
            season=1,
            provider="tvmaze",
            provider_id="2",
            save_path="/media/plex/Series/Old Show/Season 01",
            status="completed",
            completed_at=now - DONE_ARCHIVE_SECONDS - 100,
        ),
    ]
    wide = qtv_cli.format_tracked_status(seasons, now, show_all=False, term_cols=120)
    assert "Severance S02" in wide
    assert "Old Show" not in wide
    assert "waiting 4K" in wide

    narrow = qtv_cli.format_tracked_status(seasons, now, show_all=True, term_cols=70)
    assert "[#1] Severance S02" in narrow
    assert "Old Show" in narrow


def test_run_remove_by_id_and_name(tmp_path: Path) -> None:
    tracked_path = str(tmp_path / "tracked.json")
    save_tracked_seasons(
        tracked_path,
        [
            TrackedSeason(
                track_id=1,
                title="Severance",
                season=2,
                provider="tvmaze",
                provider_id="1",
                save_path="/x",
            ),
            TrackedSeason(
                track_id=2,
                title="Frieren",
                season=1,
                provider="anilist",
                provider_id="2",
                save_path="/y",
            ),
        ],
    )
    assert qtv_cli.run_remove(tracked_path, "1") == 0
    assert [s.track_id for s in load_tracked_seasons(tracked_path)] == [2]

    assert qtv_cli.run_remove(tracked_path, "frier") == 0
    assert load_tracked_seasons(tracked_path) == []


def test_main_rejects_multi_season_range(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tracked_path = str(tmp_path / "tracked.json")
    rc = qtv_cli.main(
        "http://127.0.0.1:8085",
        {"1": ("Series", str(tmp_path))},
        ["severance", "-S", "1-3", "--tracked-file", tracked_path],
    )
    assert rc == 2
    assert "one season per entry" in capsys.readouterr().err


def test_main_add_and_duplicate_idempotency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracked_path = str(tmp_path / "tracked.json")
    fake_cand = ShowCandidate(
        provider="tvmaze",
        provider_id="44933",
        title="Severance",
        default_season=2,
        match_score=1.0,
    )
    monkeypatch.setattr(qtv_cli, "search_all_providers", lambda *a, **k: [fake_cand])
    monkeypatch.setattr(
        qtv_cli.TvMazeProvider,
        "fetch_all_episodes",
        lambda self, show_id: (
            [EpisodeSchedule(season=2, episode=1, airstamp=100.0)],
            False,
            (2,),
        ),
    )
    monkeypatch.setattr(qtv_cli, "calibrate_show_4k", lambda *a, **k: True)
    monkeypatch.setattr(
        qtv_cli, "sync_tracked_seasons", lambda *a, **k: SyncReport(idle=False)
    )
    dests = {"1": ("Series", str(tmp_path))}

    assert (
        qtv_cli.main(
            "http://127.0.0.1:8085",
            dests,
            ["severance", "s2", "--tracked-file", tracked_path],
        )
        == 0
    )
    assert (
        qtv_cli.main(
            "http://127.0.0.1:8085",
            dests,
            ["severance", "s2", "--res", "1080p", "--tracked-file", tracked_path],
        )
        == 0
    )
    seasons = load_tracked_seasons(tracked_path)
    assert len(seasons) == 1
    assert seasons[0].res_override == "1080p"


def test_main_cron_and_install_uninstall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracked_path = str(tmp_path / "tracked.json")
    sync_mock = MagicMock(return_value=SyncReport(idle=True))
    monkeypatch.setattr(qtv_cli, "sync_tracked_seasons", sync_mock)
    monkeypatch.setattr(qtv_cli, "install_user_cron", lambda p: (True, "ok"))
    monkeypatch.setattr(qtv_cli, "uninstall_user_cron", lambda: (True, "removed"))

    dests = {"1": ("Series", str(tmp_path))}
    assert (
        qtv_cli.main(
            "http://127.0.0.1:8085",
            dests,
            ["--cron", "--tracked-file", tracked_path],
        )
        == 0
    )
    sync_mock.assert_called_once()
    assert qtv_cli.main("http://127.0.0.1:8085", dests, ["--install-cron"]) == 0
    assert qtv_cli.main("http://127.0.0.1:8085", dests, ["--uninstall-cron"]) == 0
