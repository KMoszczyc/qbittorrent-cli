"""TV series parsing, scope filtering, episode assembly, and Quick Plan synthesis."""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Sequence

from qbit_cli.models import (
    PlanSlot,
    SearchResult,
    SelectionAction,
    TvCatalog,
    TvInfo,
    TvPlan,
    TvScope,
)
from qbit_cli.scoring import parse_release_traits, score_search_result

logger = logging.getLogger(__name__)

_GIB = 1024**3
_MAX_SEASON = 50
_MAX_EPISODE = 250
_MAX_RANGE_SPAN = 200

_CROSS_SEASON_EP_RE = re.compile(
    r"(?<![A-Za-z0-9])S(\d{1,2})[ ._-]?E(\d{1,3})"
    r"[ ._-]?(?:-|–|to)[ ._-]?S(\d{1,2})[ ._-]?E(\d{1,3})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SE_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9])S(\d{1,2})[ ._-]?E(\d{1,3})"
    r"((?:[ ._-]?(?:-|–|to)[ ._-]?E?\d{1,3})|(?:[ ._-]?E\d{1,3})*)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_EP_X_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d{1,2})x(\d{2,3})"
    r"(?:[ ._-]?(?:-|–)[ ._-]?(\d{2,3}))?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SEASON_EP_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:season|sezon)[ ._-]?(\d{1,2})[ ._-]+"
    r"(?:episode|odcinek|ep)[ ._-]?(\d{1,3})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_MULTI_SEASON_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:S(\d{1,2})[ ._-]?(?:-|–|to)[ ._-]?S?(\d{1,2})"
    r"|(?:seasons?|sezony?)[ ._-]?(\d{1,2})[ ._-]?(?:-|–|to)[ ._-]?(\d{1,2}))"
    r"(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SINGLE_SEASON_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:S(\d{1,2})|(?:season|sezon)[ ._-]?(\d{1,2}))(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_COMPLETE_SERIES_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:complete[ ._-]?series|all[ ._-]?seasons|full[ ._-]?series)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_EXTRA_EP_RE = re.compile(r"E(\d{1,3})", re.IGNORECASE)
_RANGE_TAIL_RE = re.compile(r"(?:-|–|to)[ ._-]?E?(\d{1,3})", re.IGNORECASE)
_RANGE_PART_RE = re.compile(r"^(\d+)\s*[-–]\s*(\d+)$")


def _format_ep_label(episodes: tuple[int, ...]) -> str:
    if not episodes:
        return "Ep"
    if len(episodes) == 1:
        return f"E{episodes[0]:02d}"
    if episodes == tuple(range(episodes[0], episodes[-1] + 1)):
        return f"E{episodes[0]:02d}-E{episodes[-1]:02d}"
    return ",".join(f"E{e:02d}" for e in episodes)


def parse_tv_info(title: str) -> TvInfo:
    """Classify a release title as complete series, season pack, episode(s), or other."""
    text = title.strip()
    if not text:
        return TvInfo(kind="other")

    cross = _CROSS_SEASON_EP_RE.search(text)
    if cross:
        s1, s2 = int(cross.group(1)), int(cross.group(3))
        if 1 <= s1 <= _MAX_SEASON and s1 < s2 <= _MAX_SEASON:
            return TvInfo(
                kind="complete",
                seasons=tuple(range(s1, s2 + 1)),
                is_complete_series=True,
            )

    se_match = _SE_RANGE_RE.search(text)
    if se_match:
        season = int(se_match.group(1))
        ep_start = int(se_match.group(2))
        tail = se_match.group(3) or ""
        if 0 <= season <= _MAX_SEASON and 1 <= ep_start <= _MAX_EPISODE:
            range_tail = _RANGE_TAIL_RE.search(tail)
            if range_tail:
                ep_end = int(range_tail.group(1))
                if ep_start <= ep_end <= _MAX_EPISODE and (ep_end - ep_start) <= 100:
                    return TvInfo(
                        kind="episode",
                        seasons=(season,),
                        episodes=tuple(range(ep_start, ep_end + 1)),
                    )
            extra = [int(m.group(1)) for m in _EXTRA_EP_RE.finditer(tail)]
            eps = tuple(
                sorted({ep_start, *(e for e in extra if 1 <= e <= _MAX_EPISODE)})
            )
            return TvInfo(kind="episode", seasons=(season,), episodes=eps)

    x_match = _EP_X_RE.search(text)
    if x_match:
        season = int(x_match.group(1))
        ep_start = int(x_match.group(2))
        ep_end_str = x_match.group(3)
        if 1 <= season <= _MAX_SEASON and 1 <= ep_start <= _MAX_EPISODE:
            if ep_end_str:
                ep_end = int(ep_end_str)
                if ep_start <= ep_end <= _MAX_EPISODE and (ep_end - ep_start) <= 100:
                    return TvInfo(
                        kind="episode",
                        seasons=(season,),
                        episodes=tuple(range(ep_start, ep_end + 1)),
                    )
            return TvInfo(kind="episode", seasons=(season,), episodes=(ep_start,))

    word_ep = _SEASON_EP_WORD_RE.search(text)
    if word_ep:
        season, ep = int(word_ep.group(1)), int(word_ep.group(2))
        if 0 <= season <= _MAX_SEASON and 1 <= ep <= _MAX_EPISODE:
            return TvInfo(kind="episode", seasons=(season,), episodes=(ep,))

    multi_s = _MULTI_SEASON_RANGE_RE.search(text)
    if multi_s:
        s1 = int(multi_s.group(1) or multi_s.group(3))
        s2 = int(multi_s.group(2) or multi_s.group(4))
        if 1 <= s1 < s2 <= _MAX_SEASON:
            return TvInfo(
                kind="complete",
                seasons=tuple(range(s1, s2 + 1)),
                is_complete_series=True,
            )

    season_tokens: list[int] = []
    for match in _SINGLE_SEASON_RE.finditer(text):
        num = int(match.group(1) or match.group(2))
        if 1 <= num <= _MAX_SEASON and num not in season_tokens:
            season_tokens.append(num)

    if len(season_tokens) >= 2:
        return TvInfo(
            kind="complete",
            seasons=tuple(sorted(season_tokens)),
            is_complete_series=True,
        )

    if _COMPLETE_SERIES_RE.search(text):
        return TvInfo(
            kind="complete",
            seasons=tuple(season_tokens),
            is_complete_series=True,
        )

    if len(season_tokens) == 1:
        return TvInfo(kind="season", seasons=(season_tokens[0],))

    return TvInfo(kind="other")


def parse_range_spec(spec: str) -> tuple[int, ...]:
    """Parse a positive integer list/range spec like '1', '1-3', or '1,3,5'."""
    text = spec.strip()
    if not text:
        raise ValueError("Empty range specification.")
    values: list[int] = []
    for raw_part in text.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"Invalid range specification: '{spec}'.")
        range_match = _RANGE_PART_RE.match(part)
        if range_match:
            start, end = int(range_match.group(1)), int(range_match.group(2))
            if start < 1 or end < start or (end - start) > _MAX_RANGE_SPAN:
                raise ValueError(f"Invalid range '{part}' in '{spec}'.")
            values.extend(range(start, end + 1))
        elif part.isdigit():
            num = int(part)
            if num < 1:
                raise ValueError(f"Value must be >= 1 in '{spec}'.")
            values.append(num)
        else:
            raise ValueError(f"Invalid value '{part}' in '{spec}'.")
    return tuple(sorted(set(values)))


