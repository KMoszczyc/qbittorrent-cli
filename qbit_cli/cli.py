"""Command-line interface and command dispatchers for qbit."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error

from qbit_cli.client import QBitClient
from qbit_cli.display import print_search_table, print_torrents_table, watch_torrents
from qbit_cli.models import Destination
from qbit_cli.utils import (
    is_torrent_link,
    normalize_torrent_link,
    parse_destinations,
    resolve_destination,
    sort_search_results,
    sort_torrents,
)

DEFAULT_SEARCH_LIMIT = 20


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
        choices=["seeders", "name", "size"],
        default="seeders",
        help="Sort search results by seeders, name, or size (default: seeders)",
    )
    parser.add_argument(
        "-n",
        "--limit",
        type=int,
        default=None,
        help="Max rows to display (default: 20 for search, unlimited for --list)",
    )
    parser.add_argument(
        "-l",
        "--list",
        action="store_true",
        help="Show downloaded torrents in qBittorrent",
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


def run_list(client: QBitClient, filter_name: str, limit: int | None) -> int:
    """Fetch and print torrents matching filter_name."""
    torrents = sort_torrents(client.get_torrents(filter_name))
    if not torrents:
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
    if resp.strip().upper() != "OK.":
        print(f"qBittorrent response: {resp}", file=sys.stderr)
        return 1

    print(f"Queued -> {dest.path}")
    if watch:
        new_hashes = client.wait_for_new_torrents(before_hashes)
        return run_watch(client, target_hashes=new_hashes)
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


def run_search(
    client: QBitClient,
    query: str,
    sort_by: str,
    limit: int,
    destinations: dict[str, Destination],
    watch: bool,
    dest: Destination | None = None,
) -> int:
    """Search torrents, prompt selection/destination, queue download, and watch."""
    print(f"Searching for '{query}' (sorted by {sort_by})...")
    raw_results = client.search_torrents(query)
    if not raw_results:
        print("No results found.")
        return 0

    sorted_results = sort_search_results(raw_results, sort_by)
    shown = print_search_table(sorted_results, limit)

    pick = input("Select torrent # to download (Enter to quit): ").strip()
    if not pick.isdigit() or not (1 <= int(pick) <= len(shown)):
        print("Cancelled.")
        return 0

    chosen = shown[int(pick) - 1]
    if not chosen.download_url:
        print("Selected item has no download URL.", file=sys.stderr)
        return 1

    chosen_dest = dest if dest is not None else prompt_destination(destinations)
    if chosen_dest is None:
        print("Invalid destination. Cancelled.")
        return 0

    return queue_and_watch(client, chosen.download_url, chosen_dest, watch)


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
            return run_list(client, args.filter, args.limit)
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
        )
    except (urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error connecting to qBittorrent at {base_url}: {exc}", file=sys.stderr)
        return 1
