"""Stateless sync engine and smart 4K/anime quality gates for qtv."""

from __future__ import annotations

import logging
import time
import urllib.error
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from qbit_cli.cli import queue_and_verify
from qbit_cli.client import DEFAULT_SEARCH_PLUGINS, DEFAULT_SEARCH_TIMEOUT, QBitClient
from qbit_cli.config import default_qtv_lock_path
from qbit_cli.models import (
    ANIME_DUB_PATIENCE_SECONDS,
    LIVE_4K_PATIENCE_SECONDS,
    Destination,
    SearchResult,
    TrackedEpisode,
    TrackedSeason,
    TvScope,
)
from qbit_cli.qtv_providers import AniListProvider, TvMazeProvider
from qbit_cli.qtv_state import (
    FileLock,
    compute_backoff_seconds,
    detect_existing_episodes,
    load_tracked_seasons,
    save_tracked_seasons,
)
from qbit_cli.scoring import (
    is_acceptable_episode_candidate,
    parse_release_traits,
    score_search_result,
)
from qbit_cli.tv import (
    build_episode_search_queries,
    build_tv_catalog,
    is_pack_healthy_for_profile,
    match_episode_release,
)
from qbit_cli.utils import fold_diacritics

logger = logging.getLogger(__name__)

_UNSCHEDULED_RETRY_SECONDS = 12 * 3600.0
_MAX_QUEUE_ATTEMPTS = 5


@dataclass(frozen=True)
class CandidateDecision:
    """Result of applying the smart quality gate to episode search results."""

    action: str
    candidates: tuple[SearchResult, ...] = ()
    reason: str = ""
    start_fallback_timer: bool = False


@dataclass
class SyncReport:
    """Summary returned by a qtv sync run."""

    idle: bool = False
    locked: bool = False
    queued_hashes: set[str] = field(default_factory=set)
    queued_items: list[str] = field(default_factory=list)
    waiting_items: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def has_any_due_work(seasons: Sequence[TrackedSeason], now: float) -> bool:
    """Return True if any active season needs a schedule refresh or episode check."""
    return any(
        s.status == "active"
        and (s.needs_schedule_refresh(now) or bool(s.due_episodes(now)))
        for s in seasons
    )