def parse_season_arg(spec: str | None) -> tuple[tuple[int, ...] | None, bool]:
    """Parse -S/--season into (season_numbers_or_None, all_seasons)."""
    if spec is None:
        return None, False
    cleaned = spec.strip().lower()
    if cleaned in {"all", "complete"}:
        return None, True
    return parse_range_spec(spec), False


def extract_query_tv_scope(
    query: str,
    season_arg: str | None = None,
    episode_arg: str | None = None,
    prefer_episodes: bool = False,
) -> TvScope:
    """Merge explicit CLI TV flags with season/episode hints embedded in query."""
    seasons, all_seasons = parse_season_arg(season_arg)
    episodes = parse_range_spec(episode_arg) if episode_arg is not None else None
    query_tv = parse_tv_info(query)

    if season_arg is None and query_tv.is_tv:
        if query_tv.kind == "complete":
            all_seasons = True
            seasons = query_tv.seasons or None
        elif query_tv.seasons:
            seasons = query_tv.seasons

    if episode_arg is None and query_tv.kind == "episode" and query_tv.episodes:
        episodes = query_tv.episodes

    explicit = any(
        [
            season_arg is not None,
            episode_arg is not None,
            prefer_episodes,
            query_tv.is_tv,
        ]
    )
    return TvScope(
        seasons=seasons,
        all_seasons=all_seasons,
        episodes=episodes,
        prefer_episodes=prefer_episodes,
        explicit=explicit,
    )


