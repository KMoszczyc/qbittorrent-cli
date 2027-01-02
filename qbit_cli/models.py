"""Data models for qBittorrent search results, torrents, and destinations."""

from __future__ import annotations

import email.utils
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

PRIORITY_PROFILES: tuple[str, ...] = ("quality", "remux", "fast", "small")
DEFAULT_PRIORITY = "quality"
DONE_ARCHIVE_SECONDS = 7 * 86400
FINALE_QUIET_SECONDS = 21 * 86400
SCHEDULE_REFRESH_SECONDS = 86400
LIVE_4K_PATIENCE_SECONDS = 18 * 3600
ANIME_DUB_PATIENCE_SECONDS = 6 * 3600

SAFE_TEXT_SUBTITLE_CODECS: frozenset[str] = frozenset(
    {"subrip", "srt", "webvtt", "mov_text"}
)

DOWNLOADING_STATES = frozenset(
    {
        "downloading",
        "metaDL",
        "forcedMetaDL",
        "stalledDL",
        "queuedDL",
        "checkingDL",
        "allocating",
        "forcedDL",
        "checkingResumeData",
    }
)

COMPLETED_STATES = frozenset(
    {
        "uploading",
        "stalledUP",
        "queuedUP",
        "pausedUP",
        "stoppedUP",
        "forcedUP",
        "checkingUP",
    }
)

FAILED_STATES = frozenset({"error", "missingFiles"})
METADATA_WAIT_STATES = frozenset({"metaDL", "forcedMetaDL"})


@dataclass(frozen=True)
class Destination:
    """Configured download destination option."""

    key: str
    label: str
    path: str


def _parse_pub_date(raw_val: object) -> int:
    """Normalize a raw tracker pubDate (Unix seconds/ms, float, ISO, or RFC-2822) to epoch seconds, or -1."""
    if raw_val in (None, "", -1, "-1", 0, "0") or isinstance(raw_val, bool):
        return -1
    if isinstance(raw_val, (int, float)):
        val = int(raw_val)
        if val <= 0:
            return -1
        return val // 1000 if val > 10_000_000_000 else val
    text = str(raw_val).strip()
    if not text:
        return -1
    try:
        val = int(float(text))
        if val <= 0:
            return -1
        return val // 1000 if val > 10_000_000_000 else val
    except ValueError:
        pass
    for parser in (datetime.fromisoformat, email.utils.parsedate_to_datetime):
        try:
            dt = parser(
                text.replace("Z", "+00:00")
                if parser is datetime.fromisoformat
                else text
            )
            ts = int(dt.timestamp())
            return ts if ts > 0 else -1
        except (ValueError, TypeError, OverflowError, OSError):
            continue
    return -1


@dataclass(frozen=True)
class SearchResult:
    """Normalized item from qBittorrent's search results endpoint."""

    file_name: str
    file_size: int
    seeders: int
    leechers: int
    file_url: str
    descr_link: str
    pub_date: int = -1
    engine_name: str = ""

    @classmethod
    def from_api(cls, raw: dict) -> SearchResult:
        """Build a SearchResult from a raw API dictionary."""
        raw_pub = raw.get("pubDate")
        if raw_pub is None:
            raw_pub = raw.get("pub_date")
        if raw_pub is None:
            raw_pub = raw.get("added")
        pub_date = _parse_pub_date(raw_pub)
        return cls(
            file_name=str(raw.get("fileName") or "Unknown"),
            file_size=int(raw.get("fileSize") or 0),
            seeders=int(raw.get("nbSeeders") or 0),
            leechers=int(raw.get("nbLeechers") or 0),
            file_url=str(raw.get("fileUrl") or ""),
            descr_link=str(raw.get("descrLink") or ""),
            pub_date=pub_date,
            engine_name=str(raw.get("engineName") or ""),
        )

    @property
    def download_url(self) -> str:
        """Return the preferred download URL or fallback description link."""
        return self.file_url or self.descr_link

    @property
    def use_plugin_downloader(self) -> bool:
        """Return True when qBittorrent should resolve this URL via its search plugin."""
        url = self.download_url
        return bool(self.engine_name and url and not url.lower().startswith("magnet:"))

    @property
    def is_plugin_error(self) -> bool:
        """Return True for synthetic plugin error rows (e.g., Jackett API key error)."""
        return self.seeders < 0 and self.file_size <= 0