def evaluate_episode_candidates(
    results: Sequence[SearchResult],
    tracked: TrackedSeason,
    ep: TrackedEpisode,
    now: float,
) -> CandidateDecision:
    """Apply >=1080p floor plus 18h 4K or 6h anime Dual-Audio/Dub patience gates."""
    acceptable = [
        item
        for item in results
        if match_episode_release(
            item.file_name,
            tracked.season,
            ep.episode,
            is_anime=tracked.is_anime,
            absolute_episode=ep.absolute_episode,
        )
        and is_acceptable_episode_candidate(
            item,
            query=tracked.title,
            is_anime=tracked.is_anime,
            priority=tracked.priority,
        )
    ]
    if not acceptable:
        return CandidateDecision(action="none", reason="No >=1080p seeded release yet")

    ranked = sorted(
        acceptable,
        key=lambda item: (
            score_search_result(
                item,
                query=tracked.title,
                priority=tracked.priority,
                is_anime=tracked.is_anime,
            ),
            item.seeders,
        ),
        reverse=True,
    )

    if tracked.is_anime:
        dub_matches = [
            item
            for item in ranked
            if (traits := parse_release_traits(item.file_name)).is_dual_audio
            or traits.is_english_dub
        ]
        if dub_matches:
            return CandidateDecision(
                action="download",
                candidates=tuple(dub_matches[:_MAX_QUEUE_ATTEMPTS]),
                reason="Matched Dual-Audio/Dub release",
            )
        if tracked.dub_only:
            return CandidateDecision(
                action="wait_quality",
                reason="Waiting for Dual-Audio/English Dub (--dub)",
                start_fallback_timer=False,
            )
        first_seen = (
            ep.first_fallback_seen_at if ep.first_fallback_seen_at is not None else now
        )
        elapsed = now - first_seen
        if elapsed >= ANIME_DUB_PATIENCE_SECONDS:
            return CandidateDecision(
                action="download",
                candidates=tuple(ranked[:_MAX_QUEUE_ATTEMPTS]),
                reason="6h dub wait elapsed; grabbing best 1080p release",
            )
        left_h = max(0.0, (ANIME_DUB_PATIENCE_SECONDS - elapsed) / 3600.0)
        return CandidateDecision(
            action="wait_quality",
            reason=f"Waiting for Dual-Audio/Dub ({left_h:.1f}h left)",
            start_fallback_timer=ep.first_fallback_seen_at is None,
        )

    if tracked.effective_expects_4k():
        uhd_matches = [
            item
            for item in ranked
            if parse_release_traits(item.file_name).resolution == "2160p"
        ]
        if uhd_matches:
            return CandidateDecision(
                action="download",
                candidates=tuple(uhd_matches[:_MAX_QUEUE_ATTEMPTS]),
                reason="Matched 2160p release",
            )
        first_seen = (
            ep.first_fallback_seen_at if ep.first_fallback_seen_at is not None else now
        )
        elapsed = now - first_seen
        if elapsed >= LIVE_4K_PATIENCE_SECONDS:
            return CandidateDecision(
                action="download",
                candidates=tuple(ranked[:_MAX_QUEUE_ATTEMPTS]),
                reason="18h 4K wait elapsed; grabbing best 1080p release",
            )
        left_h = max(0.0, (LIVE_4K_PATIENCE_SECONDS - elapsed) / 3600.0)
        return CandidateDecision(
            action="wait_quality",
            reason=f"Waiting for 2160p ({left_h:.1f}h left)",
            start_fallback_timer=ep.first_fallback_seen_at is None,
        )

    if tracked.res_override == "1080p":
        fhd_matches = [
            item
            for item in ranked
            if parse_release_traits(item.file_name).resolution == "1080p"
        ]
        if fhd_matches:
            return CandidateDecision(
                action="download",
                candidates=tuple(fhd_matches[:_MAX_QUEUE_ATTEMPTS]),
                reason="Matched 1080p release",
            )
    return CandidateDecision(
        action="download",
        candidates=tuple(ranked[:_MAX_QUEUE_ATTEMPTS]),
        reason="Matched >=1080p release",
    )