def build_search_queries(query: str, scope: TvScope) -> list[str]:
    """Expand a single targeted season/episode into tracker query plus base fallback."""
    query_tv = parse_tv_info(query)
    if (
        scope.seasons
        and len(scope.seasons) == 1
        and scope.episodes
        and len(scope.episodes) == 1
        and query_tv.kind != "episode"
    ):
        s, e = scope.seasons[0], scope.episodes[0]
        return [f"{query} S{s:02d}E{e:02d}", query]
    if (
        scope.seasons
        and len(scope.seasons) == 1
        and not scope.episodes
        and not query_tv.is_tv
    ):
        s = scope.seasons[0]
        return [f"{query} S{s:02d}", query]
    return [query]


def should_use_tv_mode(
    results: list[SearchResult], scope: TvScope, flat: bool = False
) -> bool:
    """Determine whether search results should use TV grouping and Quick Plans."""
    if flat or not results:
        return False
    if scope.explicit:
        return True

    seeded = [r for r in results if r.seeders > 0]
    pool = seeded if seeded else results
    infos = [parse_tv_info(r.file_name) for r in pool]
    tv_infos = [i for i in infos if i.is_tv]
    if len(tv_infos) < 2:
        return False
    if not ((len(tv_infos) / len(pool)) >= 0.4 or len(tv_infos) >= 3):
        return False

    has_pack = any(i.kind in {"complete", "season"} for i in tv_infos)
    distinct_keys = {(i.seasons, i.episodes) for i in tv_infos}
    return has_pack or len(distinct_keys) >= 2


def filter_results_by_scope(
    results: list[SearchResult], scope: TvScope
) -> list[SearchResult]:
    """Filter search results to match requested TV seasons and/or episodes."""
    if not scope.seasons and not scope.episodes and not scope.all_seasons:
        return list(results)

    target_seasons = set(scope.seasons) if scope.seasons else None
    target_episodes = set(scope.episodes) if scope.episodes else None
    matched: list[SearchResult] = []

    for item in results:
        info = parse_tv_info(item.file_name)
        if not info.is_tv:
            continue
        if target_episodes is not None:
            if info.kind != "episode":
                continue
            if not (set(info.episodes) & target_episodes):
                continue
            if target_seasons is not None and not (set(info.seasons) & target_seasons):
                continue
            matched.append(item)
            continue

        if target_seasons is not None:
            if info.kind == "complete":
                if not info.seasons or target_seasons.issubset(set(info.seasons)):
                    matched.append(item)
            elif set(info.seasons) & target_seasons:
                matched.append(item)
            continue

        matched.append(item)

    return matched


def _is_eligible(item: SearchResult, query: str) -> bool:
    return (
        item.seeders > 0
        and bool(item.download_url)
        and not parse_release_traits(item.file_name, query=query).is_junk
    )


def _summarize_plan_tags(items: list[SearchResult], query: str) -> str:
    """Summarize dominant resolution, codec, and audio tags across a plan's torrents."""
    if not items:
        return "-"
    traits_list = [parse_release_traits(item.file_name, query=query) for item in items]
    if len(traits_list) == 1:
        return traits_list[0].format_tags()

    res_counts = Counter(t.resolution for t in traits_list if t.resolution)
    codec_counts = Counter(t.video_codec for t in traits_list if t.video_codec)
    audio_counts = Counter(t.audio_codec for t in traits_list if t.audio_codec)

    parts: list[str] = []
    if res_counts:
        top_res = res_counts.most_common(1)[0][0]
        parts.append("4K" if top_res == "2160p" else top_res)
    if codec_counts:
        parts.append(codec_counts.most_common(1)[0][0])
    if len(audio_counts) == 1:
        parts.append(next(iter(audio_counts)))

    mixed = len(res_counts) > 1 or len(codec_counts) > 1
    summary = " ".join(parts) if parts else "-"
    if mixed and summary != "-":
        summary += "*"
    return summary


def _dedupe_candidates(items: list[SearchResult]) -> tuple[SearchResult, ...]:
    seen: set[SearchResult] = set()
    ordered: list[SearchResult] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        ordered.append(item)
    return tuple(ordered)