@dataclass(frozen=True)
class TorrentInfo:
    """Normalized torrent status item from /api/v2/torrents/info."""

    hash: str
    name: str
    size: int
    downloaded: int
    progress: float
    dlspeed: int
    eta: int
    state: str
    ratio: float
    completion_on: int
    save_path: str
    num_seeds: int = 0
    num_complete: int = 0
    num_leechs: int = 0
    availability: float = -1.0
    has_metadata: bool = False
    magnet_uri: str = ""
    infohash_v1: str = ""
    content_path: str = ""

    @classmethod
    def from_api(cls, raw: dict) -> TorrentInfo:
        """Build a TorrentInfo from a raw /api/v2/torrents/info dictionary."""
        size = int(raw.get("size") or raw.get("total_size") or 0)
        progress = float(raw.get("progress") or 0.0)
        raw_completed = raw.get("completed")
        if raw_completed is None:
            raw_completed = raw.get("downloaded")
        downloaded = (
            int(raw_completed) if raw_completed is not None else round(size * progress)
        )
        state = str(raw.get("state") or "unknown")
        raw_avail = raw.get("availability")
        availability = float(raw_avail) if raw_avail is not None else -1.0
        raw_meta = raw.get("has_metadata")
        has_metadata = (
            bool(raw_meta)
            if raw_meta is not None
            else (size > 0 and state not in METADATA_WAIT_STATES)
        )
        return cls(
            hash=str(raw.get("hash") or ""),
            name=str(raw.get("name") or "Unknown"),
            size=size,
            downloaded=downloaded,
            progress=progress,
            dlspeed=int(raw.get("dlspeed") or 0),
            eta=int(raw.get("eta") if raw.get("eta") is not None else -1),
            state=state,
            ratio=float(raw.get("ratio") or 0.0),
            completion_on=int(raw.get("completion_on") or 0),
            save_path=str(raw.get("save_path") or ""),
            num_seeds=int(raw.get("num_seeds") or 0),
            num_complete=int(raw.get("num_complete") or 0),
            num_leechs=int(raw.get("num_leechs") or 0),
            availability=availability,
            has_metadata=has_metadata,
            magnet_uri=str(raw.get("magnet_uri") or ""),
            infohash_v1=str(raw.get("infohash_v1") or ""),
            content_path=str(raw.get("content_path") or ""),
        )

    @property
    def is_completed(self) -> bool:
        """Return True when the torrent has finished downloading."""
        return self.progress >= 1.0 or self.state in COMPLETED_STATES

    @property
    def is_downloading(self) -> bool:
        """Return True when the torrent is actively downloading or queued."""
        return not self.is_completed and self.state in DOWNLOADING_STATES

    @property
    def is_failed_state(self) -> bool:
        """Return True when the torrent is in an unrecoverable error state."""
        return self.state in FAILED_STATES

    @property
    def metadata_ready(self) -> bool:
        """Return True when torrent metadata has been resolved."""
        return self.has_metadata or (
            self.size > 0 and self.state not in METADATA_WAIT_STATES
        )

    @property
    def has_live_swarm(self) -> bool:
        """Return True when the torrent has metadata and at least one live seed/copy."""
        if self.is_failed_state:
            return False
        if self.is_completed:
            return True
        if not self.metadata_ready:
            return False
        return (
            self.num_seeds > 0
            or self.num_complete > 0
            or self.availability >= 1.0
            or self.dlspeed > 0
            or self.downloaded > 0
        )


