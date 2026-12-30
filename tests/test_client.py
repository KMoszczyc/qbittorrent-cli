"""Tests for qbit_cli.client."""

from __future__ import annotations

import json
import urllib.error
from io import BytesIO
from unittest.mock import MagicMock

import pytest

from qbit_cli.client import QBitClient, _read_http_error_body


class _FakeResponse:
    def __init__(self, body: str) -> None:
        self._buf = BytesIO(body.encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _make_client(responses: list[str | Exception]) -> tuple[QBitClient, list]:
    recorded: list = []
    queue = list(responses)

    def _open(req, timeout=15.0):  # noqa: ANN001, ANN202
        recorded.append((req.get_method(), req.full_url, req.data, timeout))
        nxt = queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return _FakeResponse(nxt)

    opener = MagicMock()
    opener.open.side_effect = _open
    return QBitClient("http://127.0.0.1:8085/", opener=opener), recorded


def test_api_get_and_post() -> None:
    client, recorded = _make_client(["ok-get", "ok-post"])
    assert client.api_get("/api/v2/torrents/info", {"filter": "completed"}) == "ok-get"
    assert client.api_post("/api/v2/torrents/add", {"urls": "magnet:1"}) == "ok-post"

    assert recorded[0][0] == "GET"
    assert (
        recorded[0][1] == "http://127.0.0.1:8085/api/v2/torrents/info?filter=completed"
    )
    assert recorded[1][0] == "POST"
    assert recorded[1][1] == "http://127.0.0.1:8085/api/v2/torrents/add"
    assert recorded[1][2] == b"urls=magnet%3A1"


def test_search_torrents_polls_and_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("qbit_cli.client.time.sleep", lambda _: None)
    responses = [
        json.dumps({"id": 7}),
        json.dumps({"status": "Running", "results": []}),
        json.dumps(
            {
                "status": "Stopped",
                "results": [
                    {
                        "fileName": "Ubuntu.iso",
                        "fileSize": 1000,
                        "nbSeeders": 50,
                        "nbLeechers": 2,
                        "fileUrl": "magnet:?xt=1",
                        "pubDate": 1735689600,
                        "engineName": "ubuntu_plugin",
                    }
                ],
            }
        ),
        "",
        urllib.error.URLError("cleanup ignored"),
    ]
    client, recorded = _make_client(responses)
    results = client.search_torrents("ubuntu", poll_interval=0.01)

    assert len(results) == 1
    assert results[0].file_name == "Ubuntu.iso"
    assert results[0].pub_date == 1735689600
    assert results[0].engine_name == "ubuntu_plugin"
    assert recorded[0][1].endswith("/api/v2/search/start")
    assert b"plugins=enabled" in recorded[0][2]
    urls = [item[1] for item in recorded]
    assert "/api/v2/search/results" in urls[1]
    assert "offset=0" in urls[1]
    assert "limit=500" in urls[1]
    assert "/api/v2/search/results" in urls[2]
    assert "offset=0" in urls[2]
    assert urls[-2].endswith("/api/v2/search/stop")
    assert urls[-1].endswith("/api/v2/search/delete")


def test_add_torrent_and_get_torrents() -> None:
    torrents_payload = json.dumps(
        [
            {
                "hash": "abc",
                "name": "Dune",
                "size": 500,
                "progress": 1.0,
                "state": "uploading",
            }
        ]
    )
    client, _ = _make_client(["Ok.", torrents_payload])

    assert client.add_torrent("magnet:?xt=1", "/media/plex/Movies") == "Ok."
    torrents = client.get_torrents("completed")
    assert len(torrents) == 1
    assert torrents[0].hash == "abc"


def test_add_torrent_downloader_fallback_on_400() -> None:
    err = urllib.error.HTTPError(
        "http://127.0.0.1:8085/api/v2/torrents/add", 400, "Bad Request", {}, None
    )
    client, recorded = _make_client([err, "Ok."])

    resp = client.add_torrent(
        "https://example.com/item", "/media/plex/Movies", downloader="1337x"
    )
    assert resp == "Ok."
    assert b"downloader=1337x" in recorded[0][2]
    assert b"downloader=" not in recorded[1][2]


def test_delete_torrents() -> None:
    client, recorded = _make_client(["Ok."])
    client.delete_torrents(set())
    assert recorded == []

    client.delete_torrents({"b", "a"}, delete_files=True)
    assert recorded[0][1].endswith("/api/v2/torrents/delete")
    assert recorded[0][2] == b"hashes=a%7Cb&deleteFiles=true"


def test_get_torrents_rejects_non_list() -> None:
    client, _ = _make_client(['{"unexpected": true}'])
    with pytest.raises(ValueError):
        client.get_torrents("all")


@pytest.mark.parametrize(
    ("polls", "expected"),
    [
        (
            [
                json.dumps([{"hash": "old"}]),
                json.dumps([{"hash": "old"}, {"hash": "new1"}]),
            ],
            {"new1"},
        ),
        (
            [
                json.dumps([{"hash": "old"}]),
                json.dumps([{"hash": "old"}]),
            ],
            set(),
        ),
    ],
)
def test_wait_for_new_torrents(
    monkeypatch: pytest.MonkeyPatch, polls: list[str], expected: set[str]
) -> None:
    monkeypatch.setattr("qbit_cli.client.time.sleep", lambda _: None)
    ticks = iter([0.0, 0.1, 10.0])
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: next(ticks))

    client, _ = _make_client(polls)
    assert (
        client.wait_for_new_torrents({"old"}, timeout=5.0, poll_interval=0.01)
        == expected
    )