def assemble_season_episodes(
    episodes: list[SearchResult],
    season: int,
    query: str,
    priority: str,
    target_episodes: tuple[int, ...] | None = None,
    plan_id: str | None = None,
) -> TvPlan | None:
    """Assemble the best consistent episode bundle for a season, avoiding duplicates."""
    target_set = set(target_episodes) if target_episodes else None
    eligible: list[tuple[SearchResult, tuple[int, ...], float, str, str]] = []

    for item in episodes:
        if not _is_eligible(item, query):
            continue
        info = parse_tv_info(item.file_name)
        if info.kind != "episode" or season not in info.seasons or not info.episodes:
            continue
        if target_set is not None and not (set(info.episodes) & target_set):
            continue
        traits = parse_release_traits(item.file_name, query=query)
        base_score = score_search_result(item, query=query, priority=priority)
        eligible.append(
            (item, info.episodes, base_score, traits.resolution, traits.video_codec)
        )

    if not eligible:
        return None

    universe: set[int] = set()
    for _, eps, _, _, _ in eligible:
        universe.update(set(eps) & target_set if target_set is not None else set(eps))
    if not universe:
        return None

    profiles: list[tuple[str, str] | None] = [None]
    seen_profiles: set[tuple[str, str]] = set()
    for _, _, _, res, codec in eligible:
        if res and (res, codec) not in seen_profiles:
            seen_profiles.add((res, codec))
            profiles.append((res, codec))

    def _adj_score(
        entry: tuple[SearchResult, tuple[int, ...], float, str, str],
        profile: tuple[str, str] | None,
    ) -> float:
        score = entry[2]
        if profile is not None:
            if entry[3] == profile[0]:
                score += 10.0
            if entry[4] == profile[1] and profile[1]:
                score += 6.0
        return score

    best_rank_key: tuple[int, float, int] | None = None
    best_slots: list[PlanSlot] = []
    best_covered: set[int] = set()

    for profile in profiles:
        uncovered = set(universe)
        covered: set[int] = set()
        overlap_count = 0
        chosen: list[tuple[tuple[int, ...], SearchResult, float]] = []

        while uncovered:
            # Resolve episodes covered only by multi-episode packs first so
            # e.g. S01E01-E02 is picked before standalone E01, avoiding duplicate downloads.
            forced = sorted(
                ep
                for ep in uncovered
                if not any(ep in entry[1] and len(entry[1]) == 1 for entry in eligible)
            )
            anchor_ep = forced[0] if forced else min(uncovered)

            covering = [entry for entry in eligible if anchor_ep in entry[1]]
            if not covering:
                uncovered.discard(anchor_ep)
                continue

            def _candidate_key(
                entry: tuple[SearchResult, tuple[int, ...], float, str, str],
            ) -> tuple[float, int]:
                ep_set = set(entry[1])
                relevant = ep_set & target_set if target_set is not None else ep_set
                new_cov = len(relevant & uncovered)
                dup_cov = len(ep_set & covered)
                adj = _adj_score(entry, profile) - 20.0 * dup_cov
                if dup_cov == 0 and new_cov > 1:
                    adj += 2.0 * (new_cov - 1)
                return adj, entry[0].seeders

            winner = max(covering, key=_candidate_key)
            w_item, w_eps, _, _, _ = winner
            w_set = set(w_eps)
            w_relevant = w_set & target_set if target_set is not None else w_set
            overlap_count += len(w_set & covered)
            chosen.append((w_eps, w_item, _adj_score(winner, profile)))
            covered.update(w_relevant)
            uncovered -= w_relevant

        if not chosen:
            continue

        chosen.sort(key=lambda t: (min(t[0]), max(t[0])))
        slots: list[PlanSlot] = []
        for ep_key, primary, _ in chosen:
            ep_set = set(ep_key)
            fallbacks = [
                e
                for e in eligible
                if set(e[1]) == ep_set
                or (ep_set.issubset(set(e[1])) and e[0] != primary)
            ]
            fallbacks.sort(
                key=lambda e: (
                    0 if set(e[1]) == ep_set else 1,
                    -_adj_score(e, profile),
                    -e[0].seeders,
                )
            )
            candidates = _dedupe_candidates([primary, *(e[0] for e in fallbacks)])
            slots.append(
                PlanSlot(label=_format_ep_label(ep_key), candidates=candidates)
            )

        mean_score = sum(t[2] for t in chosen) / len(chosen)
        min_seeds = min(s.primary.seeders for s in slots)
        rank_key = (len(covered), mean_score - 8.0 * overlap_count, min_seeds)
        if best_rank_key is None or rank_key > best_rank_key:
            best_rank_key = rank_key
            best_slots = slots
            best_covered = covered

    if not best_slots:
        return None

    sorted_cov = sorted(best_covered)
    if target_set is not None:
        missing = tuple(e for e in sorted(target_set) if e not in best_covered)
    else:
        missing = tuple(
            e for e in range(1, max(sorted_cov) + 1) if e not in best_covered
        )

    item_word = "item" if len(best_slots) == 1 else "items"
    if len(sorted_cov) == 1:
        coverage_label = f"E{sorted_cov[0]:02d} (1 item)"
    else:
        coverage_label = f"E{sorted_cov[0]:02d}-E{sorted_cov[-1]:02d} ({len(best_slots)} {item_word})"

    warning = f"missing {', '.join(f'E{e:02d}' for e in missing)}" if missing else ""
    primaries = [s.primary for s in best_slots]
    return TvPlan(
        plan_id=plan_id or f"S{season}E",
        title=f"Season {season} via episodes",
        kind="episodes",
        slots=tuple(best_slots),
        coverage_label=coverage_label,
        missing_episodes=missing,
        tags_summary=_summarize_plan_tags(primaries, query=query),
        total_size=sum(r.file_size for r in primaries),
        min_seeders=min(r.seeders for r in primaries),
        warning=warning,
    )


