"""Data models for qBittorrent search results, torrents, and destinations."""

from __future__ import annotations

from dataclasses import dataclass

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


@dataclass(frozen=True)
class Destination:
    """Configured download destination option."""

    key: str
    label: str
    path: str


@dataclass(frozen=True)
class SearchResult:
    """Normalized item from qBittorrent's search results endpoint."""

    file_name: str
    file_size: int
    seeders: int
    leechers: int
    file_url: str
    descr_link: str

    @classmethod
    def from_api(cls, raw: dict) -> SearchResult:
        """Build a SearchResult from a raw API dictionary."""
        return cls(
            file_name=str(raw.get("fileName") or "Unknown"),
            file_size=int(raw.get("fileSize") or 0),
            seeders=int(raw.get("nbSeeders") or 0),
            leechers=int(raw.get("nbLeechers") or 0),
            file_url=str(raw.get("fileUrl") or ""),
            descr_link=str(raw.get("descrLink") or ""),
        )

    @property
    def download_url(self) -> str:
        """Return the preferred download URL or fallback description link."""
        return self.file_url or self.descr_link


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
        return cls(
            hash=str(raw.get("hash") or ""),
            name=str(raw.get("name") or "Unknown"),
            size=size,
            downloaded=downloaded,
            progress=progress,
            dlspeed=int(raw.get("dlspeed") or 0),
            eta=int(raw.get("eta") if raw.get("eta") is not None else -1),
            state=str(raw.get("state") or "unknown"),
            ratio=float(raw.get("ratio") or 0.0),
            completion_on=int(raw.get("completion_on") or 0),
            save_path=str(raw.get("save_path") or ""),
        )

    @property
    def is_completed(self) -> bool:
        """Return True when the torrent has finished downloading."""
        return self.progress >= 1.0 or self.state in COMPLETED_STATES

    @property
    def is_downloading(self) -> bool:
        """Return True when the torrent is actively downloading or queued."""
        return not self.is_completed and self.state in DOWNLOADING_STATES
