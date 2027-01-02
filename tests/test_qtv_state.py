"""Parameterized tests for qtv state persistence, backoff, existing scan, and cron."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from qbit_cli import qtv_state
from qbit_cli.models import TorrentInfo, TrackedEpisode, TrackedSeason


def test_save_and_load_tracked_seasons(tmp_path: Path) -> None:
    target = tmp_path / "tracked.json"
    season = TrackedSeason(
        track_id=1,
        title="Severance",
        season=2,
        provider="tvmaze",
        provider_id="44933",
        save_path="/media/plex/Series/Severance/Season 02",
    )
    qtv_state.save_tracked_seasons(str(target), [season])
    loaded = qtv_state.load_tracked_seasons(str(target))
    assert len(loaded) == 1
    assert loaded[0].title == "Severance"
    assert qtv_state.next_track_id(loaded) == 2


def test_file_lock_acquires_and_releases(tmp_path: Path) -> None:
    lock_file = str(tmp_path / "qtv.lock")
    with qtv_state.FileLock(lock_file) as lock:
        assert lock.acquired is True
    assert lock.acquired is False


@pytest.mark.parametrize(
    ("attempts", "hours_since_air", "expected"),
    [
        (1, 0.2, 900.0),
        (2, 50.0, 900.0),
        (3, 2.0, 1800.0),
        (4, 12.0, 3600.0),
        (5, 48.0, 10800.0),
        (6, 120.0, 21600.0),
        (8, 200.0, 43200.0),
    ],
)
def test_compute_backoff_seconds(
    attempts: int, hours_since_air: float, expected: float
) -> None:
    assert qtv_state.compute_backoff_seconds(attempts, hours_since_air) == expected


@pytest.mark.parametrize(
    ("root", "title", "season", "expected"),
    [
        (
            "/media/plex/Series",
            "Severance",
            2,
            "/media/plex/Series/Severance/Season 02",
        ),
        (
            "/media/plex/Series/",
            "Re:Zero - Starting Life?",
            3,
            "/media/plex/Series/ReZero - Starting Life/Season 03",
        ),
    ],
)
def test_build_season_save_path_posix(
    root: str, title: str, season: int, expected: str
) -> None:
    assert qtv_state.build_season_save_path(root, title, season) == expected


def test_detect_existing_episodes_from_qbit_and_disk(tmp_path: Path) -> None:
    season_dir = tmp_path / "Severance" / "Season 02"
    season_dir.mkdir(parents=True)
    (season_dir / "Severance.S02E02.1080p.mkv").write_bytes(b"x")

    tracked = TrackedSeason(
        track_id=1,
        title="Severance",
        season=2,
        provider="tvmaze",
        provider_id="1",
        save_path=str(season_dir),
        episodes={
            1: TrackedEpisode(episode=1, airstamp=100.0),
            2: TrackedEpisode(episode=2, airstamp=200.0),
            3: TrackedEpisode(episode=3, airstamp=300.0),
        },
    )
    torrents = [
        TorrentInfo(
            hash="aaa",
            name="Severance.S02E01.2160p.WEB-DL",
            size=100,
            progress=1.0,
            dlspeed=0,
            eta=0,
            state="uploading",
            num_seeds=10,
            downloaded=100,
            ratio=1.0,
            completion_on=1000,
            save_path=str(season_dir),
        )
    ]
    found = qtv_state.detect_existing_episodes(tracked, torrents, str(tmp_path))
    assert found == {1, 2}


def test_crontab_merge_and_remove() -> None:
    existing = "0 3 * * * /usr/local/bin/backup.sh\n"
    block = qtv_state.render_cron_block("/opt/qbit/qtv.sh")
    merged = qtv_state.merge_crontab_text(existing, block)
    assert "backup.sh" in merged
    assert qtv_state.CRON_MARKER_START in merged

    merged_twice = qtv_state.merge_crontab_text(merged, block)
    assert merged_twice.count(qtv_state.CRON_MARKER_START) == 1

    removed = qtv_state.remove_crontab_block(merged_twice)
    assert "backup.sh" in removed
    assert qtv_state.CRON_MARKER_START not in removed


def test_install_and_uninstall_user_cron(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"crontab": "0 4 * * * echo hi\n"}

    def _fake_run(cmd, input=None, capture_output=True, text=True, check=False):
        _ = capture_output, text, check
        if cmd == ["crontab", "-l"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=state["crontab"], stderr=""
            )
        state["crontab"] = input or ""
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(qtv_state.subprocess, "run", _fake_run)
    ok, _ = qtv_state.install_user_cron("/opt/qbit/qtv.sh")
    assert ok is True
    assert qtv_state.CRON_MARKER_START in state["crontab"]

    ok_rm, _ = qtv_state.uninstall_user_cron()
    assert ok_rm is True
    assert qtv_state.CRON_MARKER_START not in state["crontab"]
    assert "echo hi" in state["crontab"]