def is_pack_healthy_for_profile(
    pack: SearchResult,
    ep_bundle: TvPlan | None,
    query: str,
    priority: str,
) -> bool:
    """Return True when a pack should be preferred over an episode bundle."""
    if pack.seeders <= 0 or not pack.download_url:
        return False
    if parse_release_traits(pack.file_name, query=query).is_junk:
        return False
    if ep_bundle is None:
        return True

    pack_score = score_search_result(pack, query=query, priority=priority)
    ep_avg_score = sum(
        score_search_result(s.primary, query=query, priority=priority)
        for s in ep_bundle.slots
    ) / len(ep_bundle.slots)

    if pack.seeders < 3:
        return False
    if pack.seeders < 5 and ep_bundle.min_seeders >= 15 and ep_avg_score > pack_score:
        return False
    if priority == "small" and ep_bundle.total_size > 0:
        if (
            pack.file_size > max(ep_bundle.total_size * 2.5, 20 * _GIB)
            and ep_bundle.min_seeders >= 5
        ):
            return False
    if pack_score < ep_avg_score - 25.0:
        return False
    return True


def _rank_eligible(
    items: list[SearchResult], query: str, priority: str
) -> list[SearchResult]:
    eligible = [r for r in items if _is_eligible(r, query)]
    return sorted(
        eligible,
        key=lambda r: (
            score_search_result(r, query=query, priority=priority),
            r.seeders,
        ),
        reverse=True,
    )


