"""Tests for qbit_cli.subs_cli."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import patch

from qbit_cli.models import SubtitleCandidate, SubtitleDownloadResult, TorrentInfo
from qbit_cli.subs_cli import (
    build_subs_parser,
    main,
    print_results_summary,
    prompt_pick_candidate,
    prompt_pick_torrents,
    run_hook,
)
from qbit_cli.subs_media import parse_video_metadata
from qbit_cli.utils import parse_destinations

_DESTS = {"1": ("Movies", "/media/plex/Movies"), "2": ("Series", "/media/plex/Series")}


def test_build_subs_parser_flags() -> None:
    parser = build_subs_parser()
    args = parser.parse_args(
        ["dune", "-l", "pl", "-f", "-i", "--dry-run", "--no-plex", "--all"]
    )
    assert args.targets == ["dune"]
    assert args.lang == "pl"
    assert args.force is True
    assert args.pick is True
    assert args.dry_run is True
    assert args.no_plex is True
    assert args.all is True


def test_prompt_pick_torrents_and_candidate(monkeypatch) -> None:
    torrents = [
        TorrentInfo.from_api({"hash": "1", "name": "Movie A"}),
        TorrentInfo.from_api({"hash": "2", "name": "Movie B"}),
    ]
    monkeypatch.setattr("builtins.input", lambda _: "2")
    assert prompt_pick_torrents(torrents) == [torrents[1]]

    monkeypatch.setattr("builtins.input", lambda _: "all")
    assert prompt_pick_torrents(torrents) == torrents

    video = parse_video_metadata("/m/Movie.2024.mkv", probe=False, compute_hashes=False)
    cands = [
        SubtitleCandidate("subdl", "en", "Movie.2024.WEB-DL", "1", score=600),
        SubtitleCandidate("subdl", "en", "Movie.2024.BluRay", "2", score=500),
    ]
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert prompt_pick_candidate(video, "en", cands) == cands[0]
    monkeypatch.setattr("builtins.input", lambda _: "s")
    assert prompt_pick_candidate(video, "en", cands) is None


def test_print_results_summary_outputs_all_statuses() -> None:
    buf = io.StringIO()
    results = [
        SubtitleDownloadResult(
            "/m/A.mkv",
            "en",
            "downloaded",
            "subdl",
            match_tier="release",
            warning="check",
        ),
        SubtitleDownloadResult("/m/A.mkv", "pl", "skipped_sidecar"),
        SubtitleDownloadResult("/m/B.mkv", "en", "skipped_embedded"),
        SubtitleDownloadResult("/m/C.mkv", "pl", "dry_run"),
        SubtitleDownloadResult("/m/D.mkv", "en", "not_found"),
        SubtitleDownloadResult("/m/E.mkv", "pl", "error", error="boom"),
    ]
    print_results_summary(results, ["plex down"], file=buf)
    text = buf.getvalue()
    assert "OK" in text
    assert "WARN: check" in text
    assert "sidecar exists" in text
    assert "safe embedded text" in text
    assert "WOULD DOWNLOAD" in text
    assert "MISS" in text
    assert "ERR" in text
    assert "WARN plex down" in text


def test_run_hook_skips_outside_destinations(tmp_path: Path) -> None:
    from qbit_cli.config import SubsConfig

    log_file = tmp_path / "qsubs.log"
    cfg = SubsConfig(log_path=str(log_file))
    rc = run_hook("/home/user/ubuntu.iso", parse_destinations(_DESTS), cfg)
    assert rc == 0
    assert "outside media destinations" in log_file.read_text(encoding="utf-8")


def test_main_local_path_dry_run_and_install_hook(tmp_path: Path) -> None:
    movie = tmp_path / "Dune.2024.mkv"
    movie.write_bytes(b"v")
    rc = main("http://127.0.0.1:8085", _DESTS, [str(movie), "--dry-run", "--no-plex"])
    assert rc == 0

    with patch("qbit_cli.subs_cli.install_qbit_hook", return_value=(True, "cmd")):
        assert main("http://127.0.0.1:8085", _DESTS, ["--install-hook"]) == 0
