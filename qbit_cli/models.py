"""Data models for qBittorrent search results, torrents, and destinations."""

from __future__ import annotations

import email.utils
import json
from dataclasses import dataclass, field
from datetime import datetime

PRIORITY_PROFILES: tuple[str, ...] = ("quality", "remux", "fast", "small")
DEFAULT_PRIORITY = "quality"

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
