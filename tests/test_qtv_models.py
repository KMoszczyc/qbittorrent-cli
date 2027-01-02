"""Parameterized tests for qtv data models."""

from __future__ import annotations

import pytest

from qbit_cli.models import (
    DONE_ARCHIVE_SECONDS,
    FINALE_QUIET_SECONDS,
    SCHEDULE_REFRESH_SECONDS,
    EpisodeSchedule,
    TrackedEpisode,
    TrackedSeason,
)


def _season(**kwargs) -> TrackedSeason:
    defaults = {
        "track_id": 1,
        "title": "Severance",
        "season": 2,
        "provider": "tvmaze",
        "provider_id": "44933",
        "save_path": "/media/plex/Series/Severance/Season 02",
    }
    defaults.update(kwargs)
    return TrackedSeason(**defaults)


def test_tracked_season_roundtrip_serialization() -> None:
    season = _season(
        aliases=("Silo",),
        expects_4k=True,
        episodes={
            1: TrackedEpisode(
                episode=1,
                title="Hello, Ms. Cobel",
                airstamp=1000.0,
                airdate="2025-01-17",
                state="downloaded",
                downloaded_res="2160p",
            ),
            2: TrackedEpisode(
                episode=2,
                title="Goodbye, Mrs. Selvig",
                airstamp=2000.0,
                airdate="2025-01-24",
                state="waiting_quality",
                attempts=3,
                next_check_at=2900.0,
                first_fallback_seen_at=2100.0,
            ),
        },
    )
    restored = TrackedSeason.from_dict(season.to_dict())
    assert restored.track_id == 1
    assert restored.title == "Severance"
    assert restored.aliases == ("Silo",)
    assert restored.expects_4k is True
    assert restored.episodes[1].downloaded_res == "2160p"
    assert restored.episodes[2].first_fallback_seen_at == 2100.0


@pytest.mark.parametrize(
    ("is_anime", "expects_4k", "res_override", "expected"),
    [
        (False, None, None, True),
        (False, True, None, True),
        (False, False, None, False),
        (False, False, "2160p", True),
        (False, True, "1080p", False),
        (True, True, None, False),
        (True, None, "2160p", True),
    ],
)
def test_effective_expects_4k(
    is_anime: bool,
    expects_4k: bool | None,
    res_override: str | None,
    expected: bool,
) -> None:
    s = _season(is_anime=is_anime, expects_4k=expects_4k, res_override=res_override)
    assert s.effective_expects_4k() is expected


def test_update_adaptive_4k_switches_after_two_1080p_episodes() -> None:
    s = _season(
        season=1,
        expects_4k=None,
        episodes={
            1: TrackedEpisode(episode=1, state="downloaded", downloaded_res="1080p"),
            2: TrackedEpisode(episode=2, state="downloaded", downloaded_res="1080p"),
        },
    )
    s.update_adaptive_4k()
    assert s.expects_4k is False

    s.episodes[3] = TrackedEpisode(
        episode=3, state="downloaded", downloaded_res="2160p"
    )
    s.update_adaptive_4k()
    assert s.expects_4k is True


def test_merge_schedule_resets_delayed_episode_and_reopens_completed() -> None:
    now = 5000.0
    s = _season(
        status="completed",
        completed_at=4500.0,
        episodes={
            1: TrackedEpisode(episode=1, airstamp=1000.0, state="downloaded"),
            2: TrackedEpisode(
                episode=2,
                airstamp=2000.0,
                state="searching",
                attempts=5,
                next_check_at=4900.0,
                first_fallback_seen_at=2500.0,
            ),
        },
    )
    s.merge_schedule(
        [
            EpisodeSchedule(season=2, episode=1, title="Ep1", airstamp=1000.0),
            EpisodeSchedule(season=2, episode=2, title="Ep2", airstamp=9000.0),
            EpisodeSchedule(season=2, episode=3, title="Bonus", airstamp=12000.0),
        ],
        provider_ended=False,
        now=now,
    )
    assert s.status == "active"
    assert s.completed_at is None
    assert s.episodes[1].state == "downloaded"
    assert s.episodes[2].state == "upcoming"
    assert s.episodes[2].attempts == 0
    assert s.episodes[2].next_check_at is None
    assert s.episodes[2].first_fallback_seen_at is None
    assert 3 in s.episodes


@pytest.mark.parametrize(
    ("provider_ended", "airstamp_offset", "expected_done"),
    [
        (True, 0, True),
        (False, -(FINALE_QUIET_SECONDS - 60), False),
        (False, -(FINALE_QUIET_SECONDS + 60), True),
    ],
)
def test_refresh_completion_status(
    provider_ended: bool, airstamp_offset: float, expected_done: bool
) -> None:
    now = 10_000_000.0
    s = _season(
        provider_ended=provider_ended,
        episodes={
            1: TrackedEpisode(
                episode=1,
                airstamp=now + airstamp_offset,
                state="downloaded",
            )
        },
    )
    assert s.refresh_completion_status(now) is expected_done


def test_archive_visibility_and_schedule_refresh() -> None:
    now = 100_000.0
    recent_done = _season(
        status="completed", completed_at=now - DONE_ARCHIVE_SECONDS + 10
    )
    old_done = _season(status="completed", completed_at=now - DONE_ARCHIVE_SECONDS - 10)
    assert recent_done.is_visible_by_default(now) is True
    assert old_done.is_visible_by_default(now) is False

    stale = _season(last_schedule_sync_at=now - SCHEDULE_REFRESH_SECONDS - 1)
    fresh = _season(last_schedule_sync_at=now - 60)
    assert stale.needs_schedule_refresh(now) is True
    assert fresh.needs_schedule_refresh(now) is False