def build_tv_catalog(
    results: list[SearchResult],
    query: str,
    priority: str,
    scope: TvScope,
) -> TvCatalog:
    """Group search results into TV sections and synthesize Quick Plans."""
    complete_packs: list[SearchResult] = []
    season_packs_raw: dict[int, list[SearchResult]] = {}
    episodes_raw: dict[int, list[SearchResult]] = {}
    other_results: list[SearchResult] = []
    season_set: set[int] = set()

    for item in results:
        info = parse_tv_info(item.file_name)
        if info.kind == "complete":
            complete_packs.append(item)
            season_set.update(info.seasons)
        elif info.kind == "season" and info.seasons:
            s = info.seasons[0]
            season_packs_raw.setdefault(s, []).append(item)
            season_set.add(s)
        elif info.kind == "episode" and info.seasons:
            s = info.seasons[0]
            episodes_raw.setdefault(s, []).append(item)
            season_set.add(s)
        else:
            other_results.append(item)

    detected_seasons = tuple(sorted(season_set))
    season_packs = {s: tuple(season_packs_raw[s]) for s in sorted(season_packs_raw)}
    episodes_by_season = {s: tuple(episodes_raw[s]) for s in sorted(episodes_raw)}

    plans: list[TvPlan] = []
    ranked_complete = _rank_eligible(complete_packs, query, priority)

    if scope.episodes and len(scope.episodes) == 1:
        catalog = TvCatalog(
            complete_packs=tuple(complete_packs),
            season_packs=season_packs,
            episodes_by_season=episodes_by_season,
            other_results=tuple(other_results),
            detected_seasons=detected_seasons,
            plans=(),
            is_tv=True,
            single_episode=True,
        )
        logger.debug(
            "build_tv_catalog seasons=%s complete=%d season_packs=%d episodes=%d "
            "other=%d plans=%d single_episode=%s",
            detected_seasons,
            len(complete_packs),
            sum(len(v) for v in season_packs.values()),
            sum(len(v) for v in episodes_by_season.values()),
            len(other_results),
            0,
            True,
        )
        return catalog

    if scope.episodes and len(scope.episodes) > 1:
        for s in detected_seasons:
            eps = episodes_raw.get(s, [])
            ep_plan = assemble_season_episodes(
                eps,
                season=s,
                query=query,
                priority=priority,
                target_episodes=scope.episodes,
                plan_id=f"S{s}E",
            )
            if ep_plan is not None:
                plans.append(ep_plan)
        catalog = TvCatalog(
            complete_packs=tuple(complete_packs),
            season_packs=season_packs,
            episodes_by_season=episodes_by_season,
            other_results=tuple(other_results),
            detected_seasons=detected_seasons,
            plans=tuple(plans),
            is_tv=True,
        )
        logger.debug(
            "build_tv_catalog seasons=%s complete=%d season_packs=%d episodes=%d "
            "other=%d plans=%d single_episode=%s",
            detected_seasons,
            len(complete_packs),
            sum(len(v) for v in season_packs.values()),
            sum(len(v) for v in episodes_by_season.values()),
            len(other_results),
            len(plans),
            False,
        )
        return catalog

    pack_plans: dict[int, TvPlan] = {}
    ep_plans: dict[int, TvPlan] = {}

    for s in detected_seasons:
        ranked_packs = _rank_eligible(season_packs_raw.get(s, []), query, priority)
        if ranked_packs:
            best_pack = ranked_packs[0]
            pack_plans[s] = TvPlan(
                plan_id=f"S{s}",
                title=f"Season {s} pack",
                kind="pack",
                slots=(PlanSlot(label=f"S{s:02d}", candidates=tuple(ranked_packs)),),
                coverage_label=f"S{s:02d} (1 torrent)",
                tags_summary=_summarize_plan_tags([best_pack], query=query),
                total_size=best_pack.file_size,
                min_seeders=best_pack.seeders,
            )
        ep_plan = assemble_season_episodes(
            episodes_raw.get(s, []),
            season=s,
            query=query,
            priority=priority,
            plan_id=f"S{s}E",
        )
        if ep_plan is not None:
            ep_plans[s] = ep_plan

    all_plan: TvPlan | None = None
    if len(detected_seasons) >= 2 or ranked_complete:
        chosen_complete = False
        if ranked_complete and not scope.prefer_episodes:
            best_complete = ranked_complete[0]
            c_info = parse_tv_info(best_complete.file_name)
            covers_all = not c_info.seasons or set(detected_seasons).issubset(
                set(c_info.seasons)
            )
            if covers_all and is_pack_healthy_for_profile(
                best_complete, None, query, priority
            ):
                label = c_info.label() if c_info.seasons else "Complete"
                all_plan = TvPlan(
                    plan_id="A",
                    title="All seasons (complete)",
                    kind="all",
                    slots=(PlanSlot(label=label, candidates=tuple(ranked_complete)),),
                    coverage_label=f"{label} (1 torrent)",
                    tags_summary=_summarize_plan_tags([best_complete], query=query),
                    total_size=best_complete.file_size,
                    min_seeders=best_complete.seeders,
                )
                chosen_complete = True

        if not chosen_complete:
            mix_slots: list[PlanSlot] = []
            missing_warnings: list[str] = []
            for s in detected_seasons:
                p_plan = pack_plans.get(s)
                e_plan = ep_plans.get(s)
                if (
                    p_plan
                    and not scope.prefer_episodes
                    and is_pack_healthy_for_profile(
                        p_plan.slots[0].primary, e_plan, query, priority
                    )
                ):
                    mix_slots.extend(p_plan.slots)
                elif e_plan:
                    mix_slots.extend(e_plan.slots)
                    if e_plan.warning:
                        missing_warnings.append(f"S{s:02d} {e_plan.warning}")
                elif p_plan:
                    mix_slots.extend(p_plan.slots)
            if mix_slots:
                primaries = [slot.primary for slot in mix_slots]
                item_word = "torrent" if len(mix_slots) == 1 else "torrents"
                all_plan = TvPlan(
                    plan_id="A",
                    title="All seasons (best mix)",
                    kind="all",
                    slots=tuple(mix_slots),
                    coverage_label=f"{len(detected_seasons)} seasons ({len(mix_slots)} {item_word})",
                    tags_summary=_summarize_plan_tags(primaries, query=query),
                    total_size=sum(r.file_size for r in primaries),
                    min_seeders=min(r.seeders for r in primaries),
                    warning="; ".join(missing_warnings),
                )

    if all_plan is not None:
        plans.append(all_plan)
    for s in detected_seasons:
        if scope.prefer_episodes:
            if s in ep_plans:
                plans.append(ep_plans[s])
            if s in pack_plans:
                plans.append(pack_plans[s])
        else:
            if s in pack_plans:
                plans.append(pack_plans[s])
            if s in ep_plans:
                plans.append(ep_plans[s])

    catalog = TvCatalog(
        complete_packs=tuple(complete_packs),
        season_packs=season_packs,
        episodes_by_season=episodes_by_season,
        other_results=tuple(other_results),
        detected_seasons=detected_seasons,
        plans=tuple(plans),
        is_tv=True,
    )
    logger.debug(
        "build_tv_catalog seasons=%s complete=%d season_packs=%d episodes=%d "
        "other=%d plans=%d single_episode=%s",
        detected_seasons,
        len(complete_packs),
        sum(len(v) for v in season_packs.values()),
        sum(len(v) for v in episodes_by_season.values()),
        len(other_results),
        len(plans),
        False,
    )
    return catalog


