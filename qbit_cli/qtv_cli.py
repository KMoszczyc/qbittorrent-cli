"""Thin CLI entrypoint for qtv — single-season TV and anime auto-tracker."""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from collections.abc import Mapping, Sequence

from qbit_cli.client import DEFAULT_SEARCH_PLUGINS, DEFAULT_SEARCH_TIMEOUT, QBitClient
from qbit_cli.config import default_qtv_log_path, default_tracked_path
from qbit_cli.display import NARROW_TERM_THRESHOLD, watch_torrents
from qbit_cli.logging_setup import configure_logging
from qbit_cli.models import (
    ANIME_DUB_PATIENCE_SECONDS,
    LIVE_4K_PATIENCE_SECONDS,
    PRIORITY_PROFILES,
    Destination,
    EpisodeSchedule,
    ShowCandidate,
    TrackedSeason,
)
from qbit_cli.qtv_providers import (
    AniListProvider,
    TvMazeProvider,
    UnscheduledProvider,
    is_confident_top_match,
    pick_default_season,
    search_all_providers,
)
from qbit_cli.qtv_service import calibrate_show_4k, sync_tracked_seasons
from qbit_cli.qtv_state import (
    build_season_save_path,
    install_user_cron,
    load_tracked_seasons,
    next_track_id,
    save_tracked_seasons,
    uninstall_user_cron,
)
from qbit_cli.tv import extract_query_tv_scope
from qbit_cli.utils import parse_destinations, resolve_destination


def build_qtv_parser() -> argparse.ArgumentParser:
    """Build the argument parser for the mobile-friendly qtv CLI."""
    parser = argparse.ArgumentParser(
        prog="qtv",
        description="Auto-track single TV or anime seasons via cron with smart 4K/dub waiting.",
    )
    parser.add_argument(
        "args",
        nargs="*",
        help="Empty for status, 'sync', 'rm <id|name>', or '<show> [s2]' to track.",
    )
    parser.add_argument(
        "-S",
        "--season",
        default=None,
        help="Single season number to track (auto-picks airing/latest when omitted).",
    )
    parser.add_argument(
        "-p",
        "--priority",
        choices=list(PRIORITY_PROFILES),
        default="quality",
        help="Scoring profile (default: quality).",
    )
    parser.add_argument(
        "--res",
        choices=["2160p", "1080p"],
        default=None,
        help="Override auto-calibrated resolution expectation (2160p or 1080p).",
    )
    parser.add_argument(
        "--dub",
        action="store_true",
        help="For anime, wait strictly for Dual-Audio/English Dub releases.",
    )
    parser.add_argument(
        "-i",
        "--pick",
        action="store_true",
        help="Always prompt to pick from matching shows.",
    )
    parser.add_argument(
        "-w",
        "--watch",
        action="store_true",
        help="Open live progress monitor if initial sync queues torrents.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Include archived [Done] seasons older than 7 days.",
    )
    parser.add_argument(
        "--plugins",
        default=DEFAULT_SEARCH_PLUGINS,
        help="Search plugins to query (default: enabled).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_SEARCH_TIMEOUT,
        help=f"Max search wait in seconds (default: {DEFAULT_SEARCH_TIMEOUT:g}).",
    )
    parser.add_argument(
        "--cron",
        action="store_true",
        help="Quiet cron mode (exits in <20ms with zero network calls when idle).",
    )
    parser.add_argument(
        "--install-cron",
        action="store_true",
        help="Install the 15-minute qtv cron job in the current user's crontab.",
    )
    parser.add_argument(
        "--uninstall-cron",
        action="store_true",
        help="Remove the managed qtv cron job from the current user's crontab.",
    )
    parser.add_argument(
        "--tracked-file",
        default=None,
        help=f"Override tracked state file path (default: {default_tracked_path()}).",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help=f"Override log file path (default: {default_qtv_log_path()}).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print debug logs to stderr.",
    )
    return parser


def _resolve_series_destination(
    destinations: Mapping[str, Destination],
) -> Destination | None:
    for label in ("series", "tv", "shows"):
        match = resolve_destination(dict(destinations), label)
        if match is not None:
            return match
    return next(iter(destinations.values()), None)


def _season_mode_label(season: TrackedSeason) -> str:
    if season.status == "completed":
        return "[Done]"
    if season.is_anime:
        return "Anime+Dub" if season.dub_only else "Anime"
    if season.res_override:
        return "4K" if season.res_override == "2160p" else "1080p"
    if season.expects_4k is True:
        return "4K"
    if season.expects_4k is False:
        return "1080p"
    return "Auto-4K"


