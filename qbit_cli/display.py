"""Terminal rendering and live ANSI progress view for qbit CLI."""

from __future__ import annotations

import logging
import shutil
import sys
import time
from typing import TextIO

from qbit_cli.client import QBitClient
from qbit_cli.models import SearchResult, TorrentInfo, TvCatalog, TvPlan
from qbit_cli.scoring import (
    parse_release_traits,
    rank_recommendations,
    score_search_result,
)
from qbit_cli.tv import parse_tv_info
from qbit_cli.utils import (
    fmt_eta,
    fmt_size,
    fmt_speed,
    fmt_timestamp,
    fmt_upload_date,
    render_progress_bar,
    select_live_torrents,
    sort_search_results,
    truncate,
)

logger = logging.getLogger(__name__)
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


def _filter_seeded(items: list[SearchResult]) -> list[SearchResult]:
    seeded = [r for r in items if r.seeders > 0]
    return seeded if seeded else list(items)


def _print_tv_rows(
    rows: list[tuple[str, SearchResult]],
    start_id: int,
    col_header: str,
    query: str,
    width: int,
) -> list[SearchResult]:
    shown: list[SearchResult] = []
    if not rows:
        return shown
    if width < NARROW_TERM_THRESHOLD:
        sep_w = min(max(width, 40), NARROW_TERM_THRESHOLD - 1)
        print("-" * sep_w)
        for offset, (badge, item) in enumerate(rows):
            idx = start_id + offset
            badge_part = f" {badge}" if badge else ""
            tags = parse_release_traits(item.file_name, query=query).format_tags()
            print(f"{idx:>2}.{badge_part} {item.file_name}")
            print(
                f"    {fmt_size(item.file_size)} | {item.seeders}▲ {item.leechers}▼ | "
                f"{fmt_upload_date(item.pub_date)} | {tags}"
            )
            shown.append(item)
        return shown

    tags_w = 24
    badge_w = 7
    name_w = max(24, min(64, width - 71))
    line_w = 3 + 2 + badge_w + 2 + name_w + 2 + tags_w + 2 + 9 + 2 + 6 + 2 + 10
    print(
        f"{'ID':>3}  {col_header:<{badge_w}}  {'Name':<{name_w}}  {'Tags':<{tags_w}}  "
        f"{'Size':>9}  {'Seeds':>6}  {'Uploaded':>10}"
    )
    print("-" * line_w)
    for offset, (badge, item) in enumerate(rows):
        idx = start_id + offset
        name = truncate(item.file_name, name_w)
        tags = truncate(
            parse_release_traits(item.file_name, query=query).format_tags(), tags_w
        )
        print(
            f"{idx:>3}  {badge:<{badge_w}}  {name:<{name_w}}  {tags:<{tags_w}}  "
            f"{fmt_size(item.file_size):>9}  {item.seeders:>6}  "
            f"{fmt_upload_date(item.pub_date):>10}"
        )
        shown.append(item)
    return shown


def _select_capped_episodes(
    items: list[SearchResult],
    *,
    query: str,
    sort_by: str,
    priority: str | None,
    per_episode_cap: int,
) -> tuple[list[tuple[str, SearchResult]], int]:
    """Group a season's episodes by episode key, capping duplicate releases per key."""
    pool = _filter_seeded(items)
    grouped: dict[tuple[int, ...], list[SearchResult]] = {}
    for item in pool:
        info = parse_tv_info(item.file_name)
        grouped.setdefault(info.episodes, []).append(item)

    sorted_keys = sorted(
        grouped.keys(),
        key=lambda eps: (eps[0] if eps else 0, -len(eps)),
    )
    rows: list[tuple[str, SearchResult]] = []
    hidden = 0
    for eps_key in sorted_keys:
        ep_items = grouped[eps_key]
        if sort_by in {"name", "size"}:
            ordered = sort_search_results(
                ep_items, sort_by, query=query, priority=priority
            )
        else:
            ordered = sorted(
                ep_items,
                key=lambda r: (
                    score_search_result(r, query=query, priority=priority),
                    r.seeders,
                ),
                reverse=True,
            )
        kept = ordered[:per_episode_cap] if per_episode_cap > 0 else ordered
        hidden += max(0, len(ordered) - len(kept))
        label = parse_tv_info(kept[0].file_name).label() if kept else ""
        for item in kept:
            rows.append((label, item))
    return rows, hidden


