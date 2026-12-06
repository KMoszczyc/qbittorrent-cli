"""Tests for qbit_cli.display."""

from __future__ import annotations

from io import StringIO
from unittest.mock import MagicMock

import pytest

from qbit_cli.display import (
    format_live_frame,
    print_search_table,
    print_torrents_table,
    should_stop_watching,
    watch_torrents,
)
from qbit_cli.models import SearchResult, TorrentInfo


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


def test_print_search_table(capsys: pytest.CaptureFixture[str]) -> None:
    results = [
        SearchResult("First.mkv", 1024, 12, 3, "u1", ""),
        SearchResult("Second.mkv", 2048, 4, 1, "u2", ""),
    ]
    shown = print_search_table(results, limit=1)
    assert [r.file_name for r in shown] == ["First.mkv"]
    out = capsys.readouterr().out
    assert "First.mkv" in out
    assert "Second.mkv" not in out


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