def test_verify_added_torrent_succeeds_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("qbit_cli.client.time.sleep", lambda _: None)
    ticks = iter([0.0, 0.2, 0.5])
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: next(ticks))
    client, _ = _make_client(
        [
            json.dumps(
                [
                    {"hash": "old", "size": 100, "state": "uploading"},
                    {
                        "hash": "new1",
                        "size": 5000,
                        "state": "downloading",
                        "num_seeds": 3,
                    },
                ]
            )
        ]
    )

    probe = client.verify_added_torrent({"old"})
    assert probe.ok is True
    assert probe.hashes == {"new1"}
    assert probe.already_existed is False


def test_verify_added_torrent_existing_hash_not_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("qbit_cli.client.time.sleep", lambda _: None)
    ticks = iter([0.0, 0.2])
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: next(ticks))
    client, recorded = _make_client(
        [
            json.dumps(
                [
                    {
                        "hash": "a" * 40,
                        "infohash_v1": "a" * 40,
                        "size": 1000,
                        "state": "uploading",
                        "progress": 1.0,
                    }
                ]
            )
        ]
    )

    probe = client.verify_added_torrent({"a" * 40}, expected_hash="a" * 40)
    assert probe.ok is True
    assert probe.already_existed is True
    assert probe.hashes == {"a" * 40}
    assert all("/delete" not in item[1] for item in recorded)


def test_verify_added_torrent_appear_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("qbit_cli.client.time.sleep", lambda _: None)
    ticks = iter([0.0, 7.0])
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: next(ticks))
    client, recorded = _make_client([json.dumps([{"hash": "old"}])])

    probe = client.verify_added_torrent({"old"}, appear_timeout=6.0)
    assert probe.ok is False
    assert "failed to appear" in probe.reason
    assert all("/delete" not in item[1] for item in recorded)


def test_verify_added_torrent_meta_timeout_deletes_dead_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("qbit_cli.client.time.sleep", lambda _: None)
    ticks = iter([0.0, 13.0])
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: next(ticks))
    client, recorded = _make_client(
        [
            json.dumps(
                [
                    {"hash": "dead1", "size": 0, "state": "metaDL", "num_seeds": 0},
                ]
            ),
            "",
        ]
    )

    probe = client.verify_added_torrent(set(), meta_timeout=12.0)
    assert probe.ok is False
    assert "No metadata" in probe.reason
    assert recorded[-1][1].endswith("/api/v2/torrents/delete")
    assert b"hashes=dead1" in recorded[-1][2]


