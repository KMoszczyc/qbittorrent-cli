"""Zero-key TVmaze, AniList, and unscheduled episode schedule providers."""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from datetime import datetime, timezone

from qbit_cli.models import FINALE_QUIET_SECONDS, EpisodeSchedule, ShowCandidate
from qbit_cli.utils import fold_diacritics

logger = logging.getLogger(__name__)

_USER_AGENT = "qbit-cli/1.0"
_HTTP_TIMEOUT = 10.0
_TVMAZE_BASE = "https://api.tvmaze.com"
_ANILIST_URL = "https://graphql.anilist.co"

_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")
_SEASON_HINT_RE = re.compile(
    r"(?:\bseason[ ._-]*(\d{1,2})\b|\b(\d{1,2})(?:st|nd|rd|th)[ ._-]*season\b|\bpart[ ._-]*(\d{1,2})\b)",
    re.IGNORECASE,
)

_ANILIST_SEARCH_QUERY = """
query ($search: String!) {
  Page(page: 1, perPage: 6) {
    media(search: $search, type: ANIME, format_in: [TV, TV_SHORT, ONA]) {
      id
      title {
        english
        romaji
        native
      }
      synonyms
      status
      seasonYear
      episodes
      nextAiringEpisode {
        episode
        airingAt
      }
    }
  }
}
"""

_ANILIST_SCHEDULE_QUERY = """
query ($id: Int!) {
  Media(id: $id, type: ANIME) {
    id
    status
    episodes
    startDate {
      year
      month
      day
    }
    airingSchedule(perPage: 100) {
      nodes {
        episode
        airingAt
      }
    }
  }
}
"""


def _normalize_title(text: str) -> str:
    folded = fold_diacritics(text).lower()
    return _NORMALIZE_RE.sub(" ", folded).strip()


def _infer_season_from_title(title: str) -> int:
    match = _SEASON_HINT_RE.search(title)
    if not match:
        return 1
    num = int(match.group(1) or match.group(2) or match.group(3))
    return max(1, num)


def parse_iso_airstamp(
    airstamp: str | None, airdate: str | None = None
) -> float | None:
    """Parse an ISO-8601 airstamp or YYYY-MM-DD airdate into UTC epoch seconds."""
    if airstamp:
        raw = str(airstamp).strip()
        if raw.endswith("Z"):
            raw = f"{raw[:-1]}+00:00"
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            pass
    if airdate:
        raw_date = str(airdate).strip()
        if raw_date and raw_date.upper() != "TBA":
            try:
                dt = datetime.strptime(raw_date, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                )
                return dt.timestamp()
            except ValueError:
                pass
    return None


def score_title_similarity(query: str, candidate_titles: Sequence[str]) -> float:
    """Compute a [0.0, 1.0] similarity score between a query and candidate titles."""
    q_norm = _normalize_title(query)
    if not q_norm:
        return 0.0
    q_tokens = set(q_norm.split())
    best = 0.0
    for title in candidate_titles:
        c_norm = _normalize_title(title)
        if not c_norm:
            continue
        if q_norm == c_norm:
            return 1.0
        if c_norm.startswith(q_norm) or q_norm.startswith(c_norm):
            ratio = min(len(q_norm), len(c_norm)) / max(len(q_norm), len(c_norm))
            best = max(best, 0.80 + 0.15 * ratio)
            continue
        c_tokens = set(c_norm.split())
        if q_tokens and c_tokens:
            overlap = len(q_tokens & c_tokens) / len(q_tokens | c_tokens)
            best = max(best, overlap * 0.85)
    return round(min(1.0, best), 4)


