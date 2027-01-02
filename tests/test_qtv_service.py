"""Parameterized tests for qtv sync engine and quality patience gates."""

from __future__ import annotations

import urllib.error
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from qbit_cli import qtv_service
from qbit_cli.models import (
    ANIME_DUB_PATIENCE_SECONDS,
    LIVE_4K_PATIENCE_SECONDS,
    Destination,
    ProbeResult,
    SearchResult,
    TrackedEpisode,
    TrackedSeason,
)
from qbit_cli.qtv_state import load_tracked_seasons, save_tracked_seasons

GIB = 1024**3


def _sr(title: str, size_gib: float = 2.5, seeds: int = 30) -> SearchResult:
    return SearchResult(
        title,
        int(size_gib * GIB),
        seeds,
        2,
        f"magnet:?xt=urn:btih:{abs(hash(title)):040x}",
        "",
    )


def test_evaluate_episode_candidates_live_4k_patience() -> None:
    now = 100_000.0
    season = TrackedSeason(
        track_id=1,
        title="Severance",
        season=2,
        provider="tvmaze",
        provider_id="1",
        save_path="/media/plex/Series/Severance/Season 02",
        expects_4k=True,
    )
    ep = TrackedEpisode(episode=1, airstamp=now - 3600)
    fhd = [_sr("Severance.S02E01.1080p.WEB-DL.x264.EAC3", 2.0)]

    d_wait = qtv_service.evaluate_episode_candidates(fhd, season, ep, now)
    assert d_wait.action == "wait_quality"
    assert d_wait.start_fallback_timer is True

    ep.first_fallback_seen_at = now - LIVE_4K_PATIENCE_SECONDS - 1
    d_fallback = qtv_service.evaluate_episode_candidates(fhd, season, ep, now)
    assert d_fallback.action == "download"
    assert d_fallback.candidates[0].file_name == fhd[0].file_name

    uhd = fhd + [_sr("Severance.S02E01.2160p.WEB-DL.HDR.x265.EAC3", 4.0)]
    ep.first_fallback_seen_at = now
    d_uhd = qtv_service.evaluate_episode_candidates(uhd, season, ep, now)
    assert d_uhd.action == "download"
    assert "2160p" in d_uhd.candidates[0].file_name


def test_evaluate_episode_candidates_anime_dub_patience_and_strict_mode() -> None:
    now = 100_000.0
    season = TrackedSeason(
        track_id=1,
        title="Frieren",
        season=1,
        provider="anilist",
        provider_id="1",
        save_path="/media/plex/Series/Frieren/Season 01",
        is_anime=True,
    )
    ep = TrackedEpisode(episode=5, airstamp=now - 3600)
    sub_only = [_sr("[SubsPlease] Frieren - 05 (1080p).mkv", 1.2)]

    d_wait = qtv_service.evaluate_episode_candidates(sub_only, season, ep, now)
    assert d_wait.action == "wait_quality"
    assert d_wait.start_fallback_timer is True

    season.dub_only = True
    ep.first_fallback_seen_at = now - ANIME_DUB_PATIENCE_SECONDS - 10
    d_strict = qtv_service.evaluate_episode_candidates(sub_only, season, ep, now)
    assert d_strict.action == "wait_quality"

    season.dub_only = False
    d_fallback = qtv_service.evaluate_episode_candidates(sub_only, season, ep, now)
    assert d_fallback.action == "download"


def test_sync_tracked_seasons_idle_makes_zero_network_calls(tmp_path: Path) -> None:
    now = 100_000.0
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
                save_path=str(tmp_path / "Severance" / "Season 02"),
                last_schedule_sync_at=now,
                episodes={1: TrackedEpisode(episode=1, airstamp=now + 86_400)},
            )
        ],
    )
    client = MagicMock()
    dest = Destination("2", "Series", str(tmp_path))
    report = qtv_service.sync_tracked_seasons(
        client, tracked_path, dest, now=now, lock_path=str(tmp_path / "qtv.lock")
    )
    assert report.idle is True
    client.get_torrents.assert_not_called()
    client.search_torrents.assert_not_called()


def test_sync_tracked_seasons_offline_qbit_preserves_timers(tmp_path: Path) -> None:
    now = 100_000.0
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
                save_path=str(tmp_path / "Severance" / "Season 02"),
                last_schedule_sync_at=now,
                episodes={
                    1: TrackedEpisode(
                        episode=1,
                        airstamp=now - 3600,
                        attempts=1,
                        first_fallback_seen_at=now - 1000,
                    )
                },
            )
        ],
    )
    client = MagicMock()
    client.get_torrents.side_effect = urllib.error.URLError("offline")
    dest = Destination("2", "Series", str(tmp_path))

    report = qtv_service.sync_tracked_seasons(
        client, tracked_path, dest, now=now, lock_path=str(tmp_path / "qtv.lock")
    )
    assert len(report.errors) == 1
    reloaded = load_tracked_seasons(tracked_path)
    assert reloaded[0].episodes[1].attempts == 1
    assert reloaded[0].episodes[1].first_fallback_seen_at == now - 1000


def test_calibrate_show_4k() -> None:
    now = 100_000.0
    client = MagicMock()
    client.search_torrents.return_value = [
        _sr("Show.S01E01.2160p.WEB-DL.HDR.x265.EAC3", 3.5)
    ]
    assert (
        qtv_service.calibrate_show_4k(
            client,
            "Show",
            (),
            2,
            {1: TrackedEpisode(episode=1, airstamp=now + 86_400)},
            now,
        )
        is True
    )
    client.search_torrents.return_value = [
        _sr("Show.S01E01.1080p.WEB-DL.x264.EAC3", 1.8)
    ]
    assert (
        qtv_service.calibrate_show_4k(
            client,
            "Show",
            (),
            2,
            {1: TrackedEpisode(episode=1, airstamp=now + 86_400)},
            now,
        )
        is False
    )


def test_sync_queues_and_falls_back_from_dead_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 100_000.0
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
                save_path=str(tmp_path / "Severance" / "Season 02"),
                expects_4k=True,
                last_schedule_sync_at=now,
                episodes={1: TrackedEpisode(episode=1, airstamp=now - 3600)},
            )
        ],
    )
    dead = _sr("Severance.S02E01.2160p.DV.HDR.x265.EAC3", 4.5, seeds=50)
    alive = _sr("Severance.S02E01.2160p.HDR.x265.EAC3", 4.0, seeds=25)
    client = MagicMock()
    client.get_torrents.return_value = []
    client.search_torrents.return_value = [dead, alive]

    calls = []

    def _fake_queue(_client, cand, _dest):
        calls.append(cand.file_name)
        if cand is dead:
            return ProbeResult(ok=False, hashes=set(), reason="Dead swarm")
        return ProbeResult(ok=True, hashes={"abc123"})

    monkeypatch.setattr(qtv_service, "queue_and_verify", _fake_queue)
    dest = Destination("2", "Series", str(tmp_path))
    report = qtv_service.sync_tracked_seasons(
        client, tracked_path, dest, now=now, lock_path=str(tmp_path / "qtv.lock")
    )
    assert calls == [dead.file_name, alive.file_name]
    assert report.queued_hashes == {"abc123"}
    reloaded = load_tracked_seasons(tracked_path)
    assert reloaded[0].episodes[1].state == "downloaded"
    assert reloaded[0].episodes[1].downloaded_res == "2160p"