@pytest.mark.parametrize(
    ("max_wait", "poll_responses", "expected_polls", "expected_count"),
    [
        (
            4.0,
            [
                {
                    "status": "Running",
                    "results": [
                        {
                            "fileName": f"Item.{i}.mkv",
                            "fileSize": 1024,
                            "nbSeeders": 5,
                            "nbLeechers": 1,
                            "fileUrl": f"magnet:?xt={i}",
                        }
                        for i in range(10)
                    ],
                }
            ]
            + [{"status": "Running", "results": []}] * 19,
            4,
            10,
        ),
        (
            4.0,
            [
                {
                    "status": "Running",
                    "results": [
                        {
                            "fileName": f"Item.{i}.mkv",
                            "fileSize": 1024,
                            "nbSeeders": 5,
                            "nbLeechers": 1,
                            "fileUrl": f"magnet:?xt={i}",
                        }
                    ],
                }
                for i in range(30)
            ],
            8,
            8,
        ),
        (
            0.0,
            [
                {
                    "status": "Running",
                    "results": [
                        {
                            "fileName": "Seed.0.mkv",
                            "fileSize": 1024,
                            "nbSeeders": 5,
                            "nbLeechers": 1,
                            "fileUrl": "magnet:?xt=0",
                        }
                    ],
                }
            ]
            + [{"status": "Running", "results": []}] * 10
            + [
                {
                    "status": "Stopped",
                    "results": [
                        {
                            "fileName": "Seed.1.mkv",
                            "fileSize": 2048,
                            "nbSeeders": 8,
                            "nbLeechers": 2,
                            "fileUrl": "magnet:?xt=1",
                        }
                    ],
                }
            ],
            12,
            2,
        ),
    ],
)
def test_search_torrents_early_stop_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
    max_wait: float,
    poll_responses: list[dict],
    expected_polls: int,
    expected_count: int,
) -> None:
    clock = {"now": 0.0}

    def fake_sleep(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr("qbit_cli.client.time.sleep", fake_sleep)
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: clock["now"])

    responses = [json.dumps({"id": 9})]
    responses.extend(json.dumps(item) for item in poll_responses[:expected_polls])
    responses.extend(["", ""])
    client, recorded = _make_client(responses)

    results = client.search_torrents(
        "dune",
        poll_interval=0.5,
        max_wait=max_wait,
        min_wait=2.0,
        plateau_window=1.0,
    )
    results_calls = [
        item[1] for item in recorded if "/api/v2/search/results" in item[1]
    ]
    assert len(results_calls) == expected_polls
    assert len(results) == expected_count
    assert recorded[-2][1].endswith("/api/v2/search/stop")
    assert recorded[-1][1].endswith("/api/v2/search/delete")


@pytest.mark.parametrize(
    ("code", "reason", "body", "expected"),
    [
        (
            409,
            "Conflict",
            BytesIO(b'{"failure_count":1,"pending_count":0,"success_count":0}'),
            '{"failure_count":1,"pending_count":0,"success_count":0}',
        ),
        (409, "Conflict", BytesIO(b"  Conflict \n"), "Conflict"),
        (409, "Conflict", BytesIO(b""), "HTTP 409: Conflict"),
        (415, "Unsupported Media Type", None, "HTTP 415: Unsupported Media Type"),
    ],
)
def test_read_http_error_body(
    code: int, reason: str, body: BytesIO | None, expected: str
) -> None:
    exc = urllib.error.HTTPError(
        "http://127.0.0.1:8085/api/v2/torrents/add", code, reason, {}, body
    )
    assert _read_http_error_body(exc) == expected


