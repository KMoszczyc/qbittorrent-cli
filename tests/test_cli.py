"""Tests for qbit_cli.cli."""

from __future__ import annotations

import urllib.error
from unittest.mock import MagicMock

import pytest

from qbit_cli import cli
from qbit_cli.models import Destination, SearchResult, TorrentInfo

DESTINATIONS = {
    "1": ("Movies", "/media/plex/Movies"),
    "2": ("Series", "/media/plex/Series"),
}


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (
            ["dune", "2024"],
            {
                "query": ["dune", "2024"],
                "list": False,
                "watch": False,
                "no_watch": False,
            },
        ),
        (["-l"], {"query": [], "list": True, "filter": "completed", "limit": None}),
        (
            ["--list", "--filter", "all", "-n", "5"],
            {"list": True, "filter": "all", "limit": 5},
        ),
        (["-w"], {"list": False, "watch": True, "query": []}),
        (["ubuntu", "--no-watch"], {"query": ["ubuntu"], "no_watch": True}),
        (["-a"], {"add": "", "query": [], "dest": None}),
        (
            ["--add", "magnet:?xt=urn:btih:1", "-d", "Movies"],
            {"add": "magnet:?xt=urn:btih:1", "dest": "Movies"},
        ),
    ],
)
def test_build_parser(argv: list[str], expected: dict) -> None:
    args = cli.build_parser().parse_args(argv)
    for key, val in expected.items():
        assert getattr(args, key) == val


@pytest.mark.parametrize(
    ("choice", "expected_path"), [("1", "/media/plex/Movies"), ("9", None)]
)
def test_prompt_destination(
    monkeypatch: pytest.MonkeyPatch, choice: str, expected_path: str | None
) -> None:
    monkeypatch.setattr("builtins.input", lambda _: choice)
    destinations = {"1": Destination("1", "Movies", "/media/plex/Movies")}
    picked = cli.prompt_destination(destinations)
    assert (picked.path if picked else None) == expected_path


def test_run_list_prints_torrents(capsys: pytest.CaptureFixture[str]) -> None:
    client = MagicMock()
    client.get_torrents.return_value = [
        TorrentInfo(
            "h1",
            "Movie.mkv",
            1000,
            1000,
            1.0,
            0,
            0,
            "uploading",
            1.5,
            1700000000,
            "/movies",
        )
    ]
    code = cli.run_list(client, "completed", limit=None)
    assert code == 0
    assert "Movie.mkv" in capsys.readouterr().out


def test_run_list_empty(capsys: pytest.CaptureFixture[str]) -> None:
    client = MagicMock()
    client.get_torrents.return_value = []
    assert cli.run_list(client, "completed", limit=None) == 0
    assert "No torrents found" in capsys.readouterr().out


