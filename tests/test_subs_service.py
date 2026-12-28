"""Tests for qbit_cli.subs_service."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from qbit_cli.config import SubsConfig
from qbit_cli.models import SubtitleCandidate, TorrentInfo, VideoMediaInfo
from qbit_cli.subs_service import (
    append_hook_log,
    build_hook_command,
    build_sidecar_path,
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