def pick_default_season(episodes: Sequence[EpisodeSchedule], now: float) -> int:
    """Pick the currently airing season, else earliest upcoming, else latest season."""
    by_season: dict[int, list[EpisodeSchedule]] = {}
    for ep in episodes:
        if ep.season > 0:
            by_season.setdefault(ep.season, []).append(ep)
    if not by_season:
        return 1

    airing: list[int] = []
    upcoming: list[int] = []
    for season_num, eps in sorted(by_season.items()):
        aired = [ep for ep in eps if ep.airstamp is not None and ep.airstamp <= now]
        future = [ep for ep in eps if ep.airstamp is None or ep.airstamp > now]
        if aired and future:
            airing.append(season_num)
            continue
        if aired:
            latest = max(ep.airstamp or 0.0 for ep in aired)
            if (now - latest) <= FINALE_QUIET_SECONDS:
                airing.append(season_num)
                continue
        if future and not aired:
            upcoming.append(season_num)

    if airing:
        return max(airing)
    if upcoming:
        return min(upcoming)
    return max(by_season)


def is_confident_top_match(candidates: Sequence[ShowCandidate]) -> bool:
    """Return True when the top show match is unambiguous enough to auto-pick."""
    if not candidates:
        return False
    if len(candidates) == 1:
        return True
    top = candidates[0].match_score
    runner_up = candidates[1].match_score
    return top >= 0.85 and (top - runner_up) >= 0.18


def _http_get_json(url: str, timeout: float = _HTTP_TIMEOUT) -> object:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(
    url: str, payload: dict[str, object], timeout: float = _HTTP_TIMEOUT
) -> object:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class TvMazeProvider:
    """Zero-key TVmaze REST client for Western, Polish, streaming, and anime shows."""

    def __init__(self, timeout: float = _HTTP_TIMEOUT) -> None:
        self.timeout = timeout

    def search_shows(self, query: str) -> list[ShowCandidate]:
        """Search TVmaze shows and return normalized candidates."""
        encoded = urllib.parse.quote(query.strip())
        data = _http_get_json(
            f"{_TVMAZE_BASE}/search/shows?q={encoded}", timeout=self.timeout
        )
        if not isinstance(data, list):
            return []

        candidates: list[ShowCandidate] = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            show = entry.get("show")
            if not isinstance(show, dict) or show.get("id") is None:
                continue
            title = str(show.get("name") or "").strip()
            if not title:
                continue
            genres = [str(g).lower() for g in (show.get("genres") or [])]
            show_type = str(show.get("type") or "").lower()
            network_obj = show.get("network") or show.get("webChannel") or {}
            network_name = (
                str(network_obj.get("name") or "")
                if isinstance(network_obj, dict)
                else ""
            )
            country = (
                network_obj.get("country") if isinstance(network_obj, dict) else None
            )
            country_code = (
                str(country.get("code") or "").upper()
                if isinstance(country, dict)
                else ""
            )
            is_anime = "anime" in genres or (
                show_type == "animation" and country_code == "JP"
            )
            premiered = str(show.get("premiered") or "")
            year = (
                int(premiered[:4])
                if len(premiered) >= 4 and premiered[:4].isdigit()
                else None
            )
            score = score_title_similarity(query, [title])
            candidates.append(
                ShowCandidate(
                    provider="tvmaze",
                    provider_id=str(show["id"]),
                    title=title,
                    year=year,
                    is_anime=is_anime,
                    status=str(show.get("status") or ""),
                    network=network_name,
                    match_score=score,
                )
            )
        candidates.sort(key=lambda c: c.match_score, reverse=True)
        return candidates

    def fetch_all_episodes(
        self, show_id: str
    ) -> tuple[list[EpisodeSchedule], bool, tuple[int, ...]]:
        """Fetch show status and all episode schedules in a single embedded HTTP call."""
        data = _http_get_json(
            f"{_TVMAZE_BASE}/shows/{urllib.parse.quote(str(show_id))}?embed=episodes",
            timeout=self.timeout,
        )
        if not isinstance(data, dict):
            return [], False, ()
        show_ended = str(data.get("status") or "").lower() == "ended"
        embedded = data.get("_embedded") or {}
        raw_eps = embedded.get("episodes") if isinstance(embedded, dict) else []
        if not isinstance(raw_eps, list):
            raw_eps = []

        episodes: list[EpisodeSchedule] = []
        seasons_seen: set[int] = set()
        for item in raw_eps:
            if not isinstance(item, dict):
                continue
            season_num = item.get("season")
            ep_num = item.get("number")
            if not isinstance(season_num, int) or not isinstance(ep_num, int):
                continue
            if season_num < 1 or ep_num < 1:
                continue
            seasons_seen.add(season_num)
            airdate = str(item.get("airdate") or "")
            airstamp = parse_iso_airstamp(
                item.get("airstamp") if isinstance(item.get("airstamp"), str) else None,
                airdate=airdate,
            )
            episodes.append(
                EpisodeSchedule(
                    season=season_num,
                    episode=ep_num,
                    title=str(item.get("name") or ""),
                    airstamp=airstamp,
                    airdate=airdate,
                )
            )
        return episodes, show_ended, tuple(sorted(seasons_seen))

    def fetch_season_schedule(
        self,
        show_id: str,
        season: int,
        *,
        now: float | None = None,
    ) -> tuple[list[EpisodeSchedule], bool, tuple[int, ...]]:
        """Fetch episodes for a single season along with ended flag and available seasons."""
        all_eps, show_ended, available = self.fetch_all_episodes(show_id)
        current_now = time.time() if now is None else now
        higher_season_aired = any(
            ep.season > season
            and ep.airstamp is not None
            and ep.airstamp <= current_now
            for ep in all_eps
        )
        season_eps = sorted(
            (ep for ep in all_eps if ep.season == season),
            key=lambda ep: ep.episode,
        )
        return season_eps, (show_ended or higher_season_aired), available