@dataclass(frozen=True)
class ReleaseTraits:
    """Parsed technical attributes extracted from a release title."""

    resolution: str = ""
    hdr: str = ""
    bit_depth: str = "-"
    video_codec: str = ""
    audio_codec: str = ""
    has_dts: bool = False
    dts_only: bool = False
    source: str = ""
    edition: str = ""
    remastered: bool = False
    media_kind: str = "movie"
    is_junk: bool = False
    is_dual_audio: bool = False
    is_english_dub: bool = False

    def format_tags(self) -> str:
        """Render a compact summary badge for display in search tables."""
        tokens: list[str] = []
        if self.is_junk:
            tokens.append("JUNK")
        if self.resolution == "2160p":
            tokens.append("4K")
        elif self.resolution:
            tokens.append(self.resolution)
        if self.source == "REMUX":
            tokens.append("REMUX")
        if self.edition:
            tokens.append(self.edition)
        if self.remastered:
            tokens.append("RM")
        if self.hdr:
            tokens.append(self.hdr)
        if self.bit_depth != "-":
            tokens.append(self.bit_depth)
        if self.video_codec:
            tokens.append(self.video_codec)
        if self.dts_only:
            tokens.append("DTS!")
        elif self.audio_codec:
            tokens.append(self.audio_codec)
        if self.is_dual_audio:
            tokens.append("DUAL")
        elif self.is_english_dub:
            tokens.append("DUB")
        return " ".join(tokens) if tokens else "-"


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of post-queue torrent metadata and swarm verification."""

    ok: bool
    hashes: set[str]
    already_existed: bool = False
    reason: str = ""


@dataclass(frozen=True)
class AddTorrentResult:
    """Normalized response from POST /api/v2/torrents/add (legacy text or v5.2+ JSON)."""

    ok: bool
    added_hashes: tuple[str, ...] = ()
    success_count: int = 0
    pending_count: int = 0
    failure_count: int = 0
    conflict: bool = False
    reason: str = ""

    @classmethod
    def from_api(cls, raw: str) -> AddTorrentResult:
        """Parse a raw /api/v2/torrents/add response body from legacy or v5.2+ WebAPI.

        Args:
            raw: Raw response string (or extracted HTTP error body) from /torrents/add.

        Returns:
            Normalized AddTorrentResult with status, hashes, counts, and failure reason.
        """
        text = raw.strip()
        if not text:
            return cls(ok=False, reason="qBittorrent response: (empty)")
        upper = text.upper()
        if upper == "OK.":
            return cls(ok=True, success_count=1)
        if upper == "CONFLICT" or upper.startswith("HTTP 409"):
            return cls(
                ok=False,
                conflict=True,
                reason=f"qBittorrent response: {text}",
            )
        if text.startswith("{"):
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, dict) and any(
                key in payload
                for key in (
                    "success_count",
                    "pending_count",
                    "failure_count",
                    "added_torrent_ids",
                )
            ):
                try:
                    success_count = int(payload.get("success_count") or 0)
                    pending_count = int(payload.get("pending_count") or 0)
                    failure_count = int(payload.get("failure_count") or 0)
                except (TypeError, ValueError):
                    return cls(ok=False, reason=f"qBittorrent response: {text}")
                raw_ids = payload.get("added_torrent_ids")
                added_hashes = (
                    tuple(
                        str(item).strip().lower()
                        for item in raw_ids
                        if str(item).strip()
                    )
                    if isinstance(raw_ids, list)
                    else ()
                )
                if success_count > 0 or pending_count > 0:
                    return cls(
                        ok=True,
                        added_hashes=added_hashes,
                        success_count=success_count,
                        pending_count=pending_count,
                        failure_count=failure_count,
                    )
                reason = (
                    f"qBittorrent rejected torrent (failures: {failure_count})"
                    if failure_count > 0
                    else f"qBittorrent response: {text}"
                )
                return cls(
                    ok=False,
                    added_hashes=added_hashes,
                    success_count=success_count,
                    pending_count=pending_count,
                    failure_count=failure_count,
                    conflict=failure_count > 0,
                    reason=reason,
                )
        return cls(ok=False, reason=f"qBittorrent response: {text}")


@dataclass(frozen=True)
class SubtitleTrack:
    """Embedded subtitle stream metadata reported by ffprobe."""

    codec: str
    language: str
    forced: bool = False
    hearing_impaired: bool = False
    title: str = ""

    @property
    def is_safe_text(self) -> bool:
        """Return True when the track is a plain-text codec safe for direct play."""
        return self.codec.lower() in SAFE_TEXT_SUBTITLE_CODECS


@dataclass(frozen=True)
class VideoMediaInfo:
    """Parsed metadata, hashes, and embedded tracks for a video file."""

    path: str
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    release_group: str = ""
    traits: ReleaseTraits = field(default_factory=ReleaseTraits)
    fps: float = 23.976
    embedded_tracks: tuple[SubtitleTrack, ...] = ()
    os_hash: str = ""
    napi_hash: str = ""
    file_size: int = 0

    @property
    def is_episode(self) -> bool:
        """Return True when both season and episode numbers were parsed."""
        return self.season is not None and self.episode is not None


@dataclass(frozen=True)
class SubtitleCandidate:
    """Ranked subtitle candidate returned by a subtitle provider."""

    provider: str
    language: str
    release_name: str
    download_id: str
    match_tier: str = "title"
    score: int = 0
    hearing_impaired: bool = False
    forced: bool = False
    is_season_pack: bool = False
    download_count: int = 0
    extra: tuple[tuple[str, str], ...] = ()

    def extra_dict(self) -> dict[str, str]:
        """Return provider-specific extra metadata as a plain dictionary."""
        return dict(self.extra)


@dataclass(frozen=True)
class SubtitleDownloadResult:
    """Outcome record for a single (video, language) subtitle operation."""

    video_path: str
    language: str
    status: str
    provider: str = ""
    saved_path: str = ""
    match_tier: str = ""
    hearing_impaired: bool = False
    warning: str = ""
    error: str = ""


@dataclass(frozen=True)
class CheckResult:
    """Outcome of a single connectivity or dependency check."""

    name: str
    status: str  # "ok", "skip", "warn", "error"
    detail: str = ""


@dataclass(frozen=True)
class TvInfo:
    """Parsed TV series classification and season/episode numbers from a title."""

    kind: str = "other"  # "complete", "season", "episode", "other"
    seasons: tuple[int, ...] = ()
    episodes: tuple[int, ...] = ()
    is_complete_series: bool = False

    @property
    def is_tv(self) -> bool:
        """Return True when the release represents a TV episode, season, or series."""
        return self.kind != "other"

    def label(self) -> str:
        """Render a compact season/episode coverage label."""
        if self.kind == "complete":
            if len(self.seasons) >= 2:
                contiguous = self.seasons == tuple(
                    range(self.seasons[0], self.seasons[-1] + 1)
                )
                if contiguous:
                    return f"S{self.seasons[0]:02d}-S{self.seasons[-1]:02d}"
                return ",".join(f"S{s:02d}" for s in self.seasons)
            return "Complete"
        if self.kind == "season":
            return f"S{self.seasons[0]:02d}" if self.seasons else "Season"
        if self.kind == "episode":
            if len(self.episodes) >= 2:
                contiguous = self.episodes == tuple(
                    range(self.episodes[0], self.episodes[-1] + 1)
                )
                if contiguous:
                    return f"E{self.episodes[0]:02d}-E{self.episodes[-1]:02d}"
                return ",".join(f"E{e:02d}" for e in self.episodes)
            if len(self.episodes) == 1:
                return f"E{self.episodes[0]:02d}"
            return "Ep"
        return ""


@dataclass(frozen=True)
class TvScope:
    """Normalized TV targeting scope derived from CLI flags and query hints."""

    seasons: tuple[int, ...] | None = None
    all_seasons: bool = False
    episodes: tuple[int, ...] | None = None
    prefer_episodes: bool = False
    explicit: bool = False


@dataclass(frozen=True)
class PlanSlot:
    """Single download slot within a TV plan with ordered fallback candidates."""

    label: str
    candidates: tuple[SearchResult, ...]

    @property
    def primary(self) -> SearchResult:
        """Return the top-ranked candidate for this slot."""
        return self.candidates[0]


@dataclass(frozen=True)
class TvPlan:
    """Actionable single- or multi-torrent download plan for TV results."""

    plan_id: str
    title: str
    kind: str  # "all", "pack", "episodes"
    slots: tuple[PlanSlot, ...]
    coverage_label: str
    missing_episodes: tuple[int, ...] = ()
    tags_summary: str = "-"
    total_size: int = 0
    min_seeders: int = 0
    warning: str = ""

    @property
    def torrents(self) -> list[SearchResult]:
        """Return primary SearchResult entries for every slot in the plan."""
        return [slot.primary for slot in self.slots]

    @property
    def is_multi(self) -> bool:
        """Return True when the plan queues more than one torrent."""
        return len(self.slots) > 1


@dataclass(frozen=True)
class TvCatalog:
    """Grouped TV search results and synthesized Quick Plans."""

    complete_packs: tuple[SearchResult, ...] = ()
    season_packs: dict[int, tuple[SearchResult, ...]] = field(default_factory=dict)
    episodes_by_season: dict[int, tuple[SearchResult, ...]] = field(
        default_factory=dict
    )
    other_results: tuple[SearchResult, ...] = ()
    detected_seasons: tuple[int, ...] = ()
    plans: tuple[TvPlan, ...] = ()
    is_tv: bool = False
    single_episode: bool = False


@dataclass(frozen=True)
class SelectionAction:
    """Parsed user input from the interactive search prompt."""

    kind: str  # "quit", "raw", "plan", "indices", "invalid"
    plan_id: str = ""
    indices: tuple[int, ...] = ()


@dataclass(frozen=True)
class ShowCandidate:
    """A normalized TV or anime show candidate returned by a schedule provider."""

    provider: str
    provider_id: str
    title: str
    aliases: tuple[str, ...] = ()
    year: int | None = None
    is_anime: bool = False
    status: str = ""
    network: str = ""
    seasons_available: tuple[int, ...] = ()
    default_season: int = 1
    match_score: float = 0.0


@dataclass(frozen=True)
class EpisodeSchedule:
    """Scheduled episode metadata returned by a TV or anime provider."""

    season: int
    episode: int
    title: str = ""
    airstamp: float | None = None
    airdate: str = ""
    absolute_episode: int | None = None


def _opt_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _opt_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass
class TrackedEpisode:
    """Persistent state for a single tracked episode within a season."""

    episode: int
    title: str = ""
    airstamp: float | None = None
    airdate: str = ""
    state: str = "upcoming"
    attempts: int = 0
    next_check_at: float | None = None
    first_fallback_seen_at: float | None = None
    downloaded_hash: str = ""
    downloaded_name: str = ""
    downloaded_res: str = ""
    absolute_episode: int | None = None

    def is_terminal(self) -> bool:
        """Return True when no further searches are needed for this episode."""
        return self.state in {"downloaded", "skipped_existing"}

    def is_aired(self, now: float) -> bool:
        """Return True if the episode has aired or is active for unscheduled probing."""
        if self.airstamp is not None:
            return self.airstamp <= now
        return self.state != "upcoming"

    def is_due(self, now: float) -> bool:
        """Return True when this episode should be searched on the current tick."""
        if self.is_terminal():
            return False
        if not self.is_aired(now):
            return False
        return self.next_check_at is None or self.next_check_at <= now

    def to_dict(self) -> dict[str, object]:
        """Serialize episode state to a JSON-compatible dictionary."""
        return {
            "episode": self.episode,
            "title": self.title,
            "airstamp": self.airstamp,
            "airdate": self.airdate,
            "state": self.state,
            "attempts": self.attempts,
            "next_check_at": self.next_check_at,
            "first_fallback_seen_at": self.first_fallback_seen_at,
            "downloaded_hash": self.downloaded_hash,
            "downloaded_name": self.downloaded_name,
            "downloaded_res": self.downloaded_res,
            "absolute_episode": self.absolute_episode,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> TrackedEpisode:
        """Deserialize episode state from a dictionary."""
        return cls(
            episode=int(data["episode"]),
            title=str(data.get("title") or ""),
            airstamp=_opt_float(data.get("airstamp")),
            airdate=str(data.get("airdate") or ""),
            state=str(data.get("state") or "upcoming"),
            attempts=int(data.get("attempts") or 0),
            next_check_at=_opt_float(data.get("next_check_at")),
            first_fallback_seen_at=_opt_float(data.get("first_fallback_seen_at")),
            downloaded_hash=str(data.get("downloaded_hash") or ""),
            downloaded_name=str(data.get("downloaded_name") or ""),
            downloaded_res=str(data.get("downloaded_res") or ""),
            absolute_episode=_opt_int(data.get("absolute_episode")),
        )


@dataclass
class TrackedSeason:
    """Persistent state for a single tracked TV or anime season."""

    track_id: int
    title: str
    season: int
    provider: str
    provider_id: str
    save_path: str
    aliases: tuple[str, ...] = ()
    is_anime: bool = False
    expects_4k: bool | None = None
    res_override: str | None = None
    dub_only: bool = False
    priority: str = DEFAULT_PRIORITY
    status: str = "active"
    created_at: float = 0.0
    completed_at: float | None = None
    last_schedule_sync_at: float = 0.0
    provider_ended: bool = False
    episodes: dict[int, TrackedEpisode] = field(default_factory=dict)

    def effective_expects_4k(self) -> bool:
        """Return whether this season should wait for 2160p before falling back to 1080p."""
        if self.res_override == "2160p":
            return True
        if self.res_override == "1080p" or self.is_anime:
            return False
        return True if self.expects_4k is None else bool(self.expects_4k)

    def update_adaptive_4k(self) -> None:
        """Learn whether a brand-new live-action season releases in 4K or 1080p only."""
        if self.is_anime or self.res_override is not None:
            return
        downloaded = [ep for ep in self.episodes.values() if ep.state == "downloaded"]
        if any(ep.downloaded_res == "2160p" for ep in downloaded):
            self.expects_4k = True
            return
        if self.expects_4k is None and len(downloaded) >= 2:
            if all(ep.downloaded_res == "1080p" for ep in downloaded):
                ep1 = self.episodes.get(1)
                ep2 = self.episodes.get(2)
                if (
                    ep1 is not None
                    and ep2 is not None
                    and ep1.state == "downloaded"
                    and ep2.state == "downloaded"
                ) or len(downloaded) >= 2:
                    self.expects_4k = False

    def needs_schedule_refresh(self, now: float) -> bool:
        """Return True when the provider schedule is stale (>24h old)."""
        return (
            self.status == "active"
            and self.provider != "unscheduled"
            and (now - self.last_schedule_sync_at) >= SCHEDULE_REFRESH_SECONDS
        )

    def due_episodes(self, now: float) -> list[TrackedEpisode]:
        """Return all episodes due for searching, ordered by episode number."""
        return [
            self.episodes[num]
            for num in sorted(self.episodes)
            if self.episodes[num].is_due(now)
        ]

    def progress_counts(self) -> tuple[int, int]:
        """Return (completed_or_skipped_count, total_episode_count)."""
        total = len(self.episodes)
        done = sum(1 for ep in self.episodes.values() if ep.is_terminal())
        return done, total

    def next_upcoming_episode(self, now: float) -> TrackedEpisode | None:
        """Return the earliest non-terminal upcoming episode by airstamp then number."""
        pending = [ep for ep in self.episodes.values() if not ep.is_terminal()]
        if not pending:
            return None
        future = [ep for ep in pending if ep.airstamp is not None and ep.airstamp > now]
        if future:
            return min(future, key=lambda ep: (ep.airstamp or 0.0, ep.episode))
        return min(
            pending,
            key=lambda ep: (
                ep.airstamp if ep.airstamp is not None else float("inf"),
                ep.episode,
            ),
        )

    def is_visible_by_default(self, now: float) -> bool:
        """Return True if active or completed within the 7-day archive window."""
        if self.status == "active":
            return True
        if self.completed_at is None:
            return False
        return (now - self.completed_at) <= DONE_ARCHIVE_SECONDS

    def refresh_completion_status(self, now: float) -> bool:
        """Mark the season completed when all episodes are terminal and finale settled."""
        if not self.episodes or any(
            not ep.is_terminal() for ep in self.episodes.values()
        ):
            self.status = "active"
            self.completed_at = None
            return False

        if self.provider_ended:
            self.status = "completed"
            self.completed_at = self.completed_at or now
            return True

        has_future_or_tba = any(
            ep.airstamp is None or ep.airstamp > now for ep in self.episodes.values()
        )
        if has_future_or_tba:
            return False

        max_airstamp = max((ep.airstamp or 0.0) for ep in self.episodes.values())
        if max_airstamp > 0.0 and (now - max_airstamp) >= FINALE_QUIET_SECONDS:
            self.status = "completed"
            self.completed_at = self.completed_at or now
            return True
        return False

    def merge_schedule(
        self,
        schedule: Iterable[EpisodeSchedule],
        provider_ended: bool,
        now: float,
    ) -> None:
        """Merge fresh provider schedule entries, resetting delayed episodes if needed."""
        self.provider_ended = provider_ended
        self.last_schedule_sync_at = now
        for item in schedule:
            existing = self.episodes.get(item.episode)
            if existing is None:
                self.episodes[item.episode] = TrackedEpisode(
                    episode=item.episode,
                    title=item.title,
                    airstamp=item.airstamp,
                    airdate=item.airdate,
                    absolute_episode=item.absolute_episode,
                )
                if self.status == "completed":
                    self.status = "active"
                    self.completed_at = None
                continue
            if existing.is_terminal():
                continue
            existing.title = item.title or existing.title
            existing.airdate = item.airdate or existing.airdate
            if item.absolute_episode is not None:
                existing.absolute_episode = item.absolute_episode
            if item.airstamp is not None and item.airstamp > now:
                existing.state = "upcoming"
                existing.attempts = 0
                existing.next_check_at = None
                existing.first_fallback_seen_at = None
            existing.airstamp = item.airstamp

    def to_dict(self) -> dict[str, object]:
        """Serialize this tracked season to a JSON-compatible dictionary."""
        return {
            "track_id": self.track_id,
            "title": self.title,
            "season": self.season,
            "provider": self.provider,
            "provider_id": self.provider_id,
            "save_path": self.save_path,
            "aliases": list(self.aliases),
            "is_anime": self.is_anime,
            "expects_4k": self.expects_4k,
            "res_override": self.res_override,
            "dub_only": self.dub_only,
            "priority": self.priority,
            "status": self.status,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "last_schedule_sync_at": self.last_schedule_sync_at,
            "provider_ended": self.provider_ended,
            "episodes": {
                str(num): self.episodes[num].to_dict() for num in sorted(self.episodes)
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> TrackedSeason:
        """Deserialize a tracked season from a JSON dictionary."""
        raw_eps = data.get("episodes") or {}
        episodes: dict[int, TrackedEpisode] = {}
        if isinstance(raw_eps, Mapping):
            for key, val in raw_eps.items():
                if isinstance(val, Mapping):
                    ep = TrackedEpisode.from_dict(val)
                    episodes[int(key)] = ep
        raw_aliases = data.get("aliases") or ()
        aliases = (
            tuple(str(a) for a in raw_aliases if str(a).strip())
            if isinstance(raw_aliases, (list, tuple))
            else ()
        )
        expects_raw = data.get("expects_4k")
        expects_4k = bool(expects_raw) if isinstance(expects_raw, bool) else None
        res_raw = data.get("res_override")
        res_override = str(res_raw) if res_raw in {"2160p", "1080p"} else None
        return cls(
            track_id=int(data["track_id"]),
            title=str(data["title"]),
            season=int(data["season"]),
            provider=str(data.get("provider") or "tvmaze"),
            provider_id=str(data.get("provider_id") or ""),
            save_path=str(data.get("save_path") or ""),
            aliases=aliases,
            is_anime=bool(data.get("is_anime", False)),
            expects_4k=expects_4k,
            res_override=res_override,
            dub_only=bool(data.get("dub_only", False)),
            priority=str(data.get("priority") or DEFAULT_PRIORITY),
            status=str(data.get("status") or "active"),
            created_at=float(data.get("created_at") or 0.0),
            completed_at=_opt_float(data.get("completed_at")),
            last_schedule_sync_at=float(data.get("last_schedule_sync_at") or 0.0),
            provider_ended=bool(data.get("provider_ended", False)),
            episodes=episodes,
        )