@pytest.mark.parametrize(
    ("response", "expected", "downloader", "expected_calls"),
    [
        (
            json.dumps(
                {
                    "added_torrent_ids": ["2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"],
                    "failure_count": 0,
                    "pending_count": 0,
                    "success_count": 1,
                }
            ),
            json.dumps(
                {
                    "added_torrent_ids": ["2ba288f93fe20b98ca77ebb2aba7a27aeffbfafe"],
                    "failure_count": 0,
                    "pending_count": 0,
                    "success_count": 1,
                }
            ),
            "",
            1,
        ),
        (
            urllib.error.HTTPError(
                "http://127.0.0.1:8085/api/v2/torrents/add",
                409,
                "Conflict",
                {},
                BytesIO(b'{"failure_count":1,"pending_count":0,"success_count":0}'),
            ),
            '{"failure_count":1,"pending_count":0,"success_count":0}',
            "",
            1,
        ),
        (
            urllib.error.HTTPError(
                "http://127.0.0.1:8085/api/v2/torrents/add",
                409,
                "Conflict",
                {},
                BytesIO(b"Conflict"),
            ),
            "Conflict",
            "1337x",
            1,
        ),
        (
            urllib.error.HTTPError(
                "http://127.0.0.1:8085/api/v2/torrents/add",
                415,
                "Unsupported Media Type",
                {},
                None,
            ),
            "HTTP 415: Unsupported Media Type",
            "",
            1,
        ),
    ],
)
def test_add_torrent_v5_json_and_http_errors(
    response: str | Exception, expected: str, downloader: str, expected_calls: int
) -> None:
    client, recorded = _make_client([response])
    assert (
        client.add_torrent(
            "https://example.com/item.torrent",
            "/media/plex/Movies",
            downloader=downloader,
        )
        == expected
    )
    assert len(recorded) == expected_calls


def test_add_torrent_propagates_500() -> None:
    err = urllib.error.HTTPError(
        "http://127.0.0.1:8085/api/v2/torrents/add",
        500,
        "Internal Server Error",
        {},
        None,
    )
    client, _ = _make_client([err])
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        client.add_torrent("https://example.com/item.torrent", "/media/plex/Movies")
    assert exc_info.value.code == 500


@pytest.mark.parametrize(
    ("torrents", "expected_hashes", "expected"),
    [
        (
            [{"hash": "ExistingHash", "infohash_v1": ""}],
            {"existinghash"},
            {"ExistingHash"},
        ),
        (
            [{"hash": "primary", "infohash_v1": "V1Existing"}],
            {"v1existing"},
            {"primary"},
        ),
    ],
)
def test_wait_for_new_torrents_matches_expected_hashes(
    monkeypatch: pytest.MonkeyPatch,
    torrents: list[dict],
    expected_hashes: set[str],
    expected: set[str],
) -> None:
    monkeypatch.setattr("qbit_cli.client.time.sleep", lambda _: None)
    ticks = iter([0.0, 0.1])
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: next(ticks))

    client, _ = _make_client([json.dumps(torrents)])
    assert (
        client.wait_for_new_torrents(
            {"ExistingHash", "primary"},
            timeout=5.0,
            poll_interval=0.01,
            expected_hashes=expected_hashes,
        )
        == expected
    )


def test_get_and_set_preferences() -> None:
    client, requests = _make_client(
        [
            json.dumps({"autorun_enabled": False, "autorun_program": ""}),
            "",
        ]
    )
    prefs = client.get_preferences()
    assert prefs["autorun_enabled"] is False
    client.set_preferences({"autorun_enabled": True, "autorun_program": "qsubs"})
    assert requests[0][1].endswith("/api/v2/app/preferences")
    assert requests[1][1].endswith("/api/v2/app/setPreferences")
    assert b"autorun_enabled" in (requests[1][2] or b"")

    bad_client, _ = _make_client(["[]"])
    with pytest.raises(ValueError, match="app/preferences"):
        bad_client.get_preferences()


