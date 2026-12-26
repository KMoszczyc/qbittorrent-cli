"""Terminal rendering and live ANSI progress view for qbit CLI."""

from __future__ import annotations

import shutil
import sys
import time
from typing import TextIO

from qbit_cli.client import QBitClient
from qbit_cli.models import SearchResult, TorrentInfo
from qbit_cli.scoring import parse_release_traits, rank_recommendations
from qbit_cli.utils import (
    fmt_eta,
    fmt_size,
    fmt_speed,
    fmt_timestamp,
    fmt_upload_date,
    render_progress_bar,
    select_live_torrents,
    truncate,
)

NARROW_TERM_THRESHOLD = 100


def partition_search_results(
    results: list[SearchResult],
    limit: int,
    ranks: dict[SearchResult, int],
) -> tuple[list[SearchResult], list[SearchResult]]:
    """Split results into (pinned_recommendations, remaining_results) up to limit.

    Hides 0-seeder rows when any seeded result exists.
    """
    if limit <= 0 or not results:
        return [], []
    seeded = [r for r in results if r.seeders > 0]
    pool = seeded if seeded else list(results)
    pool_set = set(pool)

    ordered_recs = [
        item
        for item, _ in sorted(ranks.items(), key=lambda kv: kv[1])
        if item in pool_set
    ]
    pinned: list[SearchResult] = []
    pinned_set: set[SearchResult] = set()
    for item in ordered_recs:
        if item in pinned_set:
            continue
        pinned.append(item)
        pinned_set.add(item)
        if len(pinned) >= limit:
            break

    remaining_limit = max(0, limit - len(pinned))
    others: list[SearchResult] = []
    for item in pool:
        if len(others) >= remaining_limit:
            break
        if item in pinned_set:
            continue
        others.append(item)
    return pinned, others


def select_shown_results(
    results: list[SearchResult],
    limit: int,
    ranks: dict[SearchResult, int],
) -> list[SearchResult]:
    """Select up to limit results with top recommendations pinned first."""
    pinned, others = partition_search_results(results, limit, ranks)
    return pinned + others


def print_search_table(
    results: list[SearchResult],
    limit: int,
    *,
    query: str = "",
    remux: bool = False,
    priority: str | None = None,
    rec_ranks: dict[SearchResult, int] | None = None,
    term_width: int | None = None,
) -> list[SearchResult]:
    """Print search results with pinned top recommendations separated from the rest."""
    ranks = (
        rec_ranks
        if rec_ranks is not None
        else rank_recommendations(results, query=query, remux=remux, priority=priority)[
            0
        ]
    )
    pinned, others = partition_search_results(results, limit, ranks)
    shown = pinned + others
    split_idx = len(pinned)
    width = (
        shutil.get_terminal_size((120, 24)).columns
        if term_width is None
        else term_width
    )

    if width < NARROW_TERM_THRESHOLD:
        sep_w = min(max(width, 40), NARROW_TERM_THRESHOLD - 1)
        print(f"\nResults (compact view, {len(shown)} shown):")
        print("-" * sep_w)
        for idx, item in enumerate(shown, 1):
            rank = ranks.get(item)
            rec_part = f" ★ {rank}" if rank else ""
            traits = parse_release_traits(item.file_name, query=query)
            size = fmt_size(item.file_size)
            uploaded = fmt_upload_date(item.pub_date)
            tags = traits.format_tags()
            print(f"{idx:>2}.{rec_part} {item.file_name}")
            print(
                f"    {size} | {item.seeders}▲ {item.leechers}▼ | {uploaded} | {tags}"
            )
            if idx == split_idx and others:
                print("-" * sep_w)
        print()
        return shown

    tags_w = 28
    name_w = max(27, min(70, width - 73))
    line_w = 3 + 2 + 5 + 2 + name_w + 2 + tags_w + 2 + 9 + 2 + 6 + 2 + 10
    print(
        f"\n{'ID':>3}  {'Rec':<5}  {'Name':<{name_w}}  {'Tags':<{tags_w}}  "
        f"{'Size':>9}  {'Seeds':>6}  {'Uploaded':>10}"
    )
    print("-" * line_w)
    for idx, item in enumerate(shown, 1):
        rank = ranks.get(item)
        rec = f"★ {rank}" if rank else ""
        name = truncate(item.file_name, name_w)
        tags = truncate(
            parse_release_traits(item.file_name, query=query).format_tags(), tags_w
        )
        size = fmt_size(item.file_size)
        uploaded = fmt_upload_date(item.pub_date)
        print(
            f"{idx:>3}  {rec:<5}  {name:<{name_w}}  {tags:<{tags_w}}  "
            f"{size:>9}  {item.seeders:>6}  {uploaded:>10}"
        )
        if idx == split_idx and others:
            print("-" * line_w)
    print()
    return shown