class AniListProvider:
    """Zero-key AniList GraphQL client providing exact anime airingSchedule timestamps."""

    def __init__(self, timeout: float = _HTTP_TIMEOUT) -> None:
        self.timeout = timeout

    def search_shows(self, query: str) -> list[ShowCandidate]:
        """Search AniList anime entries and return normalized candidates."""
        data = _http_post_json(
            _ANILIST_URL,
            {"query": _ANILIST_SEARCH_QUERY, "variables": {"search": query.strip()}},
            timeout=self.timeout,
        )
        if not isinstance(data, dict):
            return []
        media_list = (
            data.get("data", {}).get("Page", {}).get("media", [])
            if isinstance(data.get("data"), dict)
            else []
        )
        if not isinstance(media_list, list):
            return []

        candidates: list[ShowCandidate] = []
        for item in media_list:
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            title_obj = item.get("title") or {}
            if not isinstance(title_obj, dict):
                title_obj = {}
            english = str(title_obj.get("english") or "").strip()
            romaji = str(title_obj.get("romaji") or "").strip()
            primary = english or romaji
            if not primary:
                continue
            raw_aliases: list[str] = []
            if romaji and romaji.lower() != primary.lower():
                raw_aliases.append(romaji)
            for syn in item.get("synonyms") or []:
                s = str(syn).strip()
                if s and s.lower() != primary.lower() and s not in raw_aliases:
                    raw_aliases.append(s)
            all_titles = [primary, *raw_aliases]
            score = score_title_similarity(query, all_titles)
            season_guess = _infer_season_from_title(f"{primary} {romaji}")
            year_val = item.get("seasonYear")
            candidates.append(
                ShowCandidate(
                    provider="anilist",
                    provider_id=str(item["id"]),
                    title=primary,
                    aliases=tuple(raw_aliases[:3]),
                    year=int(year_val) if isinstance(year_val, int) else None,
                    is_anime=True,
                    status=str(item.get("status") or ""),
                    network="Anime",
                    seasons_available=(season_guess,),
                    default_season=season_guess,
                    match_score=score,
                )
            )
        candidates.sort(key=lambda c: c.match_score, reverse=True)
        return candidates

    def fetch_season_schedule(
        self,
        media_id: str,
        season: int,
        *,
        now: float | None = None,
    ) -> tuple[list[EpisodeSchedule], bool, tuple[int, ...]]:
        """Fetch AniList airingSchedule timestamps for an anime media entry."""
        _ = now
        data = _http_post_json(
            _ANILIST_URL,
            {"query": _ANILIST_SCHEDULE_QUERY, "variables": {"id": int(media_id)}},
            timeout=self.timeout,
        )
        if not isinstance(data, dict):
            return [], False, (season,)
        media = (
            data.get("data", {}).get("Media")
            if isinstance(data.get("data"), dict)
            else None
        )
        if not isinstance(media, dict):
            return [], False, (season,)

        status = str(media.get("status") or "").upper()
        provider_ended = status in {"FINISHED", "CANCELLED"}
        total_eps = media.get("episodes")
        nodes = (
            media.get("airingSchedule", {}).get("nodes", [])
            if isinstance(media.get("airingSchedule"), dict)
            else []
        )
        schedule_by_ep: dict[int, float] = {}
        if isinstance(nodes, list):
            for node in nodes:
                if isinstance(node, dict):
                    ep_num = node.get("episode")
                    airing_at = node.get("airingAt")
                    if isinstance(ep_num, int) and isinstance(airing_at, (int, float)):
                        schedule_by_ep[ep_num] = float(airing_at)

        max_ep = max(
            int(total_eps) if isinstance(total_eps, int) else 0,
            max(schedule_by_ep.keys(), default=0),
        )
        episodes: list[EpisodeSchedule] = []
        for ep_num in range(1, max_ep + 1):
            ts = schedule_by_ep.get(ep_num)
            airdate = (
                datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                if ts is not None
                else ""
            )
            episodes.append(
                EpisodeSchedule(
                    season=season,
                    episode=ep_num,
                    airstamp=ts,
                    airdate=airdate,
                )
            )
        return episodes, provider_ended, (season,)