def test_run_watch_skips_when_nothing_downloading(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = MagicMock()
    client.get_torrents.return_value = []
    assert cli.run_watch(client) == 0
    assert "No active downloads." in capsys.readouterr().out


def test_run_search_queues_and_watches(monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = iter(["1", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    watched: list[set[str]] = []
    monkeypatch.setattr(
        cli, "watch_torrents", lambda _client, hashes: watched.append(hashes)
    )

    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult("Dune.mkv", 1024, 50, 2, "magnet:?xt=1", "")
    ]
    client.get_torrents.return_value = [
        TorrentInfo(
            "old", "Old.mkv", 100, 100, 1.0, 0, 0, "uploading", 1.0, 100, "/movies"
        )
    ]
    client.add_torrent.return_value = "Ok."
    client.wait_for_new_torrents.return_value = {"new_hash"}

    code = cli.run_search(
        client=client,
        query="dune",
        sort_by="seeders",
        limit=20,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=True,
    )
    assert code == 0
    assert watched == [{"new_hash"}]


def test_run_search_no_watch_does_not_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = iter(["1", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult("Ubuntu.iso", 1024, 50, 2, "magnet:?xt=1", "")
    ]
    client.add_torrent.return_value = "Ok."

    code = cli.run_search(
        client=client,
        query="ubuntu",
        sort_by="seeders",
        limit=20,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=False,
    )
    assert code == 0
    client.wait_for_new_torrents.assert_not_called()


def test_run_search_failed_add_skips_watch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = iter(["1", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult("Ubuntu.iso", 1024, 50, 2, "magnet:?xt=1", "")
    ]
    client.get_torrents.return_value = []
    client.add_torrent.return_value = "Fails."

    code = cli.run_search(
        client=client,
        query="ubuntu",
        sort_by="seeders",
        limit=20,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=True,
    )
    assert code == 1
    assert "qBittorrent response: Fails." in capsys.readouterr().err
    client.wait_for_new_torrents.assert_not_called()


def test_main_dispatches_and_handles_connection_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        cli,
        "run_list",
        MagicMock(side_effect=urllib.error.URLError("connection refused")),
    )
    code = cli.main("http://127.0.0.1:8085", DESTINATIONS, argv=["-l"])
    assert code == 1
    assert "Error connecting to qBittorrent" in capsys.readouterr().err


def test_main_no_args_returns_2(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main("http://127.0.0.1:8085", DESTINATIONS, argv=[])
    assert code == 2
    assert "usage: qbit" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("watch", "expected_watch_calls"),
    [(True, [{"new_hash"}]), (False, [])],
)
def test_queue_and_watch(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    watch: bool,
    expected_watch_calls: list[set[str]],
) -> None:
    watched: list[set[str]] = []
    monkeypatch.setattr(
        cli, "watch_torrents", lambda _client, hashes: watched.append(hashes)
    )
    client = MagicMock()
    client.get_torrents.return_value = []
    client.add_torrent.return_value = "Ok."
    client.wait_for_new_torrents.return_value = {"new_hash"}

    dest = Destination("1", "Movies", "/media/plex/Movies")
    code = cli.queue_and_watch(client, "magnet:?xt=urn:btih:1", dest, watch=watch)

    assert code == 0
    assert watched == expected_watch_calls
    assert "Queued -> /media/plex/Movies" in capsys.readouterr().out
    client.add_torrent.assert_called_once_with(
        "magnet:?xt=urn:btih:1", "/media/plex/Movies"
    )


def test_run_add_prompts_for_link_and_destination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = iter(['"magnet:?xt=urn:btih:abc"', "2"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    watched: list[set[str]] = []
    monkeypatch.setattr(
        cli, "watch_torrents", lambda _client, hashes: watched.append(hashes)
    )

    client = MagicMock()
    client.get_torrents.return_value = []
    client.add_torrent.return_value = "Ok."
    client.wait_for_new_torrents.return_value = {"h_new"}

    destinations = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    code = cli.run_add(
        client=client,
        raw_link="",
        destinations=destinations,
        watch=True,
    )
    assert code == 0
    client.add_torrent.assert_called_once_with(
        "magnet:?xt=urn:btih:abc", "/media/plex/Series"
    )
    assert watched == [{"h_new"}]


def test_run_add_empty_paste_cancels(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "   ")
    client = MagicMock()
    code = cli.run_add(
        client=client,
        raw_link="",
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=True,
    )
    assert code == 0
    assert "Cancelled." in capsys.readouterr().out
    client.add_torrent.assert_not_called()


@pytest.mark.parametrize("bad_link", ["not-a-link", "ftp://example.com/a.torrent"])
def test_run_add_invalid_link_returns_1(
    capsys: pytest.CaptureFixture[str], bad_link: str
) -> None:
    client = MagicMock()
    code = cli.run_add(
        client=client,
        raw_link=bad_link,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=False,
    )
    assert code == 1
    assert "Invalid link" in capsys.readouterr().err
    client.add_torrent.assert_not_called()


def test_run_search_with_preselected_dest_skips_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "1")
    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult("Ubuntu.iso", 1024, 50, 2, "magnet:?xt=1", "")
    ]
    client.add_torrent.return_value = "Ok."
    dest = Destination("2", "Series", "/media/plex/Series")

    code = cli.run_search(
        client=client,
        query="ubuntu",
        sort_by="seeders",
        limit=20,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies"), "2": dest},
        watch=False,
        dest=dest,
    )
    assert code == 0
    client.add_torrent.assert_called_once_with("magnet:?xt=1", "/media/plex/Series")


@pytest.mark.parametrize(
    "argv",
    [
        ["magnet:?xt=urn:btih:1", "--no-watch", "-d", "1"],
        ["-a", "magnet:?xt=urn:btih:1", "--no-watch", "-d", "movies"],
        ["-a", "-d", "1", "magnet:?xt=urn:btih:1", "--no-watch"],
    ],
)
def test_main_dispatches_direct_add(
    monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    mock_client = MagicMock()
    mock_client.add_torrent.return_value = "Ok."
    monkeypatch.setattr(cli, "QBitClient", lambda _url: mock_client)

    code = cli.main("http://127.0.0.1:8085", DESTINATIONS, argv=argv)
    assert code == 0
    mock_client.add_torrent.assert_called_once_with(
        "magnet:?xt=urn:btih:1", "/media/plex/Movies"
    )
    mock_client.search_torrents.assert_not_called()


def test_main_unknown_dest_returns_2(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(
        "http://127.0.0.1:8085",
        DESTINATIONS,
        argv=["-a", "magnet:?xt=urn:btih:1", "-d", "music"],
    )
    assert code == 2
    assert "Unknown destination 'music'" in capsys.readouterr().err


def test_main_conflicting_add_args_returns_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = cli.main(
        "http://127.0.0.1:8085",
        DESTINATIONS,
        argv=["-a", "magnet:?xt=urn:btih:1", "extra"],
    )
    assert code == 2
    assert "Unexpected positional arguments" in capsys.readouterr().err