def calibrate_show_4k(
    client: QBitClient,
    title: str,
    aliases: Sequence[str],
    season: int,
    episodes: Mapping[int, TrackedEpisode],
    now: float,
    *,
    max_wait: float = 8.0,
    plugins: str = DEFAULT_SEARCH_PLUGINS,
) -> bool | None:
    """Probe prior episode availability to detect whether a live-action show drops in 4K."""
    _ = aliases
    aired_nums = sorted(num for num, ep in episodes.items() if ep.is_aired(now))
    if aired_nums:
        probe_s, probe_e = season, aired_nums[0]
    elif season >= 2:
        probe_s, probe_e = season - 1, 1
    else:
        return None

    probe_query = f"{title} S{probe_s:02d}E{probe_e:02d}"
    try:
        raw_results = client.search_torrents(
            probe_query, max_wait=max_wait, plugins=plugins
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("4K calibration probe failed for '%s': %s", probe_query, exc)
        return None

    acceptable = [
        item
        for item in raw_results
        if match_episode_release(item.file_name, probe_s, probe_e, is_anime=False)
        and is_acceptable_episode_candidate(item, query=title, is_anime=False)
    ]
    if not acceptable:
        return None
    if any(
        parse_release_traits(item.file_name).resolution == "2160p"
        for item in acceptable
    ):
        return True
    return False


def _search_episode_results(
    client: QBitClient,
    tracked: TrackedSeason,
    ep: TrackedEpisode,
    *,
    max_wait: float,
    plugins: str,
) -> list[SearchResult]:
    queries = build_episode_search_queries(
        [tracked.title, *tracked.aliases],
        tracked.season,
        ep.episode,
        is_anime=tracked.is_anime,
        absolute_episode=ep.absolute_episode,
    )
    collected: list[SearchResult] = []
    seen_keys: set[tuple[str, str]] = set()
    for query in queries:
        batch = client.search_torrents(query, max_wait=max_wait, plugins=plugins)
        if not batch:
            folded = fold_diacritics(query)
            if folded != query:
                batch = client.search_torrents(
                    folded, max_wait=max_wait, plugins=plugins
                )
        for item in batch:
            key = (item.download_url, item.file_name)
            if key not in seen_keys:
                seen_keys.add(key)
                collected.append(item)
        if not collected:
            continue
        early = evaluate_episode_candidates(collected, tracked, ep, time.time())
        if early.action == "download" and not early.reason.startswith(("18h", "6h")):
            break
    return collected


def try_season_pack_backfill(
    client: QBitClient,
    tracked: TrackedSeason,
    now: float,
    *,
    dest_key: str = "2",
    dest_label: str = "Series",
    max_wait: float = DEFAULT_SEARCH_TIMEOUT,
    plugins: str = DEFAULT_SEARCH_PLUGINS,
) -> tuple[bool, str, set[str]]:
    """Prefer a healthy season pack when adding a full, already-aired season."""
    if len(tracked.episodes) < 2:
        return False, "", set()
    if any(ep.is_terminal() for ep in tracked.episodes.values()):
        return False, "", set()
    if not all(ep.is_aired(now) for ep in tracked.episodes.values()):
        return False, "", set()

    query = f"{tracked.title} S{tracked.season:02d}"
    raw_results = client.search_torrents(query, max_wait=max_wait, plugins=plugins)
    if not raw_results:
        folded = fold_diacritics(query)
        if folded != query:
            raw_results = client.search_torrents(
                folded, max_wait=max_wait, plugins=plugins
            )
    if not raw_results:
        return False, "", set()

    catalog = build_tv_catalog(
        raw_results,
        TvScope(seasons=(tracked.season,), explicit=True),
        tracked.title,
        tracked.priority,
    )
    plans_by_id = {p.plan_id: p for p in catalog.plans}
    pack_plan = plans_by_id.get(f"S{tracked.season}")
    ep_plan = plans_by_id.get(f"S{tracked.season}E")
    if pack_plan is None or not pack_plan.slots:
        return False, "", set()

    primary = pack_plan.slots[0].primary
    if not is_pack_healthy_for_profile(
        primary, ep_plan, tracked.title, tracked.priority
    ):
        return False, "", set()

    pack_candidates = [
        c
        for c in pack_plan.slots[0].candidates
        if parse_release_traits(c.file_name, query=tracked.title).resolution
        in {"2160p", "1080p"}
        and not parse_release_traits(c.file_name, query=tracked.title).dts_only
    ]
    if not pack_candidates:
        return False, "", set()

    if tracked.effective_expects_4k():
        uhd_packs = [
            c
            for c in pack_candidates
            if parse_release_traits(c.file_name, query=tracked.title).resolution
            == "2160p"
        ]
        if uhd_packs:
            pack_candidates = uhd_packs

    dest = Destination(key=dest_key, label=dest_label, path=tracked.save_path)
    for candidate in pack_candidates[:3]:
        probe = queue_and_verify(client, candidate, dest)
        if probe.ok:
            res = (
                parse_release_traits(
                    candidate.file_name, query=tracked.title
                ).resolution
                or "1080p"
            )
            dl_hash = next(iter(probe.hashes), "")
            for ep in tracked.episodes.values():
                ep.state = "downloaded"
                ep.downloaded_name = candidate.file_name
                ep.downloaded_res = res
                ep.downloaded_hash = dl_hash
                ep.next_check_at = None
            tracked.update_adaptive_4k()
            tracked.refresh_completion_status(now)
            return True, candidate.file_name, set(probe.hashes)
    return False, "", set()


def _refresh_season_schedule(
    season: TrackedSeason,
    now: float,
    tvmaze: TvMazeProvider,
    anilist: AniListProvider,
) -> None:
    if season.provider == "tvmaze":
        eps, ended, _ = tvmaze.fetch_season_schedule(
            season.provider_id, season.season, now=now
        )
    elif season.provider == "anilist":
        eps, ended, _ = anilist.fetch_season_schedule(
            season.provider_id, season.season, now=now
        )
    else:
        return
    season.merge_schedule(eps, provider_ended=ended, now=now)


def _compute_next_check_time(
    tracked: TrackedSeason, ep: TrackedEpisode, now: float
) -> float:
    if tracked.provider == "unscheduled":
        return now + _UNSCHEDULED_RETRY_SECONDS
    hours_since_air = (
        max(0.0, (now - ep.airstamp) / 3600.0) if ep.airstamp is not None else 0.0
    )
    backoff = compute_backoff_seconds(ep.attempts, hours_since_air)
    target = now + backoff
    if ep.first_fallback_seen_at is not None:
        patience = (
            ANIME_DUB_PATIENCE_SECONDS if tracked.is_anime else LIVE_4K_PATIENCE_SECONDS
        )
        deadline = ep.first_fallback_seen_at + patience
        if deadline > now:
            target = min(target, deadline)
    return target


def sync_tracked_seasons(
    client: QBitClient,
    tracked_path: str,
    series_dest: Destination,
    *,
    now: float | None = None,
    only_id: int | None = None,
    max_wait: float = DEFAULT_SEARCH_TIMEOUT,
    plugins: str = DEFAULT_SEARCH_PLUGINS,
    lock_path: str | None = None,
    tvmaze: TvMazeProvider | None = None,
    anilist: AniListProvider | None = None,
) -> SyncReport:
    """Run a locked, stateless sync tick across due tracked seasons."""
    current_now = time.time() if now is None else now
    effective_lock = lock_path or default_qtv_lock_path()
    report = SyncReport()

    with FileLock(effective_lock) as lock:
        if not lock.acquired:
            report.locked = True
            return report

        seasons = load_tracked_seasons(tracked_path)
        if only_id is None and not has_any_due_work(seasons, current_now):
            report.idle = True
            return report

        tv_client = tvmaze or TvMazeProvider()
        al_client = anilist or AniListProvider()
        targets = [
            s
            for s in seasons
            if s.status == "active" and (only_id is None or s.track_id == only_id)
        ]

        schedule_changed = False
        for season in targets:
            if season.needs_schedule_refresh(current_now):
                try:
                    _refresh_season_schedule(season, current_now, tv_client, al_client)
                    schedule_changed = True
                except (
                    urllib.error.URLError,
                    TimeoutError,
                    ValueError,
                    OSError,
                ) as exc:
                    msg = f"Schedule refresh failed for {season.title}: {exc}"
                    logger.warning(msg)
                    report.errors.append(msg)

        any_due_episodes = any(s.due_episodes(current_now) for s in targets)
        if not any_due_episodes and only_id is None:
            if schedule_changed:
                save_tracked_seasons(tracked_path, seasons)
            report.idle = True
            return report

        try:
            existing_torrents = client.get_torrents("all")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            msg = f"qBittorrent unreachable: {exc}"
            logger.warning(msg)
            report.errors.append(msg)
            if schedule_changed:
                save_tracked_seasons(tracked_path, seasons)
            return report

        for season in targets:
            existing_eps = detect_existing_episodes(
                season, existing_torrents, series_dest.path
            )
            for ep_num in existing_eps:
                ep = season.episodes.get(ep_num)
                if ep is not None and not ep.is_terminal():
                    ep.state = "skipped_existing"
                    ep.next_check_at = None

            if season.due_episodes(current_now):
                try:
                    packed, pack_name, pack_hashes = try_season_pack_backfill(
                        client,
                        season,
                        current_now,
                        dest_key=series_dest.key,
                        dest_label=series_dest.label,
                        max_wait=max_wait,
                        plugins=plugins,
                    )
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    msg = f"Season pack search failed for {season.title}: {exc}"
                    logger.warning(msg)
                    report.errors.append(msg)
                    save_tracked_seasons(tracked_path, seasons)
                    return report
                if packed:
                    report.queued_hashes.update(pack_hashes)
                    report.queued_items.append(
                        f"{season.title} S{season.season:02d} (Pack): {pack_name}"
                    )
                    logger.info(
                        "Queued season pack for %s S%02d: %s",
                        season.title,
                        season.season,
                        pack_name,
                    )
                    continue

            for ep in season.due_episodes(current_now):
                try:
                    results = _search_episode_results(
                        client,
                        season,
                        ep,
                        max_wait=max_wait,
                        plugins=plugins,
                    )
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    msg = f"Search failed for {season.title} S{season.season:02d}E{ep.episode:02d}: {exc}"
                    logger.warning(msg)
                    report.errors.append(msg)
                    save_tracked_seasons(tracked_path, seasons)
                    return report

                decision = evaluate_episode_candidates(results, season, ep, current_now)
                label = f"{season.title} S{season.season:02d}E{ep.episode:02d}"

                if decision.action == "download":
                    dest = Destination(
                        key=series_dest.key,
                        label=series_dest.label,
                        path=season.save_path,
                    )
                    queued = False
                    for candidate in decision.candidates:
                        probe = queue_and_verify(client, candidate, dest)
                        if probe.ok:
                            ep.state = "downloaded"
                            ep.downloaded_name = candidate.file_name
                            ep.downloaded_res = (
                                parse_release_traits(
                                    candidate.file_name, query=season.title
                                ).resolution
                                or "1080p"
                            )
                            ep.downloaded_hash = next(iter(probe.hashes), "")
                            ep.next_check_at = None
                            season.update_adaptive_4k()
                            report.queued_hashes.update(probe.hashes)
                            report.queued_items.append(
                                f"{label}: {candidate.file_name}"
                            )
                            logger.info("Queued %s: %s", label, candidate.file_name)
                            if season.provider == "unscheduled":
                                next_num = ep.episode + 1
                                if next_num not in season.episodes:
                                    season.episodes[next_num] = TrackedEpisode(
                                        episode=next_num,
                                        state="searching",
                                        next_check_at=current_now + 60.0,
                                    )
                            queued = True
                            break
                        logger.warning(
                            "Skipped dead candidate for %s (%s): %s",
                            label,
                            candidate.file_name,
                            probe.reason,
                        )
                    if not queued:
                        ep.state = "searching"
                        ep.attempts += 1
                        ep.next_check_at = _compute_next_check_time(
                            season, ep, current_now
                        )
                        report.waiting_items.append(
                            f"{label}: all candidates failed verification"
                        )
                else:
                    ep.state = (
                        "waiting_quality"
                        if decision.action == "wait_quality"
                        else "searching"
                    )
                    if (
                        decision.start_fallback_timer
                        and ep.first_fallback_seen_at is None
                    ):
                        ep.first_fallback_seen_at = current_now
                    ep.attempts += 1
                    ep.next_check_at = _compute_next_check_time(season, ep, current_now)
                    report.waiting_items.append(f"{label}: {decision.reason}")
                    logger.info("%s -> %s", label, decision.reason)

            season.refresh_completion_status(current_now)

        save_tracked_seasons(tracked_path, seasons)
    return report
