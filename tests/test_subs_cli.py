"""Tests for qbit_cli.subs_cli."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import patch

import pytest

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


@pytest.mark.parametrize(
    ("warning", "expected"),
    [
        ("", "(sidecar exists)"),
        ("fixed permissions", "(sidecar exists, fixed permissions)"),
    ],
)
def test_print_results_summary_skipped_sidecar_warning(
    warning: str, expected: str
) -> None:
    buf = io.StringIO()
    print_results_summary(
        [
            SubtitleDownloadResult(
                "/m/A.mkv",
                "en",
                "skipped_sidecar",
                warning=warning,
            )
        ],
        [],
        file=buf,
    )
    assert expected in buf.getvalue()


@pytest.mark.parametrize(
    ("prefix", "expected_line"),
    [
        ("", "  SKIP A.mkv [en] (sidecar exists)"),
        ("[1/3] ", "  [1/3] SKIP A.mkv [en] (sidecar exists)"),
    ],
)
def test_print_results_summary_prefix(prefix: str, expected_line: str) -> None:
    buf = io.StringIO()
    print_results_summary(
        [SubtitleDownloadResult("/m/A.mkv", "en", "skipped_sidecar")],
        [],
        file=buf,
        prefix=prefix,
    )
    assert buf.getvalue().strip("\n") == expected_line


def test_main_streams_multi_video_progress_without_duplication(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    v1 = tmp_path / "First.2024.mkv"
    v2 = tmp_path / "Second.2024.mkv"
    v1.write_bytes(b"1")
    v2.write_bytes(b"2")
    rc = main(
        "http://127.0.0.1:8085",
        _DESTS,
        [str(v1), str(v2), "--dry-run", "--no-plex"],
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert out.count("[1/2] WOULD DOWNLOAD First.2024.mkv [en]") == 1
    assert out.count("[1/2] WOULD DOWNLOAD First.2024.mkv [pl]") == 1
    assert out.count("[2/2] WOULD DOWNLOAD Second.2024.mkv [en]") == 1
    assert out.count("[2/2] WOULD DOWNLOAD Second.2024.mkv [pl]") == 1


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


def test_print_check_results_and_run_test_exit_codes() -> None:
    from qbit_cli.config import SubsConfig
    from qbit_cli.models import CheckResult
    from qbit_cli.subs_cli import print_check_results, run_test

    buf = io.StringIO()
    print_check_results(
        [
            CheckResult("qBittorrent", "ok", "reachable"),
            CheckResult("SubDL", "skip", "not configured"),
            CheckResult("ffprobe", "warn", "missing"),
            CheckResult("Plex", "error", "401"),
        ],
        file=buf,
    )
    text = buf.getvalue()
    assert "OK" in text
    assert "SKIP" in text
    assert "WARN" in text
    assert "FAIL" in text

    with patch(
        "qbit_cli.subs_cli.run_connectivity_checks",
        return_value=[CheckResult("qBittorrent", "ok", "ok")],
    ):
        assert run_test(object(), SubsConfig()) == 0  # type: ignore[arg-type]

    with patch(
        "qbit_cli.subs_cli.run_connectivity_checks",
        return_value=[CheckResult("Plex", "error", "down")],
    ):
        assert run_test(object(), SubsConfig()) == 1  # type: ignore[arg-type]


def test_main_test_subcommand_and_setup_auto_test(tmp_path: Path, monkeypatch) -> None:
    with patch("qbit_cli.subs_cli.run_test", return_value=0) as mock_test:
        assert main("http://127.0.0.1:8085", _DESTS, ["test"]) == 0
        mock_test.assert_called_once()

    with patch("qbit_cli.subs_cli.run_test", return_value=0) as mock_test2:
        assert main("http://127.0.0.1:8085", _DESTS, ["--test"]) == 0
        mock_test2.assert_called_once()

    cfg_path = str(tmp_path / "config.json")
    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr("getpass.getpass", lambda _: "")
    with patch("qbit_cli.subs_cli.run_test", return_value=0) as mock_auto:
        assert (
            main(
                "http://127.0.0.1:8085",
                _DESTS,
                ["--setup", "--config", cfg_path],
            )
            == 0
        )
        mock_auto.assert_called_once()

    with patch("qbit_cli.subs_cli.run_test", return_value=0) as mock_skip:
        assert (
            main(
                "http://127.0.0.1:8085",
                _DESTS,
                ["--setup", "--no-test", "--config", cfg_path],
            )
            == 0
        )
        mock_skip.assert_not_called()