def print_torrents_table(
    torrents: list[TorrentInfo], limit: int | None = None
) -> list[TorrentInfo]:
    """Print a formatted table of torrents and return the displayed slice."""
    shown = torrents[:limit] if limit is not None else torrents
    name_w = 48
    path_w = 24
    print(
        f"\n{'ID':>3}  {'Name':<{name_w}}  {'Size':>9}  {'State':<11}  "
        f"{'Ratio':>5}  {'Completed':<16}  {'Save Path':<{path_w}}"
    )
    total_w = 3 + 2 + name_w + 2 + 9 + 2 + 11 + 2 + 5 + 2 + 16 + 2 + path_w
    print("-" * total_w)
    for idx, item in enumerate(shown, 1):
        name = truncate(item.name, name_w)
        size = fmt_size(item.size)
        state = truncate(item.state, 11)
        completed_col = (
            fmt_timestamp(item.completion_on)
            if item.completion_on > 0
            else f"{item.progress * 100:.1f}%"
        )
        save_path = truncate(item.save_path or "-", path_w)
        print(
            f"{idx:>3}  {name:<{name_w}}  {size:>9}  {state:<11}  "
            f"{item.ratio:>5.2f}  {completed_col:<16}  {save_path:<{path_w}}"
        )
    print(f"\nTotal: {len(shown)} torrent(s)\n")
    return shown


def format_live_frame(
    torrents: list[TorrentInfo],
    target_hashes: set[str],
    term_width: int = 80,
) -> str:
    """Build the rendered text frame for the live download progress monitor."""
    safe_width = max(40, term_width)
    lines = [
        "Live Download Progress (Ctrl+C to detach; downloads continue in qBittorrent)",
        "-" * min(safe_width, 78),
    ]
    if not torrents:
        lines.append("No active downloads.")
        return "\n".join(lines)

    for torrent in torrents:
        marker = "* " if torrent.hash in target_hashes else "  "
        name_line = f"{marker}{truncate(torrent.name, safe_width - len(marker))}"
        bar_width = 24 if safe_width >= 76 else 14
        bar = render_progress_bar(torrent.progress, width=bar_width)
        pct = min(100.0, max(0.0, torrent.progress * 100.0))
        downloaded = fmt_size(torrent.downloaded)
        total = fmt_size(torrent.size)
        speed = fmt_speed(torrent.dlspeed)
        eta = fmt_eta(torrent.eta)
        details = (
            f"  {bar} {pct:5.1f}% | {downloaded}/{total} | "
            f"{speed} | ETA {eta} | {torrent.state}"
        )
        lines.append(name_line)
        lines.append(truncate(details, safe_width))
    return "\n".join(lines)


def should_stop_watching(
    all_torrents: list[TorrentInfo], target_hashes: set[str]
) -> bool:
    """Return True when watched target torrents (or all active downloads) have finished."""
    if target_hashes:
        targets = [t for t in all_torrents if t.hash in target_hashes]
        return not targets or all(t.is_completed for t in targets)
    return not any(t.is_downloading for t in all_torrents)


def watch_torrents(
    client: QBitClient,
    target_hashes: set[str],
    poll_interval: float = 1.0,
    stream: TextIO | None = None,
    is_tty: bool | None = None,
) -> None:
    """Poll qBittorrent and redraw live progress until completion or Ctrl+C."""
    out = stream if stream is not None else sys.stdout
    tty = out.isatty() if is_tty is None else is_tty

    if tty:
        out.write("\033[?25l")
        out.flush()

    try:
        while True:
            all_torrents = client.get_torrents("all")
            live = select_live_torrents(all_torrents, target_hashes)
            term_width = shutil.get_terminal_size((80, 24)).columns
            frame = format_live_frame(live, target_hashes, term_width=term_width)

            if tty:
                out.write("\033[2J\033[H")
            out.write(frame + "\n")
            out.flush()

            if should_stop_watching(all_torrents, target_hashes):
                msg = (
                    "\nDownload complete!"
                    if target_hashes
                    else "\nAll active downloads finished."
                )
                out.write(msg + "\n")
                out.flush()
                return

            time.sleep(poll_interval)
    except KeyboardInterrupt:
        out.write("\nDetached. Downloads continue in qBittorrent.\n")
        out.flush()
    finally:
        if tty:
            out.write("\033[?25h")
            out.flush()
