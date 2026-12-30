"""Command-line interface and command dispatchers for qbit."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import urllib.error

from qbit_cli.client import (
    DEFAULT_SEARCH_PLUGINS,
    DEFAULT_SEARCH_TIMEOUT,
    QBitClient,
)
from qbit_cli.display import (
    print_plan_preview,
    print_search_table,
    print_torrents_table,
    print_tv_search_view,
    watch_torrents,
)
from qbit_cli.logging_setup import configure_logging
from qbit_cli.models import (
    PRIORITY_PROFILES,
    AddTorrentResult,
    Destination,
    ProbeResult,
    SearchResult,
    TvPlan,
)
from qbit_cli.scoring import (
    parse_release_traits,
    rank_recommendations,
    resolve_priority,
)
from qbit_cli.tv import (
    build_search_queries,
    build_tv_catalog,
    extract_query_tv_scope,
    filter_results_by_scope,
    parse_selection_input,
    select_auto_tv_plan,
    should_use_tv_mode,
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
logger = logging.getLogger(__name__)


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
        "-S",
        "--season",
        default=None,
        metavar="SPEC",
        help="Target TV season(s): e.g. 1, 1-3, 1,3, or all",
    )
    parser.add_argument(
        "-E",
        "--episode",
        default=None,
        metavar="SPEC",
        help="Target TV episode(s): e.g. 4, 1-3, or 1,3,5",
    )
    parser.add_argument(
        "--episodes",
        action="store_true",
        help="Prefer assembling TV season(s) from individual episodes over packs",
    )
    parser.add_argument(
        "--flat",
        action="store_true",
        help="Show flat search table (disable TV series grouping and Quick Plans)",
    )
    parser.add_argument(
        "--no-watch",
        action="store_true",
        help="Do not open live progress after queuing a torrent",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Also print debug logs to stderr",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        metavar="PATH",
        help="Write diagnostic logs to PATH (default: ~/.config/qbit-cli/qbit.log)",
    )
    return parser


def prompt_destination(
    destinations: dict[str, Destination],
    default_dest: Destination | None = None,
) -> Destination | None:
    """Prompt the user to pick one of the configured destination paths."""
    print("\nDestination:")
    for key, dest in destinations.items():
        print(f"  {key}) {dest.path}")
    valid_keys = " or ".join(destinations.keys())
    if default_dest is not None:
        choice = input(
            f"Choose {valid_keys} (Enter = {default_dest.key}) {default_dest.label}, q to cancel): "
        ).strip()
        if not choice:
            return default_dest
        if choice.lower() in {"q", "quit"}:
            return None
        return resolve_destination(destinations, choice)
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


def _finish_batch_queue(
    client: QBitClient,
    hashes: set[str],
    failures: list[tuple[str, str]],
    total_slots: int,
    dest: Destination,
    watch: bool,
) -> int:
    ok_count = max(0, total_slots - len(failures))
    if hashes:
        print(f"Queued {ok_count}/{total_slots} -> {dest.path}")
    for label, reason in failures:
        print(f"  Failed {label}: {reason}", file=sys.stderr)
    if not hashes:
        return 1
    if watch:
        return run_watch(client, target_hashes=hashes)
    return 0


def queue_plan_with_fallback(
    client: QBitClient,
    plan: TvPlan,
    dest: Destination,
    max_attempts_per_slot: int = 3,
) -> tuple[set[str], list[tuple[str, str]]]:
    """Queue each slot in a TV plan, falling back to alternate candidates on failure."""
    queued_hashes: set[str] = set()
    failures: list[tuple[str, str]] = []
    multi = len(plan.slots) > 1

    for slot in plan.slots:
        attempts = slot.candidates[:max_attempts_per_slot]
        last_reason = "No candidate available"
        succeeded = False
        for idx, candidate in enumerate(attempts, 1):
            if not candidate.download_url:
                last_reason = "Missing download URL"
                continue
            probe = queue_and_verify(client, candidate, dest)
            if probe.ok:
                queued_hashes.update(probe.hashes)
                if multi:
                    status = "Already queued" if probe.already_existed else "Queued"
                    print(
                        f"  [{status}] {slot.label}: {candidate.file_name} "
                        f"({fmt_size(candidate.file_size)})"
                    )
                succeeded = True
                break
            last_reason = probe.reason
            if idx < len(attempts):
                print(
                    f"  [{slot.label}] Skipped: {probe.reason} (trying fallback)",
                    file=sys.stderr,
                )
        if not succeeded:
            failures.append((slot.label, last_reason))

    return queued_hashes, failures


def queue_manual_batch(
    client: QBitClient,
    items: list[SearchResult],
    dest: Destination,
) -> tuple[set[str], list[tuple[str, str]]]:
    """Queue and verify multiple manually selected torrents."""
    queued_hashes: set[str] = set()
    failures: list[tuple[str, str]] = []
    for item in items:
        if not item.download_url:
            failures.append((item.file_name, "Missing download URL"))
            continue
        probe = queue_and_verify(client, item, dest)
        if probe.ok:
            queued_hashes.update(probe.hashes)
            status = "Already queued" if probe.already_existed else "Queued"
            print(f"  [{status}] {item.file_name} ({fmt_size(item.file_size)})")
        else:
            failures.append((item.file_name, probe.reason))
    return queued_hashes, failures


def _search_with_fallbacks(
    client: QBitClient,
    queries: list[str],
    max_wait: float,
    plugins: str,
) -> tuple[list[SearchResult], str]:
    for idx, q in enumerate(queries):
        raw_results = client.search_torrents(q, max_wait=max_wait, plugins=plugins)
        if raw_results:
            return raw_results, q
        folded = fold_diacritics(q)
        if folded != q:
            print(f"No results for '{q}', retrying with '{folded}'...")
            raw_results = client.search_torrents(
                folded, max_wait=max_wait, plugins=plugins
            )
            if raw_results:
                return raw_results, folded
        if idx + 1 < len(queries):
            print(f"No results for '{q}', retrying with '{queries[idx + 1]}'...")
    return [], queries[-1]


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


def _run_tv_interactive(
    client: QBitClient,
    raw_results: list[SearchResult],
    scoped_results: list[SearchResult],
    effective_query: str,
    sort_by: str,
    limit: int,
    mode: str,
    scope,
    destinations: dict[str, Destination],
    watch: bool,
    dest: Destination | None,
    tried_ids: set[int],
) -> int:
    display_pool = [
        r for r in scoped_results if id(r) not in tried_ids
    ] or scoped_results
    catalog = build_tv_catalog(
        display_pool, query=effective_query, priority=mode, scope=scope
    )
    default_tv_dest = dest or infer_auto_destination(
        destinations, effective_query, "S01"
    )
    raw_pool = [r for r in raw_results if id(r) not in tried_ids] or raw_results
    raw_sorted = sort_search_results(
        raw_pool, sort_by, query=effective_query, priority=mode
    )
    raw_ranks, _ = rank_recommendations(
        raw_results, query=effective_query, priority=mode
    )

    raw_view = False
    chosen_dest = dest
    had_failure = bool(tried_ids)

    def _render() -> tuple[list[SearchResult], dict[str, TvPlan]]:
        if raw_view:
            items = print_search_table(
                raw_sorted,
                limit,
                query=effective_query,
                priority=mode,
                rec_ranks=raw_ranks,
            )
            return items, {}
        return print_tv_search_view(
            catalog,
            limit,
            query=effective_query,
            sort_by=sort_by,
            priority=mode,
        )

    shown, plans_by_id = _render()

    while True:
        if raw_view:
            prompt = "Select torrent #(s) (e.g. 1, 1,3, 1-4, r=tv view, Enter=quit): "
        elif plans_by_id:
            prompt = "Select plan or torrent #(s) (e.g. S1, S1E, 1, 1,3, 1-4, r=raw, Enter=quit): "
        else:
            prompt = "Select torrent #(s) (e.g. 1, 1,3, 1-4, r=raw, Enter=quit): "
        try:
            pick = input(prompt).strip()
        except EOFError:
            print("Cancelled.")
            return 1 if had_failure else 0

        action = parse_selection_input(pick, len(shown), set(plans_by_id))
        if action.kind == "quit":
            print("Cancelled.")
            return 1 if had_failure else 0
        if action.kind == "raw":
            raw_view = not raw_view
            shown, plans_by_id = _render()
            continue
        if action.kind == "invalid":
            print("Invalid selection. Try a plan ID, number(s), 'r', or Enter to quit.")
            if not sys.stdin.isatty():
                return 1
            continue

        if action.kind == "plan":
            plan = plans_by_id[action.plan_id]
            if plan.is_multi:
                print_plan_preview(plan, query=effective_query)

            target_dest = chosen_dest
            if target_dest is None:
                target_dest = prompt_destination(
                    destinations, default_dest=default_tv_dest
                )
                if target_dest is None:
                    print("Cancelled.")
                    return 0
                chosen_dest = target_dest
            elif plan.is_multi:
                try:
                    confirm = input("Proceed? [Y/n]: ").strip().lower()
                except EOFError:
                    print("Cancelled.")
                    return 0
                if confirm not in {"", "y", "yes"}:
                    print("Cancelled.")
                    return 0

            hashes, failures = queue_plan_with_fallback(client, plan, target_dest)
            if hashes:
                return _finish_batch_queue(
                    client, hashes, failures, len(plan.slots), target_dest, watch
                )
            had_failure = True
            print(
                "Could not verify any torrent in that plan. Try another selection.",
                file=sys.stderr,
            )
            if not sys.stdin.isatty():
                return 1
            continue

        selected = [shown[i - 1] for i in action.indices]
        valid = [item for item in selected if item.download_url]
        missing_count = len(selected) - len(valid)
        if missing_count:
            print(
                f"Skipped {missing_count} item(s) with no download URL.",
                file=sys.stderr,
            )
        if not valid:
            had_failure = True
            if not sys.stdin.isatty():
                return 1
            continue

        target_dest = chosen_dest
        if target_dest is None:
            target_dest = prompt_destination(destinations, default_dest=default_tv_dest)
            if target_dest is None:
                print("Cancelled.")
                return 0
            chosen_dest = target_dest

        if len(valid) == 1:
            probe = queue_and_verify(client, valid[0], target_dest)
            if probe.ok:
                return _finish_verified_queue(client, probe, target_dest, watch)
            had_failure = True
            print(
                f"{probe.reason}. Try another selection (or Enter to quit).",
                file=sys.stderr,
            )
            if not sys.stdin.isatty():
                return 1
            continue

        hashes, failures = queue_manual_batch(client, valid, target_dest)
        if hashes:
            return _finish_batch_queue(
                client, hashes, failures, len(valid), target_dest, watch
            )
        had_failure = True
        print("All selected torrents failed verification.", file=sys.stderr)
        if not sys.stdin.isatty():
            return 1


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
    *,
    season: str | None = None,
    episode: str | None = None,
    prefer_episodes: bool = False,
    flat: bool = False,
) -> int:
    """Search torrents, run auto-selection or interactive table, verify, and watch."""
    mode = resolve_priority(priority, remux)
    scope = extract_query_tv_scope(
        query,
        season_arg=season,
        episode_arg=episode,
        prefer_episodes=prefer_episodes,
    )
    print(f"Searching for '{query}' (sorted by {sort_by}, profile: {mode})...")
    queries = build_search_queries(query, scope)
    logger.info(
        "run_search query=%r mode=%s scope=%s queries=%s",
        query,
        mode,
        scope,
        queries,
    )
    raw_results, effective_query = _search_with_fallbacks(
        client, queries, max_wait=search_timeout, plugins=plugins
    )
    if not raw_results:
        logger.info("run_search no results for query=%r", query)
        print("No results found.")
        return 0

    if getattr(client, "last_search_timed_out", False) is True:
        engines = sorted({r.engine_name for r in raw_results if r.engine_name})
        source_note = f" from {', '.join(engines)}" if engines else ""
        msg = (
            f"Note: search reached {search_timeout:g}s timeout while some trackers "
            f"were still running ({len(raw_results)} results{source_note}; "
            "use --timeout 0 to wait for all)."
        )
        logger.warning(msg)
        print(msg)

    top_summary = [
        (r.file_name, r.seeders, r.file_size, r.engine_name or "unknown")
        for r in raw_results[:10]
    ]
    logger.debug("run_search raw_count=%d top10=%r", len(raw_results), top_summary)

    use_tv = should_use_tv_mode(raw_results, scope, flat=flat)
    logger.debug("run_search tv_mode=%s flat=%s", use_tv, flat)
    if use_tv:
        scoped_results = raw_results
        if scope.seasons or scope.episodes or scope.all_seasons:
            filtered = filter_results_by_scope(raw_results, scope)
            if filtered:
                scoped_results = filtered
            else:
                print("No results matched requested TV filter; showing all results.")
        logger.debug("run_search scoped_count=%d", len(scoped_results))

        tried_ids: set[int] = set()
        if auto:
            catalog = build_tv_catalog(
                scoped_results, query=effective_query, priority=mode, scope=scope
            )
            auto_plan = select_auto_tv_plan(
                catalog, scope, query=effective_query, priority=mode
            )
            if auto_plan is not None:
                chosen_dest = (
                    dest
                    if dest is not None
                    else infer_auto_destination(destinations, effective_query, "S01")
                )
                if chosen_dest is None:
                    print("No destination configured.", file=sys.stderr)
                    return 1
                print(
                    f"[Auto] Plan {auto_plan.plan_id}: {auto_plan.title} "
                    f"({auto_plan.coverage_label}, {fmt_size(auto_plan.total_size)})"
                )
                hashes, failures = queue_plan_with_fallback(
                    client, auto_plan, chosen_dest
                )
                if hashes:
                    return _finish_batch_queue(
                        client,
                        hashes,
                        failures,
                        len(auto_plan.slots),
                        chosen_dest,
                        watch,
                    )
                for slot in auto_plan.slots:
                    for cand in slot.candidates:
                        tried_ids.add(id(cand))
                print(
                    "Auto-selection could not verify a working torrent.",
                    file=sys.stderr,
                )
                if not sys.stdin.isatty():
                    return 1

        return _run_tv_interactive(
            client=client,
            raw_results=raw_results,
            scoped_results=scoped_results,
            effective_query=effective_query,
            sort_by=sort_by,
            limit=limit,
            mode=mode,
            scope=scope,
            destinations=destinations,
            watch=watch,
            dest=dest,
            tried_ids=tried_ids,
        )

    rec_ranks, candidates = rank_recommendations(
        raw_results, query=effective_query, priority=mode
    )
    tried_ids = set()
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

        if not pick:
            print("Cancelled.")
            return 1 if had_failure else 0

        if "," in pick or "-" in pick:
            action = parse_selection_input(pick, len(shown), set())
            if action.kind != "indices":
                print("Cancelled.")
                return 1 if had_failure else 0
            selected = [shown[i - 1] for i in action.indices]
            if chosen_dest is None:
                chosen_dest = prompt_destination(destinations)
                if chosen_dest is None:
                    print("Invalid destination. Cancelled.")
                    return 0
            hashes, failures = queue_manual_batch(client, selected, chosen_dest)
            if hashes:
                return _finish_batch_queue(
                    client, hashes, failures, len(selected), chosen_dest, watch
                )
            had_failure = True
            if not sys.stdin.isatty():
                return 1
            continue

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
    configure_logging(log_path=args.log_file, verbose=args.verbose)
    logger.info(
        "qbit start list=%s add=%s watch=%s query=%r sort=%s priority=%s "
        "timeout=%s plugins=%s season=%s episode=%s limit=%s flat=%s auto=%s",
        args.list,
        args.add is not None,
        args.watch,
        " ".join(args.query) if args.add is None else "<redacted>",
        args.sort,
        args.priority or ("remux" if args.remux else "quality"),
        args.timeout,
        args.plugins,
        args.season,
        args.episode,
        args.limit,
        args.flat,
        args.auto,
    )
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
        try:
            extract_query_tv_scope(
                query_str,
                season_arg=args.season,
                episode_arg=args.episode,
                prefer_episodes=args.episodes,
            )
        except ValueError as exc:
            print(f"Invalid TV filter: {exc}", file=sys.stderr)
            return 2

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
            season=args.season,
            episode=args.episode,
            prefer_episodes=args.episodes,
            flat=args.flat,
        )
    except (urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
        logger.exception("Command failed talking to %s", base_url)
        print(f"Error connecting to qBittorrent at {base_url}: {exc}", file=sys.stderr)
        return 1