@pytest.mark.parametrize(
    ("plugins", "expected_plugins_param", "expected_polls", "expected_names"),
    [
        ("enabled", b"plugins=enabled", 6, ["Valid.mkv"]),
        ("all", b"plugins=all", 6, ["Valid.mkv"]),
    ],
)
def test_search_torrents_filters_plugin_errors_without_early_plateau(
    monkeypatch: pytest.MonkeyPatch,
    plugins: str,
    expected_plugins_param: bytes,
    expected_polls: int,
    expected_names: list[str],
) -> None:
    clock = {"now": 0.0}

    def fake_sleep(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr("qbit_cli.client.time.sleep", fake_sleep)
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: clock["now"])

    error_row = {
        "fileName": "Jackett: api key error!",
        "fileSize": 0,
        "nbSeeders": -1,
        "nbLeechers": 0,
        "fileUrl": "",
        "descrLink": "",
    }
    valid_row = {
        "fileName": "Valid.mkv",
        "fileSize": 1024,
        "nbSeeders": 25,
        "nbLeechers": 1,
        "fileUrl": "magnet:?xt=valid",
        "descrLink": "",
    }
    # Poll 1 (0.5s): only error row arrives -> must NOT trigger plateau at 2.0s.
    # Poll 2-5 (1.0s-2.5s): nothing new.
    # Poll 6 (3.0s): valid row arrives and search stops.
    responses = [
        json.dumps({"id": 11}),
        json.dumps({"status": "Running", "results": [error_row]}),
        json.dumps({"status": "Running", "results": []}),
        json.dumps({"status": "Running", "results": []}),
        json.dumps({"status": "Running", "results": []}),
        json.dumps({"status": "Running", "results": []}),
        json.dumps({"status": "Stopped", "results": [valid_row]}),
        "",
        "",
    ]
    client, recorded = _make_client(responses)
    results = client.search_torrents(
        "test",
        poll_interval=0.5,
        max_wait=10.0,
        min_wait=2.0,
        plateau_window=1.0,
        plugins=plugins,
    )
    assert expected_plugins_param in recorded[0][2]
    results_calls = [
        item[1] for item in recorded if "/api/v2/search/results" in item[1]
    ]
    assert len(results_calls) == expected_polls
    assert "offset=0" in results_calls[0]
    assert "offset=1" in results_calls[1]
    assert "offset=1" in results_calls[5]
    assert [r.file_name for r in results] == expected_names


@pytest.mark.parametrize(
    ("max_wait", "stop_poll_index", "expected_timed_out", "expected_count"),
    [
        # Fast tracker arrives at 0.5s, slow tracker finishes at 6.0s -> default plateau=0.0 waits!
        (10.0, 12, False, 2),
        # Search stays Running past max_wait -> sets last_search_timed_out=True.
        (5.0, None, True, 1),
    ],
)
def test_search_torrents_default_no_premature_plateau(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    max_wait: float,
    stop_poll_index: int | None,
    expected_timed_out: bool,
    expected_count: int,
) -> None:
    clock = {"now": 0.0}

    def fake_sleep(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr("qbit_cli.client.time.sleep", fake_sleep)
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: clock["now"])

    fast_row = {
        "fileName": "Fast.1080p.mkv",
        "fileSize": 1024,
        "nbSeeders": 40,
        "nbLeechers": 2,
        "fileUrl": "magnet:?xt=fast",
        "descrLink": "",
        "engineName": "fastplugin",
    }
    slow_row = {
        "fileName": "Slow.2160p.mkv",
        "fileSize": 4096,
        "nbSeeders": 600,
        "nbLeechers": 10,
        "fileUrl": "magnet:?xt=slow",
        "descrLink": "",
        "engineName": "slowplugin",
    }

    responses = [json.dumps({"id": 77})]
    total_polls = stop_poll_index if stop_poll_index is not None else 20
    for idx in range(1, total_polls + 1):
        if idx == 1:
            responses.append(json.dumps({"status": "Running", "results": [fast_row]}))
        elif stop_poll_index is not None and idx == stop_poll_index:
            responses.append(json.dumps({"status": "Stopped", "results": [slow_row]}))
        else:
            responses.append(json.dumps({"status": "Running", "results": []}))
    responses.extend(["", ""])

    import logging

    monkeypatch.setattr(logging.getLogger("qbit_cli"), "propagate", True)
    client, _recorded = _make_client(responses)
    with caplog.at_level("INFO", logger="qbit_cli.client"):
        results = client.search_torrents(
            "harry potter s01e02",
            poll_interval=0.5,
            max_wait=max_wait,
        )

    assert len(results) == expected_count
    assert client.last_search_timed_out is expected_timed_out
    assert "fastplugin=1" in caplog.text
    if expected_count == 2:
        assert "slowplugin=1" in caplog.text
        assert "reason=stopped" in caplog.text
    else:
        assert "reason=timeout" in caplog.text
