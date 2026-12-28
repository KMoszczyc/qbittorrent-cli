"""Command-line interface for qsubs (subtitle downloader & Plex refresh)."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import urllib.error

from qbit_cli.client import QBitClient
from qbit_cli.config import (
    DEFAULT_PLEX_URL,
    SubsConfig,
    default_config_path,
    load_config,
    parse_languages,
    save_config,
)
from qbit_cli.models import (
    CheckResult,
    Destination,
    SubtitleCandidate,
    SubtitleDownloadResult,
    TorrentInfo,
    VideoMediaInfo,
)
from qbit_cli.subs_media import discover_video_files, is_within_destinations
from qbit_cli.subs_service import (
    append_hook_log,
    build_hook_command,
    install_qbit_hook,
    process_videos,
    resolve_torrent_content_path,
    run_connectivity_checks,
)
from qbit_cli.utils import filter_torrents_by_query, parse_destinations, sort_torrents


def build_subs_parser() -> argparse.ArgumentParser:
    """Build the argparse parser for the qsubs CLI."""
    parser = argparse.ArgumentParser(
        prog="qsubs",
        description="Download sync-matched EN/PL SRT subtitles and refresh Plex.",
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="Torrent search query words or local video file/folder path(s).",
    )
    parser.add_argument(
        "-l",
        "--lang",
        default=None,
        help="Comma-separated language codes (overrides config, e.g. en,pl).",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Re-download even if a sidecar or safe embedded text subtitle exists.",
    )
    parser.add_argument(
        "-i",
        "--pick",
        action="store_true",
        help="Interactively choose from ranked subtitle candidates.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Process all matching completed torrents without prompting.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect media and report what would be downloaded without downloading.",
    )
    parser.add_argument(
        "--no-plex",
        action="store_true",
        help="Skip triggering a Plex scan/metadata refresh.",
    )
    parser.add_argument(
        "--hook",
        metavar="PATH",
        default=None,
        help="Run in qBittorrent completion-hook mode for content path PATH.",
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help="Run interactive setup to save API keys and Plex token.",
    )
    parser.add_argument(
        "--install-hook",
        action="store_true",
        help="Configure qBittorrent autorun_program via WebUI API.",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Test connectivity to qBittorrent, ffprobe, subtitle APIs, and Plex.",
    )
    parser.add_argument(
        "--no-test",
        action="store_true",
        help="Skip automatic API checks after --setup.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help=f"Override config file path (default: {default_config_path()}).",
    )
    return parser


def _prompt_with_default(label: str, current: str, *, secret: bool = False) -> str:
    if secret:
        hint = " (configured, Enter to keep)" if current else " (Enter to skip)"
        val = getpass.getpass(f"{label}{hint}: ").strip()
    else:
        hint = f" [{current}]" if current else " (Enter to skip)"
        val = input(f"{label}{hint}: ").strip()
    return val if val else current


def print_check_results(checks: list[CheckResult], *, file=None) -> None:
    """Print formatted connectivity check outcomes."""
    stream = sys.stdout if file is None else file
    labels = {
        "ok": "OK  ",
        "skip": "SKIP",
        "warn": "WARN",
        "error": "FAIL",
    }
    for item in checks:
        label = labels.get(item.status, item.status.upper())
        detail = f" — {item.detail}" if item.detail else ""
        print(f"  {label}  {item.name}{detail}", file=stream)


def run_test(client: QBitClient, config: SubsConfig) -> int:
    """Run zero-quota connectivity checks against all qsubs integrations."""
    print("Testing qsubs integrations...")
    checks = run_connectivity_checks(config, client)
    print_check_results(checks)
    return 1 if any(c.status == "error" for c in checks) else 0


def run_setup(
    config_path: str | None = None,
    script_path: str = "qsubs.sh",
    *,
    client: QBitClient | None = None,
    auto_test: bool = True,
) -> int:
    """Interactively collect provider API keys and Plex credentials."""
    existing = load_config(config_path)
    print("qsubs setup — credentials are saved with mode 600 on Linux.\n")
    os_key = _prompt_with_default(
        "OpenSubtitles.com API key",
        existing.opensubtitles_api_key,
        secret=True,
    )
    os_user = _prompt_with_default(
        "OpenSubtitles.com username",
        existing.opensubtitles_username,
    )
    os_pass = _prompt_with_default(
        "OpenSubtitles.com password",
        existing.opensubtitles_password,
        secret=True,
    )
    subdl_key = _prompt_with_default(
        "SubDL API key",
        existing.subdl_api_key,
        secret=True,
    )
    plex_url = _prompt_with_default(
        "Plex URL",
        existing.plex_url or DEFAULT_PLEX_URL,
    )
    plex_token = _prompt_with_default(
        "Plex X-Plex-Token",
        existing.plex_token,
        secret=True,
    )
    langs_raw = _prompt_with_default(
        "Languages (comma-separated)",
        ",".join(existing.languages),
    )

    updated = SubsConfig(
        opensubtitles_api_key=os_key,
        opensubtitles_username=os_user,
        opensubtitles_password=os_pass,
        subdl_api_key=subdl_key,
        plex_url=plex_url.rstrip("/") or DEFAULT_PLEX_URL,
        plex_token=plex_token,
        languages=parse_languages(langs_raw),
        log_path=existing.log_path,
    )
    saved = save_config(updated, config_path)
    print(f"\nSaved config to {saved}")
    print(f"Manual qBittorrent hook command:\n  {build_hook_command(script_path)}")
    print("Or run: qsubs --install-hook")
    if auto_test and client is not None:
        print()
        return run_test(client, updated)
    return 0


def run_install_hook(
    client: QBitClient,
    script_path: str,
    *,
    force: bool = False,
) -> int:
    """Install qsubs --hook into qBittorrent's autorun preferences."""
    ok, msg = install_qbit_hook(client, script_path, force=force)
    if not ok:
        print(msg, file=sys.stderr)
        return 1
    print(f"Installed qBittorrent completion hook:\n  {msg}")
    return 0


