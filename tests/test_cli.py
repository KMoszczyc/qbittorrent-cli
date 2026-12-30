"""Tests for qbit_cli.cli."""

from __future__ import annotations

import urllib.error
from unittest.mock import MagicMock

import pytest

from qbit_cli import cli
from qbit_cli.models import Destination, ProbeResult, SearchResult, TorrentInfo

GIB = 1024**3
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
                "auto": False,
                "remux": False,
                "priority": None,
                "timeout": 10.0,
                "plugins": "enabled",
                "sort": "seeders",
            },
        ),
        (
            ["-A", "-R", "-s", "best", "dune"],
            {"auto": True, "remux": True, "sort": "best", "query": ["dune"]},
        ),
        (
            ["-p", "fast", "--timeout", "0", "--plugins", "all", "dune"],
            {
                "priority": "fast",
                "timeout": 0.0,
                "plugins": "all",
                "query": ["dune"],
            },
        ),
        (
            ["--plugins", "1337x,piratebay", "dune"],
            {"plugins": "1337x,piratebay", "query": ["dune"]},
        ),
        (
            ["--priority", "small", "dune"],
            {"priority": "small", "query": ["dune"]},
        ),
        (
            ["-v", "--log-file", "/tmp/qbit.log", "dune"],
            {"verbose": True, "log_file": "/tmp/qbit.log", "query": ["dune"]},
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


def test_cli_default_limits() -> None:
    assert cli.DEFAULT_SEARCH_LIMIT == 35
    assert cli.AUTO_MAX_ATTEMPTS == 5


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


@pytest.mark.parametrize(
    ("query", "expected_present", "expected_absent"),
    [
        ("two towers", "The.Lord.of.the.Rings.The.Two.Towers.2002.mkv", "Dune.mkv"),
        (
            "matrix",
            "No torrents found matching 'matrix' (filter=completed).",
            "Dune.mkv",
        ),
    ],
)
def test_run_list_filters_by_query(
    capsys: pytest.CaptureFixture[str],
    query: str,
    expected_present: str,
    expected_absent: str,
) -> None:
    client = MagicMock()
    client.get_torrents.return_value = [
        TorrentInfo(
            "h1",
            "The.Lord.of.the.Rings.The.Two.Towers.2002.mkv",
            1000,
            1000,
            1.0,
            0,
            0,
            "uploading",
            1.0,
            1700000000,
            "/movies",
        ),
        TorrentInfo(
            "h2",
            "Dune.mkv",
            1000,
            1000,
            1.0,
            0,
            0,
            "uploading",
            1.0,
            1700000100,
            "/movies",
        ),
    ]
    assert cli.run_list(client, "completed", limit=None, query=query) == 0
    out = capsys.readouterr().out
    assert expected_present in out
    assert expected_absent not in out


def test_main_list_passes_query(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_run_list = MagicMock(return_value=0)
    monkeypatch.setattr(cli, "run_list", mock_run_list)
    code = cli.main("http://127.0.0.1:8085", DESTINATIONS, argv=["lord", "-l"])
    assert code == 0
    mock_run_list.assert_called_once()
    assert mock_run_list.call_args.kwargs == {"query": "lord"}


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
    client.verify_added_torrent.return_value = ProbeResult(ok=True, hashes={"new_hash"})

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


def test_run_search_no_watch_verifies_and_skips_live_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = iter(["1", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    watched: list[set[str]] = []
    monkeypatch.setattr(
        cli, "watch_torrents", lambda _client, hashes: watched.append(hashes)
    )
    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult("Ubuntu.iso", 1024, 50, 2, "magnet:?xt=1", "")
    ]
    client.get_torrents.return_value = []
    client.add_torrent.return_value = "Ok."
    client.verify_added_torrent.return_value = ProbeResult(ok=True, hashes={"h1"})

    code = cli.run_search(
        client=client,
        query="ubuntu",
        sort_by="seeders",
        limit=20,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=False,
    )
    assert code == 0
    assert watched == []
    client.verify_added_torrent.assert_called_once()


def test_run_search_retries_after_dead_manual_pick(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = iter(["1", "1", "2"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult("Dead.mkv", int(14 * GIB), 50, 2, "magnet:?xt=1", ""),
        SearchResult("Good.mkv", int(14 * GIB), 30, 2, "magnet:?xt=2", ""),
    ]
    client.get_torrents.return_value = []
    client.add_torrent.return_value = "Ok."
    client.verify_added_torrent.side_effect = [
        ProbeResult(ok=False, hashes=set(), reason="No metadata or active seeds found"),
        ProbeResult(ok=True, hashes={"good_hash"}),
    ]

    code = cli.run_search(
        client=client,
        query="movie",
        sort_by="seeders",
        limit=20,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=False,
    )
    assert code == 0
    err = capsys.readouterr().err
    assert "No metadata or active seeds found" in err
    assert client.add_torrent.call_count == 2


def test_run_search_failed_add_non_tty_returns_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = iter(["1", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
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
    client.verify_added_torrent.assert_not_called()


def test_run_search_auto_picks_and_falls_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    watched: list[set[str]] = []
    monkeypatch.setattr(
        cli, "watch_torrents", lambda _client, hashes: watched.append(hashes)
    )
    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult(
            "Severance.S02E01.2160p.DV.HDR.x265.EAC3",
            int(3 * GIB),
            40,
            2,
            "https://example.com/ep1",
            "",
            engine_name="1337x",
        ),
        SearchResult(
            "Severance.S02E01.1080p.BluRay.10bit.x265.EAC3",
            int(2.5 * GIB),
            35,
            2,
            "magnet:?xt=urn:btih:" + "b" * 40,
            "",
        ),
    ]
    client.get_torrents.return_value = []
    client.add_torrent.return_value = "Ok."
    client.verify_added_torrent.side_effect = [
        ProbeResult(ok=False, hashes=set(), reason="No metadata or active seeds found"),
        ProbeResult(ok=True, hashes={"live_hash"}),
    ]

    destinations = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    code = cli.run_search(
        client=client,
        query="severance s02e01",
        sort_by="seeders",
        limit=20,
        destinations=destinations,
        watch=True,
        auto=True,
    )
    assert code == 0
    assert watched == [{"live_hash"}]
    first_call = client.add_torrent.call_args_list[0]
    assert first_call.args == ("https://example.com/ep1", "/media/plex/Series")
    assert first_call.kwargs == {"downloader": "1337x"}
    err = capsys.readouterr().err
    assert "Skipped: No metadata or active seeds found" in err


def test_run_search_auto_all_fail_non_tty_returns_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult("M.2025.2160p.x265", int(15 * GIB), 10, 1, "magnet:?xt=1", "")
    ]
    client.get_torrents.return_value = []
    client.add_torrent.return_value = "Ok."
    client.verify_added_torrent.return_value = ProbeResult(
        ok=False, hashes=set(), reason="No metadata or active seeds found"
    )

    code = cli.run_search(
        client=client,
        query="m 2025",
        sort_by="seeders",
        limit=20,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=False,
        auto=True,
    )
    assert code == 1
    assert "Auto-selection could not verify" in capsys.readouterr().err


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
    client.get_torrents.return_value = []
    client.add_torrent.return_value = "Ok."
    client.verify_added_torrent.return_value = ProbeResult(ok=True, hashes={"h1"})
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


@pytest.mark.parametrize(
    ("add_resp", "download_url", "expected_hash_arg"),
    [
        (
            '{"added_torrent_ids":["2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"],'
            '"failure_count":0,"pending_count":0,"success_count":1}',
            "https://example.com/movie.torrent",
            "2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe",
        ),
        (
            '{"added_torrent_ids":[],"failure_count":0,"pending_count":1,"success_count":0}',
            "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "a" * 40,
        ),
    ],
)
def test_queue_and_verify_v5_json_success(
    add_resp: str, download_url: str, expected_hash_arg: str
) -> None:
    client = MagicMock()
    client.get_torrents.return_value = []
    client.add_torrent.return_value = add_resp
    client.verify_added_torrent.return_value = ProbeResult(
        ok=True, hashes={expected_hash_arg}
    )
    candidate = SearchResult("Movie.2024", 1024, 50, 2, download_url, "")
    dest = Destination("1", "Movies", "/media/plex/Movies")

    probe = cli.queue_and_verify(client, candidate, dest)
    assert probe.ok is True
    client.verify_added_torrent.assert_called_once_with(
        set(), expected_hash=expected_hash_arg
    )


@pytest.mark.parametrize(
    ("existing_state", "has_existing", "expected_ok", "expected_already"),
    [
        ("downloading", True, True, True),
        ("error", True, False, True),
        ("downloading", False, False, False),
    ],
)
def test_queue_and_verify_v5_conflict(
    existing_state: str,
    has_existing: bool,
    expected_ok: bool,
    expected_already: bool,
) -> None:
    btih = "a" * 40
    client = MagicMock()
    client.get_torrents.return_value = (
        [
            TorrentInfo(
                hash=btih,
                name="Existing",
                size=1024,
                downloaded=512,
                progress=0.5,
                dlspeed=100,
                eta=10,
                state=existing_state,
                ratio=0.0,
                completion_on=0,
                save_path="/media/plex/Movies",
            )
        ]
        if has_existing
        else []
    )
    client.add_torrent.return_value = (
        '{"added_torrent_ids":[],"failure_count":1,"pending_count":0,"success_count":0}'
    )
    candidate = SearchResult(
        "Movie.2024", 1024, 50, 2, f"magnet:?xt=urn:btih:{btih}", ""
    )
    dest = Destination("1", "Movies", "/media/plex/Movies")

    probe = cli.queue_and_verify(client, candidate, dest)
    assert probe.ok is expected_ok
    assert probe.already_existed is expected_already
    client.verify_added_torrent.assert_not_called()


def test_run_search_accepts_v5_json_add_response(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = iter(["1", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    watched: list[set[str]] = []
    monkeypatch.setattr(
        cli, "watch_torrents", lambda _client, hashes: watched.append(hashes)
    )
    client = MagicMock()
    client.search_torrents.return_value = [
        SearchResult("Movie.2024", 1024, 50, 2, "magnet:?xt=1", "")
    ]
    client.get_torrents.return_value = []
    client.add_torrent.return_value = (
        '{"added_torrent_ids":["2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"],'
        '"failure_count":0,"pending_count":0,"success_count":1}'
    )
    client.verify_added_torrent.return_value = ProbeResult(
        ok=True, hashes={"2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"}
    )

    code = cli.run_search(
        client=client,
        query="movie",
        sort_by="seeders",
        limit=20,
        destinations={"1": Destination("1", "Movies", "/media/plex/Movies")},
        watch=True,
    )
    assert code == 0
    assert watched == [{"2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"}]
    assert "Queued -> /media/plex/Movies" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("add_resp", "watch", "expected_msg", "expected_watched"),
    [
        (
            '{"added_torrent_ids":["2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"],'
            '"failure_count":0,"pending_count":0,"success_count":1}',
            True,
            "Queued -> /media/plex/Movies",
            [{"2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"}],
        ),
        (
            '{"added_torrent_ids":[],"failure_count":1,"pending_count":0,"success_count":0}',
            True,
            "Already in qBittorrent -> /media/plex/Movies",
            [{"a" * 40}],
        ),
        (
            "Conflict",
            False,
            "Already in qBittorrent -> /media/plex/Movies",
            [],
        ),
    ],
)
def test_queue_and_watch_v5_json_and_conflict(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    add_resp: str,
    watch: bool,
    expected_msg: str,
    expected_watched: list[set[str]],
) -> None:
    btih = "a" * 40
    watched: list[set[str]] = []
    monkeypatch.setattr(
        cli, "watch_torrents", lambda _client, hashes: watched.append(hashes)
    )
    client = MagicMock()
    client.get_torrents.return_value = [
        TorrentInfo(
            hash=btih,
            name="Existing",
            size=1024,
            downloaded=512,
            progress=0.5,
            dlspeed=100,
            eta=10,
            state="downloading",
            ratio=0.0,
            completion_on=0,
            save_path="/media/plex/Movies",
        )
    ]
    client.add_torrent.return_value = add_resp
    client.wait_for_new_torrents.return_value = {
        "2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"
    }

    dest = Destination("1", "Movies", "/media/plex/Movies")
    code = cli.queue_and_watch(client, f"magnet:?xt=urn:btih:{btih}", dest, watch=watch)
    assert code == 0
    assert watched == expected_watched
    assert expected_msg in capsys.readouterr().out


@pytest.mark.parametrize(
    ("query", "search_side_effect", "expected_calls", "expected_output"),
    [
        (
            "wśród nocnej ciszy",
            [
                [],
                [
                    SearchResult(
                        "Wsrod nocnej ciszy S01E01", 1024, 20, 1, "magnet:?xt=1", ""
                    )
                ],
            ],
            ["wśród nocnej ciszy", "wsrod nocnej ciszy"],
            "retrying with 'wsrod nocnej ciszy'",
        ),
        (
            "wśród nocnej ciszy",
            [
                [
                    SearchResult(
                        "Wśród nocnej ciszy S01E01", 1024, 20, 1, "magnet:?xt=1", ""
                    )
                ],
            ],
            ["wśród nocnej ciszy"],
            "",
        ),
        (
            "dune 2024",
            [[]],
            ["dune 2024"],
            "No results found.",
        ),
    ],
)
def test_run_search_diacritic_fallback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    query: str,
    search_side_effect: list[list[SearchResult]],
    expected_calls: list[str],
    expected_output: str,
) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "")
    client = MagicMock()
    client.search_torrents.side_effect = search_side_effect

    code = cli.run_search(
        client=client,
        query=query,
        sort_by="seeders",
        limit=10,
        destinations=DESTINATIONS,
        watch=False,
        plugins="enabled",
    )
    assert code == 0
    called_queries = [c.args[0] for c in client.search_torrents.call_args_list]
    assert called_queries == expected_calls
    for c in client.search_torrents.call_args_list:
        assert c.kwargs["plugins"] == "enabled"
    if expected_output:
        assert expected_output in capsys.readouterr().out


def test_build_parser_tv_flags() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(
        ["-S", "1-2", "-E", "3,4", "--episodes", "--flat", "severance"]
    )
    assert args.season == "1-2"
    assert args.episode == "3,4"
    assert args.episodes is True
    assert args.flat is True
    assert args.query == ["severance"]


def test_main_invalid_season_arg_returns_2(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(
        "http://127.0.0.1:8085",
        {"1": ("Movies", "/movies"), "2": ("Series", "/series")},
        ["-S", "3-1", "severance"],
    )
    assert code == 2
    assert "Invalid TV filter" in capsys.readouterr().err


def _tv_results() -> list[SearchResult]:
    return [
        SearchResult(
            "Show S01 2160p WEB-DL H265 AC3",
            40 * GIB,
            80,
            5,
            "magnet:?xt=urn:btih:1111111111111111111111111111111111111111",
            "",
        ),
        SearchResult(
            "Show S01E01 1080p WEB-DL H265 AC3",
            int(1.2 * GIB),
            60,
            2,
            "magnet:?xt=urn:btih:2222222222222222222222222222222222222222",
            "",
        ),
        SearchResult(
            "Show S01E01 1080p WEB-DL H265 AC3 alt",
            int(1.2 * GIB),
            40,
            2,
            "magnet:?xt=urn:btih:3333333333333333333333333333333333333333",
            "",
        ),
        SearchResult(
            "Show S01E02 1080p WEB-DL H265 AC3",
            int(1.2 * GIB),
            50,
            2,
            "magnet:?xt=urn:btih:4444444444444444444444444444444444444444",
            "",
        ),
    ]


def test_queue_plan_with_fallback_retries_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    from qbit_cli.models import ProbeResult
    from qbit_cli.tv import assemble_season_episodes

    results = _tv_results()
    plan = assemble_season_episodes(results, season=1, query="show", priority="quality")
    assert plan is not None
    calls: list[str] = []

    def _fake_probe(_client, candidate: SearchResult, _dest) -> ProbeResult:
        calls.append(candidate.file_name)
        if candidate.file_name == "Show S01E01 1080p WEB-DL H265 AC3":
            return ProbeResult(ok=False, hashes=set(), reason="No seeds")
        return ProbeResult(
            ok=True,
            hashes={candidate.file_url[-4:]},
            reason="",
        )

    dests = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    monkeypatch.setattr(cli, "queue_and_verify", _fake_probe)
    hashes, failures = cli.queue_plan_with_fallback(MagicMock(), plan, dests["2"])
    assert failures == []
    assert len(hashes) == 2
    assert "Show S01E01 1080p WEB-DL H265 AC3 alt" in calls


def test_run_search_tv_plan_s1e_with_default_dest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dests = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    client = MagicMock()
    client.search_torrents.return_value = _tv_results()
    inputs = iter(["S1E", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    queued: list[tuple[str, str]] = []

    def _fake_probe(_client, candidate: SearchResult, dest) -> ProbeResult:
        queued.append((candidate.file_name, dest.path))
        return ProbeResult(ok=True, hashes={candidate.file_url[-4:]}, reason="")

    monkeypatch.setattr(cli, "queue_and_verify", _fake_probe)
    code = cli.run_search(
        client=client,
        query="show",
        sort_by="seeders",
        limit=20,
        destinations=dests,
        watch=False,
    )
    assert code == 0
    assert len(queued) == 2
    assert all(path == dests["2"].path for _, path in queued)


def test_run_search_tv_raw_toggle_and_multiselect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dests = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    client = MagicMock()
    client.search_torrents.return_value = _tv_results()
    inputs = iter(["r", "1,2", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    queued: list[str] = []

    def _fake_probe(_client, candidate: SearchResult, _dest) -> ProbeResult:
        queued.append(candidate.file_name)
        return ProbeResult(ok=True, hashes={candidate.file_url[-4:]}, reason="")

    monkeypatch.setattr(cli, "queue_and_verify", _fake_probe)
    code = cli.run_search(
        client=client,
        query="show",
        sort_by="seeders",
        limit=20,
        destinations=dests,
        watch=False,
    )
    assert code == 0
    assert len(queued) == 2


def test_run_search_tv_auto_respects_episodes_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dests = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    client = MagicMock()
    client.search_torrents.return_value = _tv_results()
    queued: list[str] = []

    def _fake_probe(_client, candidate: SearchResult, _dest) -> ProbeResult:
        queued.append(candidate.file_name)
        return ProbeResult(ok=True, hashes={candidate.file_url[-4:]}, reason="")

    monkeypatch.setattr(cli, "queue_and_verify", _fake_probe)
    code = cli.run_search(
        client=client,
        query="show",
        sort_by="seeders",
        limit=20,
        destinations=dests,
        watch=False,
        auto=True,
        prefer_episodes=True,
    )
    assert code == 0
    assert len(queued) == 2
    assert all("E0" in name for name in queued)


def test_run_search_flat_disables_tv_grouping(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dests = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    client = MagicMock()
    client.search_torrents.return_value = _tv_results()
    monkeypatch.setattr("builtins.input", lambda _: "")
    code = cli.run_search(
        client=client,
        query="show",
        sort_by="seeders",
        limit=20,
        destinations=dests,
        watch=False,
        flat=True,
    )
    assert code == 0
    assert "Quick Plans" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("timed_out", "engine_name", "expect_note", "expect_engine"),
    [
        (True, "1337x", True, True),
        (True, "", True, False),
        (False, "1337x", False, False),
    ],
)
def test_run_search_timeout_notice(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    timed_out: bool,
    engine_name: str,
    expect_note: bool,
    expect_engine: bool,
) -> None:
    dests = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    client = MagicMock()
    client.last_search_timed_out = timed_out
    client.search_torrents.return_value = [
        SearchResult(
            "Dune 2024 2160p WEB-DL H265",
            int(12.0 * GIB),
            120,
            5,
            "magnet:?xt=urn:btih:1",
            "",
            engine_name=engine_name,
        )
    ]
    monkeypatch.setattr("builtins.input", lambda _: "")
    code = cli.run_search(
        client=client,
        query="dune 2024",
        sort_by="seeders",
        limit=20,
        destinations=dests,
        watch=False,
        search_timeout=10.0,
    )
    assert code == 0
    out = capsys.readouterr().out
    assert ("Note: search reached 10s timeout" in out) is expect_note
    assert ("from 1337x" in out) is expect_engine


def test_run_search_single_episode_prompt_omits_plans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dests = {
        "1": Destination("1", "Movies", "/media/plex/Movies"),
        "2": Destination("2", "Series", "/media/plex/Series"),
    }
    client = MagicMock()
    client.last_search_timed_out = False
    client.search_torrents.return_value = [
        SearchResult(
            "Show S01E02 2160p WEB-DL H265",
            int(6.0 * GIB),
            300,
            5,
            "magnet:?xt=urn:btih:1",
            "",
        ),
        SearchResult(
            "Show S01E02 1080p WEB-DL H264",
            int(1.8 * GIB),
            120,
            2,
            "magnet:?xt=urn:btih:2",
            "",
        ),
    ]
    seen_prompts: list[str] = []

    def _fake_input(prompt: str) -> str:
        seen_prompts.append(prompt)
        return ""

    monkeypatch.setattr("builtins.input", _fake_input)
    code = cli.run_search(
        client=client,
        query="show s01e02",
        sort_by="seeders",
        limit=20,
        destinations=dests,
        watch=False,
    )
    assert code == 0
    assert seen_prompts
    assert "S1, S1E" not in seen_prompts[0]
    assert "Select torrent #(s)" in seen_prompts[0]