class UnscheduledProvider:
    """Fallback provider for shows absent from TVmaze and AniList."""

    def create_candidate(self, query: str, season: int = 1) -> ShowCandidate:
        """Build a fallback unscheduled candidate for daily sequential probing."""
        title = query.strip()
        return ShowCandidate(
            provider="unscheduled",
            provider_id=_normalize_title(title) or "unknown",
            title=title,
            default_season=max(1, season),
            seasons_available=(max(1, season),),
            status="Unscheduled",
            network="Blind poll",
            match_score=0.5,
        )

    def fetch_season_schedule(
        self, show_id: str, season: int
    ) -> tuple[list[EpisodeSchedule], bool, tuple[int, ...]]:
        """Return an initial single episode slot for unscheduled sequential polling."""
        _ = show_id
        return [EpisodeSchedule(season=season, episode=1)], False, (season,)


def search_all_providers(
    query: str,
    *,
    tvmaze: TvMazeProvider | None = None,
    anilist: AniListProvider | None = None,
) -> list[ShowCandidate]:
    """Search TVmaze and AniList, tolerating single-provider outages."""
    tv_client = tvmaze or TvMazeProvider()
    al_client = anilist or AniListProvider()
    results: list[ShowCandidate] = []
    errors: list[str] = []

    for name, fn in (
        ("TVmaze", lambda: tv_client.search_shows(query)),
        ("AniList", lambda: al_client.search_shows(query)),
    ):
        try:
            results.extend(fn())
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            logger.warning("%s search failed for '%s': %s", name, query, exc)
            errors.append(f"{name}: {exc}")

    if not results and len(errors) == 2:
        raise RuntimeError(f"All schedule providers failed ({'; '.join(errors)})")

    results.sort(
        key=lambda c: (c.match_score, 1 if c.provider == "tvmaze" else 0),
        reverse=True,
    )
    return results