def prompt_pick_torrents(torrents: list[TorrentInfo]) -> list[TorrentInfo]:
    """Prompt the user to select one or more torrents (or 'all') by number."""
    for idx, torrent in enumerate(torrents, start=1):
        print(f"  {idx:>2}. {torrent.name}")
    while True:
        raw = (
            input("Select torrent number(s) (e.g. 1, 1,3, or 'all', 'q' to quit): ")
            .strip()
            .lower()
        )
        if raw in {"q", "quit", "exit", ""}:
            return []
        if raw == "all":
            return torrents
        chosen: list[TorrentInfo] = []
        valid = True
        for part in raw.replace(" ", "").split(","):
            if not part.isdigit():
                valid = False
                break
            num = int(part)
            if not (1 <= num <= len(torrents)):
                valid = False
                break
            item = torrents[num - 1]
            if item not in chosen:
                chosen.append(item)
        if valid and chosen:
            return chosen
        print("Invalid selection. Enter numbers, 'all', or 'q'.")


def prompt_pick_candidate(
    video: VideoMediaInfo,
    language: str,
    candidates: list[SubtitleCandidate],
) -> SubtitleCandidate | None:
    """Prompt the user to pick one subtitle candidate from a ranked list."""
    name = os.path.basename(video.path)
    print(f"\nSubtitles for {name} [{language}]:")
    shown = candidates[:15]
    for idx, cand in enumerate(shown, start=1):
        flags = " [SDH]" if cand.hearing_impaired else ""
        if cand.is_season_pack:
            flags += " [PACK]"
        print(
            f"  {idx:>2}. [{cand.provider}:{cand.match_tier} score={cand.score}] "
            f"{cand.release_name}{flags}"
        )
    while True:
        raw = input("Pick candidate # (Enter for 1, 's' to skip): ").strip().lower()
        if raw == "":
            return shown[0]
        if raw in {"s", "skip", "q"}:
            return None
        if raw.isdigit():
            num = int(raw)
            if 1 <= num <= len(shown):
                return shown[num - 1]
        print("Invalid choice. Enter a number, press Enter for 1, or 's' to skip.")


def print_results_summary(
    results: list[SubtitleDownloadResult],
    warnings: list[str],
    *,
    file=None,
    prefix: str = "",
) -> None:
    """Print a concise per-video summary of subtitle outcomes and warnings."""
    stream = sys.stdout if file is None else file
    for res in results:
        name = os.path.basename(res.video_path)
        if res.status == "downloaded":
            tag = " [SDH]" if res.hearing_impaired else ""
            tier = f" ({res.match_tier})" if res.match_tier else ""
            print(
                f"  {prefix}OK   {name} [{res.language}]{tag} <- {res.provider}{tier}",
                file=stream,
            )
            if res.warning:
                print(f"       WARN: {res.warning}", file=stream)
        elif res.status == "skipped_sidecar":
            detail = (
                f"sidecar exists, {res.warning}" if res.warning else "sidecar exists"
            )
            print(f"  {prefix}SKIP {name} [{res.language}] ({detail})", file=stream)
        elif res.status == "skipped_embedded":
            print(
                f"  {prefix}SKIP {name} [{res.language}] (safe embedded text)",
                file=stream,
            )
        elif res.status == "dry_run":
            print(
                f"  {prefix}WOULD DOWNLOAD {name} [{res.language}]",
                file=stream,
            )
        elif res.status == "not_found":
            extra = f" ({res.warning})" if res.warning else ""
            print(f"  {prefix}MISS {name} [{res.language}]{extra}", file=stream)
        elif res.status == "error":
            print(
                f"  {prefix}ERR  {name} [{res.language}]: {res.error}",
                file=stream,
            )
    for warn in warnings:
        print(f"  WARN {warn}", file=stream)