def _season_status_detail(season: TrackedSeason, now: float) -> str:
    if season.status == "completed":
        return "Finished"
    waiting = [
        ep
        for ep in sorted(season.episodes.values(), key=lambda e: e.episode)
        if ep.state == "waiting_quality"
    ]
    if waiting:
        ep = waiting[0]
        if season.is_anime and season.dub_only:
            return f"E{ep.episode:02d}: waiting Dub (--dub)"
        if ep.first_fallback_seen_at is not None:
            patience = (
                ANIME_DUB_PATIENCE_SECONDS
                if season.is_anime
                else LIVE_4K_PATIENCE_SECONDS
            )
            left_h = max(0.0, (ep.first_fallback_seen_at + patience - now) / 3600.0)
            target = "Dub" if season.is_anime else "4K"
            return f"E{ep.episode:02d}: waiting {target} ({left_h:.1f}h left)"
        return f"E{ep.episode:02d}: waiting quality"

    nxt = season.next_upcoming_episode(now)
    if nxt is None:
        return "Idle"
    if nxt.state == "searching":
        return f"E{nxt.episode:02d}: searching"
    if nxt.airdate:
        return f"Next: E{nxt.episode:02d} {nxt.airdate}"
    return f"Next: E{nxt.episode:02d} TBA"


def format_tracked_status(
    seasons: Sequence[TrackedSeason],
    now: float,
    *,
    show_all: bool = False,
    term_cols: int | None = None,
) -> str:
    """Render tracked seasons as a responsive wide table or compact 2-line mobile list."""
    visible = [s for s in seasons if show_all or s.is_visible_by_default(now)]
    if not visible:
        return "No tracked seasons. Add one with: qtv <show> [s2]"

    cols = (
        term_cols
        if term_cols is not None
        else shutil.get_terminal_size((100, 24)).columns
    )
    lines: list[str] = []
    if cols < NARROW_TERM_THRESHOLD:
        for s in visible:
            done, total = s.progress_counts()
            mode = _season_mode_label(s)
            detail = _season_status_detail(s, now)
            lines.append(f"[#{s.track_id}] {s.title} S{s.season:02d}  ({mode})")
            lines.append(f"    {done}/{total} eps | {detail}")
        return "\n".join(lines)

    header = f"{'ID':>4}  {'Show':<34}  {'Mode':<10}  {'Eps':>7}  {'Status'}"
    lines.append(header)
    lines.append("-" * max(len(header), 76))
    for s in visible:
        done, total = s.progress_counts()
        name = f"{s.title} S{s.season:02d}"
        if len(name) > 34:
            name = f"{name[:31]}..."
        mode = _season_mode_label(s)
        detail = _season_status_detail(s, now)
        lines.append(
            f"{s.track_id:>4}  {name:<34}  {mode:<10}  {done:>3}/{total:<3}  {detail}"
        )
    return "\n".join(lines)


def choose_show_candidate(
    candidates: Sequence[ShowCandidate],
    *,
    force_pick: bool = False,
) -> ShowCandidate | None:
    """Auto-pick a clear top match or show a compact 1-5 interactive picker."""
    if not candidates:
        return None
    if not force_pick and is_confident_top_match(candidates):
        return candidates[0]
    if not sys.stdin.isatty():
        return candidates[0]

    shown = list(candidates[:5])
    print("Multiple matches found:")
    for idx, cand in enumerate(shown, 1):
        year = f" ({cand.year})" if cand.year else ""
        meta = cand.network or cand.provider
        print(f"  {idx}. {cand.title}{year} [{meta}]")
    while True:
        try:
            raw = input(f"Pick show [1-{len(shown)}, q to cancel] (1): ").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        if not raw:
            return shown[0]
        if raw.lower() in {"q", "quit"}:
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(shown):
            return shown[int(raw) - 1]
        print(f"Enter a number from 1 to {len(shown)} or q.")


def _parse_single_season_from_args(
    words: Sequence[str], season_flag: str | None
) -> tuple[str, int | None, str | None]:
    raw_query = " ".join(words).strip()
    scope = extract_query_tv_scope(raw_query, season_arg=season_flag)
    if scope.all_seasons or (scope.seasons is not None and len(scope.seasons) > 1):
        return "", None, "qtv tracks one season per entry (e.g. 'qtv show s2')."
    explicit_season = scope.seasons[0] if scope.seasons else None

    if season_flag is None and explicit_season is not None:
        cleaned_tokens = [
            w
            for w in words
            if not w.lower().startswith(f"s{explicit_season}")
            and w.lower() not in {f"s{explicit_season:02d}", f"season{explicit_season}"}
        ]
        cleaned_query = " ".join(cleaned_tokens).strip() or raw_query
    else:
        cleaned_query = raw_query
    return cleaned_query, explicit_season, None