def select_auto_tv_plan(
    catalog: TvCatalog,
    scope: TvScope,
    query: str,
    priority: str,
) -> TvPlan | None:
    """Choose the single best TV plan for -A/--auto mode."""
    if scope.episodes and len(scope.episodes) == 1:
        ep_num = scope.episodes[0]
        candidates: list[SearchResult] = []
        for s, eps in catalog.episodes_by_season.items():
            if scope.seasons and s not in scope.seasons:
                continue
            candidates.extend(eps)
        ranked = _rank_eligible(candidates, query, priority)
        if not ranked:
            return None
        best = ranked[0]
        return TvPlan(
            plan_id="E",
            title=f"Episode E{ep_num:02d}",
            kind="episodes",
            slots=(PlanSlot(label=f"E{ep_num:02d}", candidates=tuple(ranked)),),
            coverage_label=f"E{ep_num:02d} (1 torrent)",
            tags_summary=_summarize_plan_tags([best], query=query),
            total_size=best.file_size,
            min_seeders=best.seeders,
        )

    if scope.episodes and len(scope.episodes) > 1:
        return catalog.plans[0] if catalog.plans else None

    plans_by_id = {p.plan_id: p for p in catalog.plans}
    multi_season = (
        scope.all_seasons
        or (scope.seasons is not None and len(scope.seasons) > 1)
        or (scope.seasons is None and len(catalog.detected_seasons) >= 2)
    )
    if multi_season and "A" in plans_by_id:
        return plans_by_id["A"]

    target_season: int | None = None
    if scope.seasons and len(scope.seasons) == 1:
        target_season = scope.seasons[0]
    elif catalog.detected_seasons:
        target_season = catalog.detected_seasons[0]

    if target_season is not None:
        pack_plan = plans_by_id.get(f"S{target_season}")
        ep_plan = plans_by_id.get(f"S{target_season}E")
        if scope.prefer_episodes and ep_plan is not None:
            return ep_plan
        if pack_plan is not None and is_pack_healthy_for_profile(
            pack_plan.slots[0].primary, ep_plan, query, priority
        ):
            return pack_plan
        if ep_plan is not None:
            return ep_plan
        if pack_plan is not None:
            return pack_plan

    return catalog.plans[0] if catalog.plans else None


def parse_selection_input(raw: str, max_id: int, plan_ids: set[str]) -> SelectionAction:
    """Parse prompt input into quit, raw toggle, plan code, numeric indices, or invalid."""
    text = raw.strip()
    if not text or text.lower() in {"q", "quit"}:
        return SelectionAction(kind="quit")
    if text.lower() in {"r", "raw"}:
        return SelectionAction(kind="raw")

    upper = text.upper()
    upper_plans = {p.upper() for p in plan_ids}
    if upper in upper_plans:
        return SelectionAction(kind="plan", plan_id=upper)

    ordered: list[int] = []
    seen: set[int] = set()
    for raw_part in text.split(","):
        part = raw_part.strip()
        if not part:
            return SelectionAction(kind="invalid")
        range_match = _RANGE_PART_RE.match(part)
        if range_match:
            start, end = int(range_match.group(1)), int(range_match.group(2))
            if start < 1 or end < start or end > max_id:
                return SelectionAction(kind="invalid")
            for idx in range(start, end + 1):
                if idx not in seen:
                    seen.add(idx)
                    ordered.append(idx)
        elif part.isdigit():
            idx = int(part)
            if not (1 <= idx <= max_id):
                return SelectionAction(kind="invalid")
            if idx not in seen:
                seen.add(idx)
                ordered.append(idx)
        else:
            return SelectionAction(kind="invalid")

    if not ordered:
        return SelectionAction(kind="invalid")
    return SelectionAction(kind="indices", indices=tuple(ordered))