def run_hook(
    content_path: str,
    destinations: dict[str, Destination],
    config: SubsConfig,
    *,
    languages: tuple[str, ...] | None = None,
    force: bool = False,
    refresh_plex: bool = True,
) -> int:
    """Handle qBittorrent on-completion hook invocation silently with logging."""
    log_path = config.log_path or None
    if not is_within_destinations(content_path, destinations):
        append_hook_log(
            f"SKIP outside media destinations: {content_path}",
            log_path=log_path,
        )
        return 0
    videos = discover_video_files(content_path)
    if not videos:
        append_hook_log(f"SKIP no video files found: {content_path}", log_path=log_path)
        return 0

    append_hook_log(
        f"START {content_path} ({len(videos)} video(s))",
        log_path=log_path,
    )
    results, warnings = process_videos(
        videos,
        config,
        languages=languages,
        force=force,
        refresh_plex=refresh_plex,
    )
    for res in results:
        append_hook_log(
            f"{res.status.upper()} {os.path.basename(res.video_path)} "
            f"[{res.language}] {res.provider} {res.match_tier} "
            f"{res.warning or res.error}".strip(),
            log_path=log_path,
        )
    for warn in warnings:
        append_hook_log(f"WARN {warn}", log_path=log_path)
    return 0


def resolve_cli_video_paths(
    targets: list[str],
    client: QBitClient,
    *,
    process_all: bool,
) -> list[str]:
    """Resolve CLI targets as direct local paths or completed qBittorrent torrents."""
    if targets and all(os.path.exists(t) for t in targets):
        videos: list[str] = []
        for target in targets:
            for video in discover_video_files(target):
                if video not in videos:
                    videos.append(video)
        return videos

    query = " ".join(targets).strip()
    torrents = sort_torrents(
        filter_torrents_by_query(client.get_torrents("completed"), query)
    )
    if not torrents:
        if query:
            print(f"No completed torrents found matching '{query}'.")
        else:
            print("No completed torrents found.")
        return []

    if process_all or (query and len(torrents) == 1):
        selected = torrents
    else:
        selected = prompt_pick_torrents(torrents)

    videos = []
    for torrent in selected:
        content_path = resolve_torrent_content_path(torrent)
        for video in discover_video_files(content_path):
            if video not in videos:
                videos.append(video)
    return videos


def main(
    base_url: str,
    raw_destinations: dict[str, tuple[str, str]],
    argv: list[str] | None = None,
    *,
    script_path: str | None = None,
) -> int:
    """Parse qsubs CLI arguments and dispatch to setup, hook, or manual download."""
    parser = build_subs_parser()
    args = parser.parse_args(argv)
    resolved_script = script_path or os.path.join(
        os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "qsubs.sh"
    )
    config = load_config(args.config)
    destinations = parse_destinations(raw_destinations)
    languages = parse_languages(args.lang) if args.lang else config.languages
    client = QBitClient(base_url)

    try:
        if args.setup:
            return run_setup(
                config_path=args.config,
                script_path=resolved_script,
                client=client,
                auto_test=not args.no_test,
            )
        if args.install_hook:
            return run_install_hook(client, resolved_script, force=args.force)
        if args.test or (args.targets == ["test"] and not os.path.exists("test")):
            return run_test(client, config)
        if args.hook is not None:
            return run_hook(
                args.hook,
                destinations,
                config,
                languages=languages,
                force=args.force,
                refresh_plex=not args.no_plex,
            )

        video_paths = resolve_cli_video_paths(
            args.targets,
            client,
            process_all=args.all,
        )
        if not video_paths:
            return 0

        pick_cb = prompt_pick_candidate if args.pick else None

        def _on_video_done(
            idx: int,
            total: int,
            _video_path: str,
            video_results: list[SubtitleDownloadResult],
        ) -> None:
            prefix = f"[{idx}/{total}] " if total > 1 else ""
            print_results_summary(
                video_results,
                [],
                file=sys.stdout,
                prefix=prefix,
            )
            sys.stdout.flush()

        results, warnings = process_videos(
            video_paths,
            config,
            languages=languages,
            force=args.force,
            dry_run=args.dry_run,
            pick_callback=pick_cb,
            on_video_done=_on_video_done,
            refresh_plex=not args.no_plex,
        )
        print_results_summary([], warnings)
        has_error = any(r.status == "error" for r in results)
        return 1 if has_error else 0
    except (urllib.error.URLError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