def run_remove(tracked_path: str, target: str) -> int:
    """Remove a tracked season by numeric ID or case-insensitive title match."""
    seasons = load_tracked_seasons(tracked_path)
    if not seasons:
        print("No tracked seasons.")
        return 1

    cleaned = target.strip()
    if cleaned.isdigit():
        tid = int(cleaned)
        remaining = [s for s in seasons if s.track_id != tid]
        removed = [s for s in seasons if s.track_id == tid]
    else:
        needle = cleaned.lower()
        removed = [s for s in seasons if needle in s.title.lower()]
        if len(removed) > 1:
            print(
                f"Ambiguous match for '{cleaned}' ({len(removed)} entries). Use numeric ID:",
                file=sys.stderr,
            )
            for s in removed:
                print(f"  [#{s.track_id}] {s.title} S{s.season:02d}", file=sys.stderr)
            return 1
        remaining = [s for s in seasons if needle not in s.title.lower()]

    if not removed:
        print(f"No tracked season matching '{cleaned}'.", file=sys.stderr)
        return 1

    save_tracked_seasons(tracked_path, remaining)
    for s in removed:
        print(f"Removed [#{s.track_id}] {s.title} S{s.season:02d}")
    return 0


def run_track_add(
    client: QBitClient,
    series_dest: Destination,
    tracked_path: str,
    words: Sequence[str],
    args: argparse.Namespace,
    *,
    now: float | None = None,
    tvmaze: TvMazeProvider | None = None,
    anilist: AniListProvider | None = None,
) -> int:
    """Search providers, save a single tracked season, and run immediate catch-up sync."""
    current_now = time.time() if now is None else now
    query, explicit_season, err = _parse_single_season_from_args(words, args.season)
    if err:
        print(err, file=sys.stderr)
        return 2
    if not query:
        print("Please provide a show name.", file=sys.stderr)
        return 2

    tv_client = tvmaze or TvMazeProvider()
    al_client = anilist or AniListProvider()
    unscheduled = UnscheduledProvider()

    try:
        candidates = search_all_providers(query, tvmaze=tv_client, anilist=al_client)
    except RuntimeError as exc:
        print(f"Schedule lookup failed: {exc}", file=sys.stderr)
        return 1

    if not candidates:
        candidates = [unscheduled.create_candidate(query, season=explicit_season or 1)]
        print(
            f"No TVmaze/AniList entry found for '{query}'; using daily unscheduled polling."
        )

    chosen = choose_show_candidate(candidates, force_pick=args.pick)
    if chosen is None:
        print("Cancelled.")
        return 0

    provider_ended = False
    schedule: list[EpisodeSchedule] = []
    if chosen.provider == "tvmaze":
        all_eps, show_ended, _ = tv_client.fetch_all_episodes(chosen.provider_id)
        target_season = (
            explicit_season
            if explicit_season is not None
            else pick_default_season(all_eps, current_now)
        )
        higher_aired = any(
            ep.season > target_season
            and ep.airstamp is not None
            and ep.airstamp <= current_now
            for ep in all_eps
        )
        schedule = sorted(
            (ep for ep in all_eps if ep.season == target_season),
            key=lambda ep: ep.episode,
        )
        provider_ended = show_ended or higher_aired
    elif chosen.provider == "anilist":
        target_season = (
            explicit_season if explicit_season is not None else chosen.default_season
        )
        schedule, provider_ended, _ = al_client.fetch_season_schedule(
            chosen.provider_id, target_season, now=current_now
        )
    else:
        target_season = explicit_season if explicit_season is not None else 1
        schedule, provider_ended, _ = unscheduled.fetch_season_schedule(
            chosen.provider_id, target_season
        )

    seasons = load_tracked_seasons(tracked_path)
    existing = next(
        (
            s
            for s in seasons
            if (
                s.provider == chosen.provider
                and s.provider_id == chosen.provider_id
                and s.season == target_season
            )
            or (s.title.lower() == chosen.title.lower() and s.season == target_season)
        ),
        None,
    )

    if existing is not None:
        existing.priority = args.priority
        if args.res is not None:
            existing.res_override = args.res
        if args.dub:
            existing.dub_only = True
        existing.status = "active"
        existing.completed_at = None
        existing.merge_schedule(
            schedule, provider_ended=provider_ended, now=current_now
        )
        tracked = existing
        print(f"Updated [#{tracked.track_id}] {tracked.title} S{tracked.season:02d}")
    else:
        save_path = build_season_save_path(
            series_dest.path, chosen.title, target_season
        )
        tracked = TrackedSeason(
            track_id=next_track_id(seasons),
            title=chosen.title,
            season=target_season,
            provider=chosen.provider,
            provider_id=chosen.provider_id,
            save_path=save_path,
            aliases=chosen.aliases,
            is_anime=chosen.is_anime,
            res_override=args.res,
            dub_only=bool(args.dub),
            priority=args.priority,
            status="active",
            created_at=current_now,
            last_schedule_sync_at=0.0,
            provider_ended=provider_ended,
        )
        tracked.merge_schedule(schedule, provider_ended=provider_ended, now=current_now)
        if chosen.provider == "unscheduled" and 1 in tracked.episodes:
            tracked.episodes[1].state = "searching"
        if not tracked.is_anime and tracked.res_override is None:
            tracked.expects_4k = calibrate_show_4k(
                client,
                tracked.title,
                tracked.aliases,
                tracked.season,
                tracked.episodes,
                current_now,
                plugins=args.plugins,
            )
        seasons.append(tracked)
        print(
            f"Tracking [#{tracked.track_id}] {tracked.title} S{tracked.season:02d} "
            f"({_season_mode_label(tracked)}) -> {tracked.save_path}"
        )

    save_tracked_seasons(tracked_path, seasons)
    report = sync_tracked_seasons(
        client,
        tracked_path,
        series_dest,
        now=current_now,
        only_id=tracked.track_id,
        max_wait=args.timeout,
        plugins=args.plugins,
        tvmaze=tv_client,
        anilist=al_client,
    )
    _print_sync_report(report)
    if args.watch and report.queued_hashes:
        watch_torrents(client, report.queued_hashes)
    return 0


