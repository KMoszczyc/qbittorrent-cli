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
        json.dumps([{"status": "Running", "total": 1}]),
        json.dumps([{"status": "Stopped", "total": 1}]),
        json.dumps(
            {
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
                ]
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
    urls = [item[1] for item in recorded]
    assert "limit=500" in urls[3]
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
    ("max_wait", "statuses", "expected_status_polls"),
    [
        (
            4.0,
            [{"status": "Running", "total": 10}] * 20,
            4,
        ),
        (
            4.0,
            [{"status": "Running", "total": i + 1} for i in range(30)],
            8,
        ),
        (
            0.0,
            [{"status": "Running", "total": 5}] * 11
            + [{"status": "Stopped", "total": 5}],
            12,
        ),
    ],
)
def test_search_torrents_early_stop_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
    max_wait: float,
    statuses: list[dict],
    expected_status_polls: int,
) -> None:
    clock = {"now": 0.0}

    def fake_sleep(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr("qbit_cli.client.time.sleep", fake_sleep)
    monkeypatch.setattr("qbit_cli.client.time.monotonic", lambda: clock["now"])

    responses = [json.dumps({"id": 9})]
    responses.extend(json.dumps([item]) for item in statuses[:expected_status_polls])
    responses.extend([json.dumps({"results": []}), "", ""])
    client, recorded = _make_client(responses)

    client.search_torrents(
        "dune",
        poll_interval=0.5,
        max_wait=max_wait,
        min_wait=2.0,
        plateau_window=1.0,
    )
    status_calls = [item[1] for item in recorded if "/api/v2/search/status" in item[1]]
    assert len(status_calls) == expected_status_polls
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
