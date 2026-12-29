"""Command-line interface and command dispatchers for qbit."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error

from qbit_cli.client import (
    DEFAULT_SEARCH_PLUGINS,
    DEFAULT_SEARCH_TIMEOUT,
    QBitClient,
)
from qbit_cli.display import print_search_table, print_torrents_table, watch_torrents
from qbit_cli.models import (
    PRIORITY_PROFILES,
    AddTorrentResult,
    Destination,
    ProbeResult,
    SearchResult,
)
from qbit_cli.scoring import (
    parse_release_traits,
    rank_recommendations,
    resolve_priority,
)
from qbit_cli.utils import (
    extract_btih,
    filter_torrents_by_query,
    find_torrent_by_hash,
    probe_existing_torrent,
    fmt_size,
    fold_diacritics,
    infer_auto_destination,
    is_torrent_link,
    normalize_torrent_link,
    parse_destinations,
    resolve_destination,
    sort_search_results,
    sort_torrents,
)

DEFAULT_SEARCH_LIMIT = 35
AUTO_MAX_ATTEMPTS = 5


def build_parser() -> argparse.ArgumentParser:
    """Create and configure the argument parser for qbit."""
    parser = argparse.ArgumentParser(
        prog="qbit",
        description="Search torrents via qBittorrent WebUI, track live progress, and list downloads.",
    )
    parser.add_argument(
        "query",
        nargs="*",
        help="Search string (e.g. qbit dune 2024)",
    )
    parser.add_argument(
        "-s",
        "--sort",
        choices=["seeders", "name", "size", "best"],
        default="seeders",
        help="Sort search results by seeders, name, size, or best (default: seeders)",
    )
    parser.add_argument(
        "-A",
        "--auto",
        action="store_true",
        help="Automatically pick, queue, and verify the best torrent candidate",
    )
    parser.add_argument(
        "-p",
        "--priority",
        choices=list(PRIORITY_PROFILES),
        default=None,
        help="Scoring profile: quality (default), remux, fast, or small",
    )
    parser.add_argument(
        "-R",
        "--remux",
        action="store_true",
        help="Shorthand for --priority remux (40-100 GB lossless remuxes)",
    )
    parser.add_argument(
        "--plugins",
        default=DEFAULT_SEARCH_PLUGINS,
        metavar="PLUGINS",
        help=(
            "Search plugins to query: 'enabled' (default, matches WebUI), "
            "'all', or comma-separated plugin names"
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_SEARCH_TIMEOUT,
        metavar="SECONDS",
        help=(
            f"Max search wait in seconds before early cutoff "
            f"(default: {DEFAULT_SEARCH_TIMEOUT:g}, 0 = wait for all trackers)"
        ),
    )
    parser.add_argument(
        "-n",
        "--limit",
        type=int,
        default=None,
        help="Max rows to display (default: 35 for search, unlimited for --list)",
    )
    parser.add_argument(
        "-l",
        "--list",
        action="store_true",
        help="Show torrents in qBittorrent (optionally filtered by query string, e.g. qbit lord -l)",
    )
    parser.add_argument(
        "--filter",
        choices=["completed", "downloading", "all"],
        default="completed",
        help="Torrent filter used with --list (default: completed)",
    )
    parser.add_argument(
        "-w",
        "--watch",
        action="store_true",
        help="Watch currently downloading torrents live without searching",
    )
    parser.add_argument(
        "-a",
        "--add",
        nargs="?",
        const="",
        default=None,
        metavar="URL",
        help="Add a magnet or http(s) torrent URL directly (prompts to paste if omitted)",
    )
    parser.add_argument(
        "-d",
        "--dest",
        default=None,
        metavar="DEST",
        help="Destination key or label (e.g. 1 or Movies) to skip the prompt",
    )
    parser.add_argument(
        "--no-watch",
        action="store_true",
        help="Do not open live progress after queuing a torrent",
    )
    return parser


def prompt_destination(destinations: dict[str, Destination]) -> Destination | None:
    """Prompt the user to pick one of the configured destination paths."""
    print("\nDestination:")
    for key, dest in destinations.items():
        print(f"  {key}) {dest.path}")
    valid_keys = " or ".join(destinations.keys())
    choice = input(f"Choose {valid_keys}: ")
    return resolve_destination(destinations, choice)


def run_list(
    client: QBitClient,
    filter_name: str,
    limit: int | None,
    query: str = "",
) -> int:
    """Fetch and print torrents matching filter_name and optional search query."""
    torrents = filter_torrents_by_query(client.get_torrents(filter_name), query)
    torrents = sort_torrents(torrents)
    if not torrents:
        if query.strip():
            print(
                f"No torrents found matching '{query.strip()}' (filter={filter_name})."
            )
        else:
            print(f"No torrents found (filter={filter_name}).")
        return 0
    print_torrents_table(torrents, limit=limit)
    return 0


def run_watch(client: QBitClient, target_hashes: set[str] | None = None) -> int:
    """Attach to the live progress display for active or target torrents."""
    hashes = target_hashes or set()
    if not hashes:
        torrents = client.get_torrents("all")
        if not any(t.is_downloading for t in torrents):
            print("No active downloads.")
            return 0
    watch_torrents(client, hashes)
    return 0


def queue_and_watch(
    client: QBitClient,
    download_url: str,
    dest: Destination,
    watch: bool,
) -> int:
    """Queue a torrent URL at dest and optionally watch live progress."""
    before_hashes = (
        {t.hash for t in client.get_torrents("all") if t.hash} if watch else set()
    )
    resp = client.add_torrent(download_url, dest.path)
    add_result = AddTorrentResult.from_api(resp)
    btih = extract_btih(download_url)
    if not add_result.ok:
        if add_result.conflict and btih:
            existing = find_torrent_by_hash(client.get_torrents("all"), btih)
            if existing is not None:
                print(f"Already in qBittorrent -> {dest.path}")
                if watch:
                    return run_watch(client, target_hashes={existing.hash})
                return 0
        print(add_result.reason, file=sys.stderr)
        return 1

    print(f"Queued -> {dest.path}")
    if watch:
        expected_hashes = set(add_result.added_hashes) or ({btih} if btih else set())
        new_hashes = (
            client.wait_for_new_torrents(before_hashes, expected_hashes=expected_hashes)
            if expected_hashes
            else client.wait_for_new_torrents(before_hashes)
        )
        return run_watch(client, target_hashes=new_hashes)
    return 0


def queue_and_verify(
    client: QBitClient,
    candidate: SearchResult,
    dest: Destination,
) -> ProbeResult:
    """Queue a search candidate using plugin resolver when needed and verify liveness."""
    before_torrents = client.get_torrents("all")
    before_hashes = {t.hash for t in before_torrents if t.hash}
    downloader = candidate.engine_name if candidate.use_plugin_downloader else ""
    if downloader:
        resp = client.add_torrent(
            candidate.download_url, dest.path, downloader=downloader
        )
    else:
        resp = client.add_torrent(candidate.download_url, dest.path)

    add_result = AddTorrentResult.from_api(resp)
    expected_hash = (
        add_result.added_hashes[0] if add_result.added_hashes else None
    ) or extract_btih(candidate.download_url)

    if not add_result.ok:
        if add_result.conflict:
            existing_probe = probe_existing_torrent(before_torrents, expected_hash)
            if existing_probe is not None:
                return existing_probe
        return ProbeResult(
            ok=False,
            hashes=set(),
            reason=add_result.reason,
        )

    return client.verify_added_torrent(before_hashes, expected_hash=expected_hash)


def _finish_verified_queue(
    client: QBitClient,
    probe: ProbeResult,
    dest: Destination,
    watch: bool,
) -> int:
    if probe.already_existed:
        print(f"Already in qBittorrent -> {dest.path}")
    else:
        print(f"Queued -> {dest.path}")
    if watch:
        return run_watch(client, target_hashes=probe.hashes)
    return 0


def run_add(
    client: QBitClient,
    raw_link: str,
    destinations: dict[str, Destination],
    watch: bool,
    dest: Destination | None = None,
) -> int:
    """Validate a magnet or http(s) torrent URL, pick destination, queue, and watch."""
    if raw_link == "":
        raw_link = input("Paste magnet or torrent URL (Enter to quit): ")
        if not raw_link.strip():
            print("Cancelled.")
            return 0

    link = normalize_torrent_link(raw_link)
    if not is_torrent_link(link):
        print("Invalid link: expected a magnet: or http(s):// URL.", file=sys.stderr)
        return 1

    chosen_dest = dest if dest is not None else prompt_destination(destinations)
    if chosen_dest is None:
        print("Invalid destination. Cancelled.")
        return 0

    return queue_and_watch(client, link, chosen_dest, watch)


def run_auto_selection(
    client: QBitClient,
    candidates: list[SearchResult],
    query: str,
    destinations: dict[str, Destination],
    watch: bool,
    dest: Destination | None = None,
) -> tuple[int | None, set[int]]:
    """Try up to AUTO_MAX_ATTEMPTS top candidates, returning (exit_code_or_None, tried_ids)."""
    tried_ids: set[int] = set()
    attempts = candidates[:AUTO_MAX_ATTEMPTS]
    total = len(attempts)

    for idx, candidate in enumerate(attempts, 1):
        tried_ids.add(id(candidate))
        chosen_dest = (
            dest
            if dest is not None
            else infer_auto_destination(destinations, query, candidate.file_name)
        )
        if chosen_dest is None:
            print("No destination configured.", file=sys.stderr)
            return 1, tried_ids

        tags = parse_release_traits(candidate.file_name, query=query).format_tags()
        print(
            f"[Auto {idx}/{total}] {candidate.file_name} "
            f"({fmt_size(candidate.file_size)}, {candidate.seeders} seeds, {tags})"
        )
        probe = queue_and_verify(client, candidate, chosen_dest)
        if probe.ok:
            return _finish_verified_queue(client, probe, chosen_dest, watch), tried_ids
        print(f"  Skipped: {probe.reason}", file=sys.stderr)

    print("Auto-selection could not verify a working torrent.", file=sys.stderr)
    return None, tried_ids


def run_search(
    client: QBitClient,
    query: str,
    sort_by: str,
    limit: int,
    destinations: dict[str, Destination],
    watch: bool,
    dest: Destination | None = None,
    auto: bool = False,
    remux: bool = False,
    priority: str | None = None,
    search_timeout: float = DEFAULT_SEARCH_TIMEOUT,
    plugins: str = DEFAULT_SEARCH_PLUGINS,
) -> int:
    """Search torrents, run auto-selection or interactive table, verify, and watch."""
    mode = resolve_priority(priority, remux)
    print(f"Searching for '{query}' (sorted by {sort_by}, profile: {mode})...")
    effective_query = query
    raw_results = client.search_torrents(
        query, max_wait=search_timeout, plugins=plugins
    )
    if not raw_results:
        folded_query = fold_diacritics(query)
        if folded_query != query:
            print(f"No results for '{query}', retrying with '{folded_query}'...")
            effective_query = folded_query
            raw_results = client.search_torrents(
                folded_query, max_wait=search_timeout, plugins=plugins
            )
    if not raw_results:
        print("No results found.")
        return 0

    rec_ranks, candidates = rank_recommendations(
        raw_results, query=effective_query, priority=mode
    )
    tried_ids: set[int] = set()
    if auto:
        exit_code, tried_ids = run_auto_selection(
            client=client,
            candidates=candidates,
            query=effective_query,
            destinations=destinations,
            watch=watch,
            dest=dest,
        )
        if exit_code is not None:
            return exit_code
        if not sys.stdin.isatty():
            return 1

    display_pool = [r for r in raw_results if id(r) not in tried_ids] or raw_results
    sorted_results = sort_search_results(
        display_pool, sort_by, query=effective_query, priority=mode
    )
    shown = print_search_table(
        sorted_results,
        limit,
        query=effective_query,
        priority=mode,
        rec_ranks=rec_ranks,
    )

    chosen_dest = dest
    had_failure = bool(tried_ids)
    while True:
        try:
            pick = input("Select torrent # to download (Enter to quit): ").strip()
        except EOFError:
            print("Cancelled.")
            return 1 if had_failure else 0

        if not pick.isdigit() or not (1 <= int(pick) <= len(shown)):
            print("Cancelled.")
            return 1 if had_failure else 0

        chosen = shown[int(pick) - 1]
        if not chosen.download_url:
            print("Selected item has no download URL.", file=sys.stderr)
            had_failure = True
            if not sys.stdin.isatty():
                return 1
            continue

        if chosen_dest is None:
            chosen_dest = prompt_destination(destinations)
            if chosen_dest is None:
                print("Invalid destination. Cancelled.")
                return 0

        probe = queue_and_verify(client, chosen, chosen_dest)
        if probe.ok:
            return _finish_verified_queue(client, probe, chosen_dest, watch)

        had_failure = True
        print(
            f"{probe.reason}. Try another torrent # (or Enter to quit).",
            file=sys.stderr,
        )
        if not sys.stdin.isatty():
            return 1


def main(
    base_url: str,
    raw_destinations: dict[str, tuple[str, str]],
    argv: list[str] | None = None,
) -> int:
    """Parse CLI arguments and dispatch to list, watch, add, or search command."""
    parser = build_parser()
    args = parser.parse_args(argv)
    client = QBitClient(base_url)
    destinations = parse_destinations(raw_destinations)

    dest: Destination | None = None
    if args.dest is not None:
        dest = resolve_destination(destinations, args.dest)
        if dest is None:
            valid = ", ".join(f"{d.key} ({d.label})" for d in destinations.values())
            print(
                f"Unknown destination '{args.dest}'. Valid options: {valid}",
                file=sys.stderr,
            )
            return 2

    try:
        if args.list:
            list_query = " ".join(args.query).strip()
            return run_list(client, args.filter, args.limit, query=list_query)
        if args.add is not None:
            if args.add == "" and len(args.query) == 1:
                raw_link = args.query[0]
            elif args.query:
                print("Unexpected positional arguments with --add.", file=sys.stderr)
                return 2
            else:
                raw_link = args.add
            return run_add(
                client=client,
                raw_link=raw_link,
                destinations=destinations,
                watch=not args.no_watch,
                dest=dest,
            )
        if args.watch and not args.query:
            return run_watch(client)
        if not args.query:
            parser.print_help()
            return 2

        if len(args.query) == 1 and is_torrent_link(args.query[0]):
            return run_add(
                client=client,
                raw_link=args.query[0],
                destinations=destinations,
                watch=not args.no_watch,
                dest=dest,
            )

        query_str = " ".join(args.query)
        limit = DEFAULT_SEARCH_LIMIT if args.limit is None else args.limit
        return run_search(
            client=client,
            query=query_str,
            sort_by=args.sort,
            limit=limit,
            destinations=destinations,
            watch=not args.no_watch,
            dest=dest,
            auto=args.auto,
            remux=args.remux,
            priority=args.priority,
            search_timeout=args.timeout,
            plugins=args.plugins,
        )
    except (urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error connecting to qBittorrent at {base_url}: {exc}", file=sys.stderr)
        return 1