def _print_sync_report(report) -> None:
    for item in report.queued_items:
        print(f"  [Queued] {item}")
    for item in report.waiting_items:
        print(f"  [Wait]   {item}")
    for err in report.errors:
        print(f"  [Error]  {err}", file=sys.stderr)


def main(
    qbit_url: str,
    raw_destinations: Mapping[str, tuple[str, str]],
    argv: Sequence[str] | None = None,
    *,
    script_path: str = "qtv.sh",
) -> int:
    """Parse arguments and dispatch qtv commands."""
    parser = build_qtv_parser()
    args = parser.parse_args(argv)
    tracked_path = args.tracked_file or default_tracked_path()
    log_path = args.log_file or default_qtv_log_path()
    configure_logging(log_path, verbose=args.verbose)

    if args.install_cron:
        ok, msg = install_user_cron(script_path)
        if not ok:
            print(msg, file=sys.stderr)
            return 1
        print(f"Installed qtv cron job:\n{msg}")
        return 0

    if args.uninstall_cron:
        ok, msg = uninstall_user_cron()
        if not ok:
            print(msg, file=sys.stderr)
            return 1
        print(msg)
        return 0

    destinations = parse_destinations(dict(raw_destinations))
    series_dest = _resolve_series_destination(destinations)
    if series_dest is None:
        print("No destination configured.", file=sys.stderr)
        return 1

    client = QBitClient(qbit_url)

    if args.cron:
        sync_tracked_seasons(
            client,
            tracked_path,
            series_dest,
            max_wait=args.timeout,
            plugins=args.plugins,
        )
        return 0

    if not args.args:
        seasons = load_tracked_seasons(tracked_path)
        print(format_tracked_status(seasons, time.time(), show_all=args.all))
        return 0

    first = args.args[0].lower()
    if first == "sync" and len(args.args) == 1:
        report = sync_tracked_seasons(
            client,
            tracked_path,
            series_dest,
            max_wait=args.timeout,
            plugins=args.plugins,
        )
        if report.locked:
            print("Another qtv sync is already running.")
            return 0
        if report.idle:
            print("Everything is up to date.")
            return 0
        _print_sync_report(report)
        if args.watch and report.queued_hashes:
            watch_torrents(client, report.queued_hashes)
        return 0

    if first in {"rm", "remove"}:
        if len(args.args) < 2:
            print("Usage: qtv rm <id|name>", file=sys.stderr)
            return 2
        return run_remove(tracked_path, " ".join(args.args[1:]))

    return run_track_add(client, series_dest, tracked_path, args.args, args)
