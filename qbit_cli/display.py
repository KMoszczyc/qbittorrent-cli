"""Terminal rendering and live ANSI progress view for qbit CLI."""

from __future__ import annotations

import shutil
import sys
import time
from typing import TextIO

from qbit_cli.client import QBitClient
from qbit_cli.models import SearchResult, TorrentInfo
from qbit_cli.utils import (
    fmt_eta,
    fmt_size,
    fmt_speed,
    fmt_timestamp,
    render_progress_bar,
    select_live_torrents,
    truncate,
)


def print_search_table(results: list[SearchResult], limit: int) -> list[SearchResult]:
    """Print a formatted table of search results and return the displayed slice."""
    shown = results[:limit]
    name_w = 64
    print(f"\n{'#':>3}  {'Name':<{name_w}}  {'Size':>9}  {'Seeds':>6}  {'Leeches':>7}")
    print("-" * (3 + 2 + name_w + 2 + 9 + 2 + 6 + 2 + 7))
    for idx, item in enumerate(shown, 1):
        name = truncate(item.file_name, name_w)
        size = fmt_size(item.file_size)
        print(
            f"{idx:>3}  {name:<{name_w}}  {size:>9}  {item.seeders:>6}  {item.leechers:>7}"
        )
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
        f"\n{'#':>3}  {'Name':<{name_w}}  {'Size':>9}  {'State':<11}  "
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
