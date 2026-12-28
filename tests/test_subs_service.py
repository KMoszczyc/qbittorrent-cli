"""Tests for qbit_cli.subs_service."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from qbit_cli import subs_media, subs_service
from qbit_cli.config import SubsConfig
from qbit_cli.models import (
    SubtitleCandidate,
    SubtitleTrack,
    TorrentInfo,
    VideoMediaInfo,
)
from qbit_cli.subs_service import (
    append_hook_log,
    build_hook_command,
    build_sidecar_path,
    ensure_sidecar_readable,
    install_qbit_hook,
    process_videos,
    resolve_torrent_content_path,
    write_sidecar_atomic,
)


class _StubProvider:
    def __init__(
        self,
        name: str,
        cands: dict[str, list[SubtitleCandidate]],
        payloads: dict[str, bytes],
    ) -> None:
        self.name = name
        self._cands = cands
        self._payloads = payloads
        self.search_calls: list[str] = []

    def search(self, video: VideoMediaInfo, language: str) -> list[SubtitleCandidate]:
        self.search_calls.append(language)
        return self._cands.get(language, [])

    def download(self, candidate: SubtitleCandidate, video: VideoMediaInfo) -> bytes:
        return self._payloads[candidate.download_id]


@pytest.mark.parametrize(
    ("video_path", "lang", "hi", "expected"),
    [
        ("/m/Dune.mkv", "en", False, "/m/Dune.en.srt"),
        ("/m/Dune.mkv", "pl", True, "/m/Dune.pl.sdh.srt"),
    ],
)
def test_build_sidecar_path(
    video_path: str, lang: str, hi: bool, expected: str
) -> None:
    assert build_sidecar_path(video_path, lang, hearing_impaired=hi) == expected


def test_resolve_torrent_content_path() -> None:
    t1 = TorrentInfo.from_api(
        {
            "hash": "1",
            "name": "Dune.mkv",
            "save_path": "/media/Movies",
            "content_path": "/media/Movies/Dune.2024/Dune.mkv",
        }
    )
    t2 = TorrentInfo.from_api(
        {"hash": "2", "name": "Dune.mkv", "save_path": "/media/Movies"}
    )
    assert resolve_torrent_content_path(t1) == "/media/Movies/Dune.2024/Dune.mkv"
    assert resolve_torrent_content_path(t2).endswith("Dune.mkv")


def test_write_sidecar_atomic_and_hook_log_rotation(tmp_path: Path) -> None:
    dest = tmp_path / "sub" / "Movie.en.srt"
    write_sidecar_atomic(str(dest), "1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    assert dest.read_text(encoding="utf-8").endswith("Hi\n")

    log_path = tmp_path / "qsubs.log"
    append_hook_log("first message", str(log_path), max_bytes=10)
    append_hook_log("second message", str(log_path), max_bytes=10)
    assert (tmp_path / "qsubs.log.1").is_file()
    assert "second message" in log_path.read_text(encoding="utf-8")


def test_install_qbit_hook_protects_existing_unrelated_command() -> None:
    cmd = build_hook_command("/repo/qsubs.sh")
    assert '--hook "%F"' in cmd

    client = MagicMock()
    client.get_preferences.return_value = {
        "autorun_enabled": True,
        "autorun_program": "/usr/bin/other-script.sh",
    }
    ok, msg = install_qbit_hook(client, "/repo/qsubs.sh", force=False)
    assert ok is False
    assert "other-script.sh" in msg
    client.set_preferences.assert_not_called()

    ok2, msg2 = install_qbit_hook(client, "/repo/qsubs.sh", force=True)
    assert ok2 is True
    assert msg2 == cmd
    client.set_preferences.assert_called_once_with(
        {"autorun_enabled": True, "autorun_program": cmd}
    )


def test_process_videos_downloads_normalizes_warns_and_refreshes_plex(
    tmp_path: Path,
) -> None:
    video = tmp_path / "Dune.2024.1080p.WEB-DL.mkv"
    video.write_bytes(b"fake")

    en_cand = SubtitleCandidate(
        "opensubtitles", "en", "Dune.2024", "en1", match_tier="title"
    )
    pl_cand = SubtitleCandidate(
        "napiprojekt", "pl", "Dune.2024", "pl1", match_tier="hash"
    )
    providers = {
        "opensubtitles": _StubProvider(
            "opensubtitles",
            {"en": [en_cand]},
            {"en1": b"1\n00:00:01,000 --> 00:00:02,000\nHello\n"},
        ),
        "napiprojekt": _StubProvider(
            "napiprojekt",
            {"pl": [pl_cand]},
            {"pl1": "[10][20]Cześć".encode("cp1250")},
        ),
    }
    plex = MagicMock()
    plex.refresh_for_videos.return_value = (2, [])
    cfg = SubsConfig(plex_token="tok", languages=("en", "pl"))

    results, warnings = process_videos(
        [str(video)],
        cfg,
        providers=providers,
        plex_client=plex,
    )
    assert warnings == []
    by_lang = {r.language: r for r in results}
    assert by_lang["en"].status == "downloaded"
    assert "loose match" in by_lang["en"].warning
    assert by_lang["pl"].status == "downloaded"
    assert by_lang["pl"].warning == ""
    assert (tmp_path / "Dune.2024.1080p.WEB-DL.en.srt").is_file()
    pl_text = (tmp_path / "Dune.2024.1080p.WEB-DL.pl.srt").read_text(encoding="utf-8")
    assert "Cześć" in pl_text
    plex.refresh_for_videos.assert_called_once_with([str(video)])


def test_process_videos_dry_run_and_pick_callback_skip(tmp_path: Path) -> None:
    video = tmp_path / "Film.2024.mkv"
    video.write_bytes(b"fake")
    cfg = SubsConfig(languages=("en",))

    dry_results, _ = process_videos([str(video)], cfg, dry_run=True)
    assert [r.status for r in dry_results] == ["dry_run"]

    cand = SubtitleCandidate("subdl", "en", "Film.2024", "1", match_tier="title")
    providers = {"subdl": _StubProvider("subdl", {"en": [cand]}, {})}
    pick_results, _ = process_videos(
        [str(video)],
        cfg,
        providers=providers,
        pick_callback=lambda v, lang, cands: None,
        refresh_plex=False,
    )
    assert pick_results[0].status == "not_found"
    assert pick_results[0].warning == "skipped by user"


class _BytesResp:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> _BytesResp:
        return self

    def __exit__(self, *args) -> None:
        return None


class _FakeOpener:
    def __init__(self, responses: list[bytes | Exception]) -> None:
        self._responses = list(responses)

    def open(self, req, timeout: float = 10.0) -> _BytesResp:
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _BytesResp(item)


@pytest.mark.parametrize(
    ("prefs", "expected_status", "expected_substr"),
    [
        (
            {
                "autorun_enabled": True,
                "autorun_program": 'python3 "/x/qsubs.sh" --hook "%F"',
            },
            "ok",
            "hook active",
        ),
        ({"autorun_enabled": False, "autorun_program": ""}, "ok", "not installed"),
    ],
)
def test_check_qbit_states(
    prefs: dict, expected_status: str, expected_substr: str
) -> None:
    from qbit_cli.subs_service import check_qbit

    client = MagicMock()
    client.get_preferences.return_value = prefs
    res = check_qbit(client)
    assert res.status == expected_status
    assert expected_substr in res.detail

    client.get_preferences.side_effect = OSError("refused")
    assert check_qbit(client).status == "error"


def test_check_ffprobe_ok_and_missing() -> None:
    import subprocess
    from unittest.mock import patch

    from qbit_cli.subs_service import check_ffprobe

    proc = subprocess.CompletedProcess(
        args=["ffprobe"], returncode=0, stdout="ffprobe version 6.1\n", stderr=""
    )
    with patch("subprocess.run", return_value=proc):
        res = check_ffprobe()
    assert res.status == "ok"
    assert "6.1" in res.detail

    with patch("subprocess.run", side_effect=FileNotFoundError):
        assert check_ffprobe().status == "warn"


def test_check_napiprojekt_subdl_opensubtitles_plex(tmp_path: Path) -> None:
    import json
    import urllib.error

    from qbit_cli.subs_service import (
        check_napiprojekt,
        check_opensubtitles,
        check_plex,
        check_subdl,
        run_connectivity_checks,
    )

    assert (
        check_napiprojekt(
            opener=_FakeOpener(
                [b"<result><response_time>0.011 s.</response_time></result>"]
            )
        ).status
        == "ok"
    )
    assert (
        check_napiprojekt(
            opener=_FakeOpener([b"<result><status>0</status></result>"])
        ).status
        == "ok"
    )
    assert check_napiprojekt(opener=_FakeOpener([b"<other/>"])).status == "error"
    assert check_napiprojekt(opener=_FakeOpener([b"<result/>"])).status == "error"

    assert check_subdl(SubsConfig()).status == "skip"
    assert (
        check_subdl(
            SubsConfig(subdl_api_key="k"),
            opener=_FakeOpener(
                [json.dumps({"status": True, "subtitles": []}).encode()]
            ),
        ).status
        == "ok"
    )
    bad_subdl = check_subdl(
        SubsConfig(subdl_api_key="bad"),
        opener=_FakeOpener(
            [json.dumps({"status": False, "error": "Invalid API key"}).encode()]
        ),
    )
    assert bad_subdl.status == "error"
    assert "Invalid API key" in bad_subdl.detail

    assert check_opensubtitles(SubsConfig()).status == "skip"
    os_anon = check_opensubtitles(
        SubsConfig(opensubtitles_api_key="k"),
        opener=_FakeOpener([json.dumps({"data": []}).encode()]),
    )
    assert os_anon.status == "ok"
    assert "anonymous" in os_anon.detail

    os_login = check_opensubtitles(
        SubsConfig(
            opensubtitles_api_key="k",
            opensubtitles_username="u",
            opensubtitles_password="p",
        ),
        opener=_FakeOpener(
            [
                json.dumps({"data": []}).encode(),
                json.dumps(
                    {"token": "jwt-1", "base_url": "api.opensubtitles.com"}
                ).encode(),
            ]
        ),
        token_cache_path=str(tmp_path / "tok.json"),
    )
    assert os_login.status == "ok"
    assert "login valid" in os_login.detail

    import io

    os_err = check_opensubtitles(
        SubsConfig(opensubtitles_api_key="bad"),
        opener=_FakeOpener(
            [urllib.error.HTTPError("https://api", 401, "Unauthorized", {}, None)]
        ),
    )
    assert os_err.status == "error"
    assert "401" in os_err.detail

    os_403 = check_opensubtitles(
        SubsConfig(opensubtitles_api_key="bad33"),
        opener=_FakeOpener(
            [
                urllib.error.HTTPError(
                    "https://api",
                    403,
                    "Forbidden",
                    {},
                    io.BytesIO(b'{"message":"You cannot consume this service"}'),
                )
            ]
        ),
    )
    assert os_403.status == "error"
    assert "403" in os_403.detail
    assert "You cannot consume this service" in os_403.detail

    assert check_plex(SubsConfig()).status == "skip"
    plex = MagicMock()
    plex.get_sections.return_value = [("1", "movie", ["/media/plex/Movies"])]
    assert check_plex(SubsConfig(plex_token="t"), plex_client=plex).status == "ok"
    plex.get_sections.return_value = []
    assert check_plex(SubsConfig(plex_token="t"), plex_client=plex).status == "warn"

    qbit = MagicMock()
    qbit.get_preferences.return_value = {}
    all_checks = run_connectivity_checks(
        SubsConfig(),
        qbit,
        opener=_FakeOpener([b"<result><status>0</status></result>"]),
    )
    assert [c.name for c in all_checks] == [
        "qBittorrent",
        "ffprobe",
        "NapiProjekt",
        "SubDL",
        "OpenSubtitles",
        "Plex",
    ]


@pytest.mark.parametrize(
    ("code", "reason", "body", "expected"),
    [
        (
            403,
            "Forbidden",
            b'{"message":"You cannot consume this service"}',
            "HTTP 403: You cannot consume this service",
        ),
        (400, "Bad Request", b'{"error":"bad key"}', "HTTP 400: bad key"),
        (
            500,
            "Internal Error",
            b"plain failure\nline 2",
            "HTTP 500: plain failure line 2",
        ),
        (401, "Unauthorized", None, "HTTP 401: Unauthorized"),
    ],
)
def test_format_http_error(
    code: int, reason: str, body: bytes | None, expected: str
) -> None:
    import io
    import urllib.error

    from qbit_cli.subs_service import _format_http_error

    fp = io.BytesIO(body) if body is not None else None
    exc = urllib.error.HTTPError("https://example", code, reason, {}, fp)
    assert _format_http_error(exc) == expected


def test_process_videos_falls_back_when_early_hash_provider_download_fails(
    tmp_path: Path,
) -> None:
    import urllib.error

    video = tmp_path / "LOTR.2001.EXTENDED.2160p.BluRay.x265-Tigole.mkv"
    video.write_bytes(b"fake")

    class _FailingProvider:
        name = "opensubtitles"

        def search(
            self, video: VideoMediaInfo, language: str
        ) -> list[SubtitleCandidate]:
            return [
                SubtitleCandidate(
                    "opensubtitles", language, "LOTR.2001", "os1", match_tier="hash"
                )
            ]

        def download(
            self, candidate: SubtitleCandidate, video: VideoMediaInfo
        ) -> bytes:
            raise urllib.error.HTTPError("https://api", 403, "Forbidden", {}, None)

    subdl_cand = SubtitleCandidate(
        "subdl",
        "en",
        "LOTR.2001.EXTENDED.2160p.BluRay-Tigole",
        "sd1",
        match_tier="release",
    )
    providers = {
        "opensubtitles": _FailingProvider(),
        "subdl": _StubProvider(
            "subdl",
            {"en": [subdl_cand]},
            {"sd1": b"1\n00:00:01,000 --> 00:00:02,000\nFallback OK\n"},
        ),
    }
    results, warnings = process_videos(
        [str(video)],
        SubsConfig(languages=("en",)),
        providers=providers,
        refresh_plex=False,
    )
    assert warnings == []
    assert len(results) == 1
    assert results[0].status == "downloaded"
    assert results[0].provider == "subdl"
    assert (tmp_path / "LOTR.2001.EXTENDED.2160p.BluRay.x265-Tigole.en.srt").is_file()


@pytest.mark.parametrize(
    ("mode_arg", "expected_mode"),
    [
        (None, 0o644),
        (0o664, 0o664),
    ],
)
def test_write_sidecar_atomic_sets_mode_before_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode_arg: int | None,
    expected_mode: int,
) -> None:
    dest = tmp_path / "sub" / "Movie.en.srt"
    events: list[tuple[str, object]] = []
    real_chmod = os.chmod
    real_replace = os.replace

    def fake_chmod(path: str | os.PathLike[str], mode: int) -> None:
        events.append(("chmod", mode))
        real_chmod(path, mode)

    def fake_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        events.append(("replace", str(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(subs_service.os, "chmod", fake_chmod)
    monkeypatch.setattr(subs_service.os, "replace", fake_replace)

    content = "1\n00:00:01,000 --> 00:00:02,000\nHi\n"
    if mode_arg is None:
        write_sidecar_atomic(str(dest), content)
    else:
        write_sidecar_atomic(str(dest), content, mode=mode_arg)

    assert dest.read_text(encoding="utf-8") == content
    assert events == [("chmod", expected_mode), ("replace", str(dest))]
    if os.name != "nt":
        assert stat.S_IMODE(dest.stat().st_mode) == expected_mode


@pytest.mark.parametrize(
    ("os_name", "initial_mode", "expected_result", "expected_chmod"),
    [
        ("posix", 0o600, True, 0o644),
        ("posix", 0o620, True, 0o664),
        ("posix", 0o644, False, None),
        ("posix", 0o664, False, None),
        ("nt", 0o600, False, None),
    ],
)
def test_ensure_sidecar_readable(
    monkeypatch: pytest.MonkeyPatch,
    os_name: str,
    initial_mode: int,
    expected_result: bool,
    expected_chmod: int | None,
) -> None:
    calls: list[tuple[str, int | None]] = []

    def fake_stat(path: str) -> SimpleNamespace:
        calls.append(("stat", None))
        return SimpleNamespace(st_mode=stat.S_IFREG | initial_mode)

    def fake_chmod(path: str, mode: int) -> None:
        calls.append(("chmod", mode))

    monkeypatch.setattr(subs_service.os, "stat", fake_stat)
    monkeypatch.setattr(subs_service.os, "chmod", fake_chmod)
    monkeypatch.setattr(subs_service.os, "name", os_name)

    assert ensure_sidecar_readable("/media/plex/Movies/Movie.en.srt") is expected_result
    if os_name == "nt":
        assert calls == []
    elif expected_chmod is None:
        assert calls == [("stat", None)]
    else:
        assert calls == [("stat", None), ("chmod", expected_chmod)]


@pytest.mark.parametrize("fail_on", ["stat", "chmod"])
def test_ensure_sidecar_readable_handles_os_error(
    monkeypatch: pytest.MonkeyPatch,
    fail_on: str,
) -> None:
    def fake_stat(path: str) -> SimpleNamespace:
        if fail_on == "stat":
            raise OSError("permission denied")
        return SimpleNamespace(st_mode=stat.S_IFREG | 0o600)

    def fake_chmod(path: str, mode: int) -> None:
        raise OSError("operation not permitted")

    monkeypatch.setattr(subs_service.os, "stat", fake_stat)
    monkeypatch.setattr(subs_service.os, "chmod", fake_chmod)
    monkeypatch.setattr(subs_service.os, "name", "posix")

    assert ensure_sidecar_readable("/media/plex/Movies/Movie.en.srt") is False


@pytest.mark.parametrize("dry_run", [False, True])
def test_process_videos_repairs_existing_sidecar_permissions_and_refreshes_plex(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dry_run: bool,
) -> None:
    video = tmp_path / "Dune.2024.2160p.BluRay.x265-Tigole.mkv"
    video.write_bytes(b"video")
    sidecar = tmp_path / "Dune.2024.2160p.BluRay.x265-Tigole.en.srt"
    sidecar.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")

    repaired_paths: list[str] = []

    def fake_ensure(path: str) -> bool:
        repaired_paths.append(path)
        return True

    monkeypatch.setattr(subs_service, "ensure_sidecar_readable", fake_ensure)

    provider = MagicMock()
    plex = MagicMock()
    plex.refresh_for_videos.return_value = (1, [])

    results, warnings = process_videos(
        [str(video)],
        SubsConfig(languages=("en",), plex_token="tok"),
        dry_run=dry_run,
        providers={"opensubtitles": provider, "subdl": provider},
        plex_client=plex,
    )

    assert warnings == []
    assert len(results) == 1
    assert results[0].status == "skipped_sidecar"
    provider.search.assert_not_called()
    if dry_run:
        assert repaired_paths == []
        assert results[0].warning == ""
        plex.refresh_for_videos.assert_not_called()
    else:
        assert repaired_paths == [str(sidecar)]
        assert results[0].warning == "fixed permissions"
        plex.refresh_for_videos.assert_called_once_with([str(video)])


@pytest.mark.parametrize(
    ("case", "langs", "expect_probe", "expect_os_hash", "expect_napi_hash"),
    [
        ("all_sidecars", ("en", "pl"), False, False, False),
        ("all_embedded", ("en", "pl"), True, False, False),
        ("en_only_needed", ("en",), True, True, False),
        ("pl_needed", ("pl",), True, True, True),
    ],
)
def test_process_videos_lazy_probe_and_hashing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    langs: tuple[str, ...],
    expect_probe: bool,
    expect_os_hash: bool,
    expect_napi_hash: bool,
) -> None:
    video = tmp_path / "Dune.2024.1080p.WEB-DL.mkv"
    video.write_bytes(b"video-data")
    if case == "all_sidecars":
        (tmp_path / "Dune.2024.1080p.WEB-DL.en.srt").write_text("hi", encoding="utf-8")
        (tmp_path / "Dune.2024.1080p.WEB-DL.pl.srt").write_text("cz", encoding="utf-8")

    probe_calls = 0
    os_hash_calls = 0
    napi_hash_calls = 0

    def fake_probe(
        path: str, ffprobe_bin: str = "ffprobe"
    ) -> tuple[tuple[SubtitleTrack, ...], float]:
        nonlocal probe_calls
        probe_calls += 1
        if case == "all_embedded":
            return (
                SubtitleTrack(codec="subrip", language="en"),
                SubtitleTrack(codec="subrip", language="pl"),
            ), 23.976
        return (), 23.976

    def fake_os_hash(path: str) -> tuple[str, int]:
        nonlocal os_hash_calls
        os_hash_calls += 1
        return "oshash", 10

    def fake_napi_hash(path: str) -> str:
        nonlocal napi_hash_calls
        napi_hash_calls += 1
        return "napihash"

    monkeypatch.setattr(subs_service, "probe_video_subtitles", fake_probe)
    monkeypatch.setattr(subs_media, "compute_opensubtitles_hash", fake_os_hash)
    monkeypatch.setattr(subs_media, "compute_napiprojekt_hash", fake_napi_hash)

    empty_provider = MagicMock()
    empty_provider.search.return_value = []
    process_videos(
        [str(video)],
        SubsConfig(languages=langs),
        providers={"opensubtitles": empty_provider, "napiprojekt": empty_provider},
        refresh_plex=False,
    )

    assert (probe_calls > 0) is expect_probe
    assert (os_hash_calls > 0) is expect_os_hash
    assert (napi_hash_calls > 0) is expect_napi_hash


def test_process_videos_invokes_on_video_done_in_order(tmp_path: Path) -> None:
    v1 = tmp_path / "First.2024.mkv"
    v2 = tmp_path / "Second.2024.mkv"
    v1.write_bytes(b"1")
    v2.write_bytes(b"2")
    events: list[tuple[int, int, str, list[str]]] = []

    def on_done(idx: int, total: int, path: str, res_list: list) -> None:
        events.append((idx, total, path, [r.status for r in res_list]))

    process_videos(
        [str(v1), str(v2)],
        SubsConfig(languages=("en",)),
        dry_run=True,
        on_video_done=on_done,
        refresh_plex=False,
    )
    assert events == [
        (1, 2, str(v1), ["dry_run"]),
        (2, 2, str(v2), ["dry_run"]),
    ]