_ANIME_EXCLUDE_RE = re.compile(
    r"(?:^|[\s._\-\[(])(?:batch|complete|ost|soundtrack|ncop\d*|nced\d*|"
    r"op\d+|ed\d+|pv\d*|cm\d*|ova|special|sp\d+)(?:$|[\s._\-\])])",
    re.IGNORECASE,
)
_ANIME_RECAP_RE = re.compile(
    r"(?:\s[-–]\s|\bep(?:isode)?[ ._-]?)\d{1,4}\.\d+", re.IGNORECASE
)
_ANIME_SEASON_DASH_RE = re.compile(
    r"(?:(?:\bS|\bSeason[ ._-]*)0?(\d{1,2})\s*[-–]\s*0*(\d{1,4})(?:v\d)?\b)",
    re.IGNORECASE,
)
_ANIME_SEASON_MARKER_RE = re.compile(
    r"(?:\bSeason[ ._-]*0?(\d{1,2})\b|\b0?(\d{1,2})(?:st|nd|rd|th)[ ._-]*Season\b|\bS0?(\d{1,2})\b)",
    re.IGNORECASE,
)
_ANIME_EP_DASH_RE = re.compile(
    r"(?:\s[-–]\s|\bEp(?:isode)?[ ._-]?)0*(\d{1,4})(?:v\d)?"
    r"(?=\s*(?:[\[(]|1080p|2160p|720p|480p|\.(?:mkv|mp4|avi)|\bEND\b|$))",
    re.IGNORECASE,
)


def match_episode_release(
    title: str,
    target_season: int,
    target_episode: int,
    *,
    is_anime: bool = False,
    absolute_episode: int | None = None,
) -> bool:
    """Return True if a release title matches the requested single TV or anime episode."""
    info = parse_tv_info(title)
    if info.kind == "episode":
        return target_season in info.seasons and target_episode in info.episodes
    if not is_anime:
        return False

    if _ANIME_EXCLUDE_RE.search(title) or _ANIME_RECAP_RE.search(title):
        return False

    season_dash = _ANIME_SEASON_DASH_RE.search(title)
    if season_dash:
        found_s, found_ep = int(season_dash.group(1)), int(season_dash.group(2))
        if found_s == target_season and found_ep == target_episode:
            return True
        if found_s != target_season:
            return False

    if info.kind in {"complete", "season"}:
        return False

    season_markers = {
        int(m.group(1) or m.group(2) or m.group(3))
        for m in _ANIME_SEASON_MARKER_RE.finditer(title)
    }

    ep_match = _ANIME_EP_DASH_RE.search(title)
    if not ep_match:
        return False
    found_ep = int(ep_match.group(1))
    if absolute_episode is not None and found_ep == absolute_episode:
        return True
    if season_markers and target_season not in season_markers:
        return False
    if found_ep == target_episode:
        if not season_markers or target_season in season_markers:
            return True
    return False


def build_episode_search_queries(
    titles: Sequence[str],
    season: int,
    episode: int,
    *,
    is_anime: bool = False,
    absolute_episode: int | None = None,
) -> list[str]:
    """Expand show title(s) into tracker search queries for a single episode."""
    unique_titles: list[str] = []
    seen_titles: set[str] = set()
    for raw in titles:
        cleaned = raw.strip()
        key = cleaned.lower()
        if cleaned and key not in seen_titles:
            seen_titles.add(key)
            unique_titles.append(cleaned)

    queries: list[str] = []
    seen_q: set[str] = set()

    def _add(q: str) -> None:
        key = q.lower()
        if key not in seen_q:
            seen_q.add(key)
            queries.append(q)

    if not is_anime:
        for title in unique_titles[:4]:
            _add(f"{title} S{season:02d}E{episode:02d}")
        return queries

    for title in unique_titles[:2]:
        _add(f"{title} S{season:02d}E{episode:02d}")
        _add(f"{title} {episode:02d}")
        if absolute_episode is not None and absolute_episode != episode:
            _add(f"{title} {absolute_episode:02d}")
    return queries[:4]