def _resolve_episode_cap(
    per_episode_cap: int | None,
    distinct_episodes: int,
    remaining: int,
) -> int:
    """Compute how many releases to show per episode based on available budget."""
    if per_episode_cap is not None:
        return per_episode_cap
    if remaining <= 0:
        return 0
    if distinct_episodes <= 1:
        return remaining
    return max(2, min(5, remaining // distinct_episodes))


def print_tv_search_view(
    catalog: TvCatalog,
    limit: int,
    *,
    query: str = "",
    sort_by: str = "seeders",
    priority: str | None = None,
    per_episode_cap: int | None = None,
    term_width: int | None = None,
) -> tuple[list[SearchResult], dict[str, TvPlan]]:
    """Print Quick Plans and grouped TV sections, returning (shown_items, plans_by_id)."""
    width = (
        shutil.get_terminal_size((120, 24)).columns
        if term_width is None
        else term_width
    )
    plans_by_id = {p.plan_id.upper(): p for p in catalog.plans}

    if catalog.plans:
        seasons_str = (
            ", ".join(f"S{s:02d}" for s in catalog.detected_seasons)
            if catalog.detected_seasons
            else "detected"
        )
        noun = "season" if len(catalog.detected_seasons) == 1 else "seasons"
        print(
            f"\nQuick Plans (TV Series — {len(catalog.detected_seasons)} {noun} "
            f"detected: {seasons_str}):"
        )
        if width < NARROW_TERM_THRESHOLD:
            sep_w = min(max(width, 40), NARROW_TERM_THRESHOLD - 1)
            print("-" * sep_w)
            for plan in catalog.plans:
                warn = f" | ⚠ {plan.warning}" if plan.warning else ""
                print(f"  {plan.plan_id:<4} {plan.title} — {plan.coverage_label}")
                print(
                    f"       {fmt_size(plan.total_size)} | min {plan.min_seeders}▲ | "
                    f"{plan.tags_summary}{warn}"
                )
        else:
            line_w = min(width, 108)
            print(
                f"  {'ID':<4}  {'Plan':<25}  {'Coverage':<21}  {'Tags':<20}  "
                f"{'Total Size':>10}  {'Min Seeds':>9}"
            )
            print("  " + "-" * max(60, line_w - 2))
            for plan in catalog.plans:
                warn = f"  ⚠ {plan.warning}" if plan.warning else ""
                print(
                    f"  {plan.plan_id:<4}  {truncate(plan.title, 25):<25}  "
                    f"{truncate(plan.coverage_label, 21):<21}  "
                    f"{truncate(plan.tags_summary, 20):<20}  "
                    f"{fmt_size(plan.total_size):>10}  {plan.min_seeders:>9}{warn}"
                )

    total_raw = (
        len(catalog.complete_packs)
        + sum(len(v) for v in catalog.season_packs.values())
        + sum(len(v) for v in catalog.episodes_by_season.values())
        + len(catalog.other_results)
    )

    if (
        per_episode_cap is None
        and not catalog.plans
        and not catalog.complete_packs
        and not catalog.season_packs
        and not catalog.other_results
        and len(catalog.episodes_by_season) == 1
    ):
        season, ep_items = next(iter(catalog.episodes_by_season.items()))
        seeded_pool = _filter_seeded(list(ep_items))
        distinct_keys = {parse_tv_info(r.file_name).episodes for r in seeded_pool}
        if catalog.single_episode or len(distinct_keys) == 1:
            ordered = sort_search_results(
                list(ep_items), sort_by, query=query, priority=priority
            )
            if len(distinct_keys) == 1 and seeded_pool:
                ep_label = parse_tv_info(seeded_pool[0].file_name).label()
                header = f"Episodes — Season {season} ({ep_label}):"
            else:
                header = f"Episodes — Season {season}:"
            print(f"\n{header}")
            shown = print_search_table(
                ordered,
                limit,
                query=query,
                priority=priority,
                term_width=width,
            )
            if total_raw > len(shown):
                print(
                    f"Showing {len(shown)} of {total_raw} results "
                    "(use -n/--limit to show more, or 'r' for raw flat table)."
                )
            logger.debug(
                "tv view single_episode=True season=%s shown=%d total_raw=%d limit=%d",
                season,
                len(shown),
                total_raw,
                limit,
            )
            return shown, plans_by_id

    remaining = max(0, limit)
    shown: list[SearchResult] = []
    any_hidden_eps = False

    if catalog.complete_packs and remaining > 0:
        pool = _filter_seeded(list(catalog.complete_packs))
        ordered = sort_search_results(pool, sort_by, query=query, priority=priority)
        ranks, _ = rank_recommendations(ordered, query=query, priority=priority)
        kept = ordered[:remaining]
        rows = [(f"★ {ranks[r]}" if r in ranks else "", r) for r in kept]
        print("\nComplete Series:")
        shown.extend(_print_tv_rows(rows, len(shown) + 1, "Rec", query, width))
        remaining -= len(kept)

    if catalog.season_packs and remaining > 0:
        pack_rows: list[tuple[str, SearchResult]] = []
        for s in sorted(catalog.season_packs):
            pool = _filter_seeded(list(catalog.season_packs[s]))
            ordered = sort_search_results(pool, sort_by, query=query, priority=priority)
            ranks, _ = rank_recommendations(
                ordered, query=query, priority=priority, top_n=2
            )
            for item in ordered:
                badge = f"★ {ranks[item]}" if item in ranks else ""
                pack_rows.append((badge, item))
        kept_rows = pack_rows[:remaining]
        if kept_rows:
            print("\nSeason Packs:")
            shown.extend(_print_tv_rows(kept_rows, len(shown) + 1, "Rec", query, width))
            remaining -= len(kept_rows)

    for s in sorted(catalog.episodes_by_season):
        if remaining <= 0:
            break
        season_items = list(catalog.episodes_by_season[s])
        distinct_keys = len(
            {parse_tv_info(r.file_name).episodes for r in _filter_seeded(season_items)}
        )
        effective_cap = _resolve_episode_cap(per_episode_cap, distinct_keys, remaining)
        ep_rows, hidden = _select_capped_episodes(
            season_items,
            query=query,
            sort_by=sort_by,
            priority=priority,
            per_episode_cap=effective_cap,
        )
        if hidden > 0:
            any_hidden_eps = True
        kept_rows = ep_rows[:remaining]
        if not kept_rows:
            continue
        suffix = (
            f" (top {effective_cap} per episode; enter 'r' for all {total_raw} raw results)"
            if hidden > 0 or len(ep_rows) > len(kept_rows)
            else ""
        )
        print(f"\nEpisodes — Season {s}{suffix}:")
        shown.extend(_print_tv_rows(kept_rows, len(shown) + 1, "Ep", query, width))
        remaining -= len(kept_rows)

    if catalog.other_results and remaining > 0:
        pool = _filter_seeded(list(catalog.other_results))
        ordered = sort_search_results(pool, sort_by, query=query, priority=priority)
        other_cap = min(remaining, 5)
        kept_rows = [("", r) for r in ordered[:other_cap]]
        if kept_rows:
            print("\nOther / Movies:")
            shown.extend(
                _print_tv_rows(kept_rows, len(shown) + 1, "Info", query, width)
            )

    if any_hidden_eps and total_raw > len(shown):
        print(
            f"\nShowing {len(shown)} of {total_raw} results (enter 'r' for raw flat table)."
        )
    else:
        print()
    logger.debug(
        "tv view single_episode=False shown=%d total_raw=%d plans=%d",
        len(shown),
        total_raw,
        len(plans_by_id),
    )
    return shown, plans_by_id


def print_plan_preview(plan: TvPlan, query: str = "") -> None:
    """Print the exact torrents included in a TV plan plus any gap warnings."""
    print(
        f"\nPlan {plan.plan_id} — {plan.title} "
        f"({plan.coverage_label}, {fmt_size(plan.total_size)}):"
    )
    for slot in plan.slots:
        item = slot.primary
        tags = parse_release_traits(item.file_name, query=query).format_tags()
        print(
            f"  {slot.label:<8}  {truncate(item.file_name, 56):<56}  "
            f"({fmt_size(item.file_size)}, {item.seeders} seeds, {tags})"
        )
    if plan.warning:
        print(f"  ⚠ Note: {plan.warning}")
    print()
