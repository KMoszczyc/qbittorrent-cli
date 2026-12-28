"""Media discovery, ffprobe inspection, hashing, and metadata parsing for qsubs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import subprocess
from dataclasses import replace

from qbit_cli.models import (
    Destination,
    SubtitleDownloadResult,
    SubtitleTrack,
    VideoMediaInfo,
)
from qbit_cli.scoring import parse_release_traits

VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".webm"}
)
IGNORED_DIR_NAMES: frozenset[str] = frozenset(
    {
        "sample",
        "samples",
        "extras",
        "extra",
        "featurettes",
        "trailers",
        "trailer",
        "behind the scenes",
        "deleted scenes",
    }
)
SAMPLE_NAME_RE = re.compile(
    r"(?i)(?:^|[\s._\-\[\(])(?:sample|trailer)(?:$|[\s._\-\]\)])"
)
_EPISODE_RE = re.compile(
    r"(?i)(?:^|[\s._\-\[])S(\d{1,2})[\s._\-]?E(\d{1,3})(?=$|[\s._\-\]])"
)
_EPISODE_ALT_RE = re.compile(r"(?i)(?:^|[\s._\-\[])(\d{1,2})x(\d{2,3})(?=$|[\s._\-\]])")
_YEAR_RE = re.compile(r"(?:^|[\s._\-\(\[])((?:19|20)\d{2})(?=$|[\s._\-\)\]])")
_TECH_BOUNDARY_RE = re.compile(
    r"(?i)(?:^|[\s._\-\[\(])"
    r"(?:2160p|1080p|720p|480p|4k|uhd|hdr10\+?|hdr|dv|dovi|hlg|"
    r"bluray|blu-ray|bdrip|brrip|remux|web-?dl|webrip|web|hdtv|"
    r"x265|h\.?265|hevc|x264|h\.?264|av1|10bit|8bit|aac|ac3|eac3|ddp?|dts|truehd|flac|opus|"
    r"extended|director'?s\.?cut|theatrical|unrated|remastered|imax|repack|proper)"
    r"(?=$|[\s._\-\]\)])"
)
_GROUP_IGNORE_TOKENS: frozenset[str] = frozenset(
    {
        "x265",
        "h265",
        "hevc",
        "x264",
        "h264",
        "av1",
        "web-dl",
        "webdl",
        "webrip",
        "bluray",
        "blu-ray",
        "bdrip",
        "remux",
        "hdtv",
        "hdr",
        "hdr10",
        "hdr10+",
        "dv",
        "dovi",
        "10bit",
        "8bit",
        "dts",
        "dts-hd",
        "truehd",
        "eac3",
        "ac3",
        "aac",
        "flac",
        "ddp5.1",
        "dd5.1",
        "2160p",
        "1080p",
        "720p",
        "480p",
        "repack",
        "proper",
        "extended",
        "remastered",
        "internal",
        "dl",
        "hd",
        "ray",
        "ma",
    }
)
_OS_HASH_CHUNK_BYTES = 65536
_NAPI_HASH_BYTES = 10 * 1024 * 1024

LANGUAGE_ALIASES: dict[str, str] = {
    "en": "en",
    "eng": "en",
    "english": "en",
    "pl": "pl",
    "pol": "pl",
    "polish": "pl",
    "polski": "pl",
    "de": "de",
    "deu": "de",
    "ger": "de",
    "german": "de",
    "fr": "fr",
    "fra": "fr",
    "fre": "fr",
    "french": "fr",
    "es": "es",
    "spa": "es",
    "spanish": "es",
    "it": "it",
    "ita": "it",
    "italian": "it",
    "ru": "ru",
    "rus": "ru",
    "russian": "ru",
    "uk": "uk",
    "ukr": "uk",
    "ukrainian": "uk",
    "cs": "cs",
    "ces": "cs",
    "cze": "cs",
    "czech": "cs",
}

_SIDECAR_LANG_TAGS: dict[str, tuple[str, ...]] = {
    "en": ("en", "eng"),
    "pl": ("pl", "pol"),
    "de": ("de", "deu", "ger"),
    "fr": ("fr", "fra", "fre"),
    "es": ("es", "spa"),
    "it": ("it", "ita"),
    "ru": ("ru", "rus"),
    "uk": ("uk", "ukr"),
    "cs": ("cs", "ces", "cze"),
}


def normalize_language_code(raw: str) -> str:
    """Map ISO 639-1/639-2 codes, region tags, or language names to ISO 639-1."""
    cleaned = raw.strip().lower()
    if not cleaned:
        return ""
    if cleaned in LANGUAGE_ALIASES:
        return LANGUAGE_ALIASES[cleaned]
    base = cleaned.replace("_", "-").split("-", 1)[0]
    return LANGUAGE_ALIASES.get(base, base)


def discover_video_files(target_path: str) -> list[str]:
    """Find video files at a path, skipping extras/sample folders and clips."""
    if not target_path or not os.path.exists(target_path):
        return []
    abs_target = os.path.abspath(target_path)
    if os.path.isfile(abs_target):
        ext = os.path.splitext(abs_target)[1].lower()
        return [abs_target] if ext in VIDEO_EXTENSIONS else []

    all_videos: list[str] = []
    non_sample_videos: list[str] = []
    for root, dirs, files in os.walk(abs_target):
        dirs[:] = sorted(d for d in dirs if d.lower() not in IGNORED_DIR_NAMES)
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext not in VIDEO_EXTENSIONS:
                continue
            full_path = os.path.join(root, fname)
            all_videos.append(full_path)
            if not SAMPLE_NAME_RE.search(os.path.splitext(fname)[0]):
                non_sample_videos.append(full_path)
    if non_sample_videos:
        return non_sample_videos
    return all_videos


def _normalize_slash_path(path: str) -> str:
    text = path.strip().replace("\\", "/")
    while "//" in text and not text.startswith("//"):
        text = text.replace("//", "/")
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def is_within_destinations(
    path: str,
    destinations: dict[str, Destination],
) -> bool:
    """Return True when path resides inside any configured destination folder."""
    if not path or not destinations:
        return False
    norm_path = _normalize_slash_path(path)
    is_posix_like = norm_path.startswith("/")
    for dest in destinations.values():
        norm_dest = _normalize_slash_path(dest.path)
        if not norm_dest:
            continue
        if is_posix_like and norm_dest.startswith("/"):
            if norm_path == norm_dest or norm_path.startswith(f"{norm_dest}/"):
                return True
            continue
        try:
            abs_p = os.path.normcase(os.path.abspath(path))
            abs_d = os.path.normcase(os.path.abspath(dest.path))
            if os.path.commonpath([abs_p, abs_d]) == abs_d:
                return True
        except ValueError:
            continue
    return False


def compute_opensubtitles_hash(path: str) -> tuple[str, int]:
    """Compute the standard 64-bit OpenSubtitles moviehash and file size."""
    file_size = os.path.getsize(path)
    if file_size < _OS_HASH_CHUNK_BYTES * 2:
        return "", file_size
    total = file_size
    chunk_count = _OS_HASH_CHUNK_BYTES // 8
    with open(path, "rb") as handle:
        head = handle.read(_OS_HASH_CHUNK_BYTES)
        handle.seek(file_size - _OS_HASH_CHUNK_BYTES)
        tail = handle.read(_OS_HASH_CHUNK_BYTES)
    for buf in (head, tail):
        for val in struct.unpack(f"<{chunk_count}Q", buf):
            total = (total + val) & 0xFFFFFFFFFFFFFFFF
    return f"{total:016x}", file_size


def compute_napiprojekt_hash(path: str) -> str:
    """Compute the NapiProjekt hash (MD5 of the first 10 MiB of the video)."""
    if os.path.getsize(path) == 0:
        return ""
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        digest.update(handle.read(_NAPI_HASH_BYTES))
    return digest.hexdigest()


def parse_frame_rate(raw: str) -> float:
    """Parse an ffprobe frame-rate string such as '24000/1001' or '25'."""
    text = (raw or "").strip()
    if not text:
        return 23.976
    try:
        if "/" in text:
            num_s, den_s = text.split("/", 1)
            den = float(den_s)
            if den <= 0:
                return 23.976
            fps = float(num_s) / den
        else:
            fps = float(text)
    except ValueError:
        return 23.976
    if fps <= 0 or fps > 120:
        return 23.976
    return round(fps, 3)


def probe_video_subtitles(
    path: str,
    ffprobe_bin: str = "ffprobe",
) -> tuple[tuple[SubtitleTrack, ...], float]:
    """Inspect embedded subtitle streams and FPS using ffprobe (graceful fallback)."""
    try:
        proc = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_streams",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return (), 23.976
    if proc.returncode != 0 or not proc.stdout.strip():
        return (), 23.976
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return (), 23.976

    streams = payload.get("streams")
    if not isinstance(streams, list):
        return (), 23.976

    fps = 23.976
    fps_found = False
    tracks: list[SubtitleTrack] = []
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        codec_type = str(stream.get("codec_type") or "").lower()
        if codec_type == "video" and not fps_found:
            rate_str = str(
                stream.get("avg_frame_rate") or stream.get("r_frame_rate") or ""
            )
            parsed = parse_frame_rate(rate_str)
            if rate_str and rate_str != "0/0":
                fps = parsed
                fps_found = True
        elif codec_type == "subtitle":
            tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
            disp = (
                stream.get("disposition")
                if isinstance(stream.get("disposition"), dict)
                else {}
            )
            codec = str(stream.get("codec_name") or "").lower()
            lang = normalize_language_code(str(tags.get("language") or ""))
            title = str(tags.get("title") or "")
            forced = bool(disp.get("forced")) or "forced" in title.lower()
            hi = (
                bool(disp.get("hearing_impaired"))
                or "sdh" in title.lower()
                or "hearing impaired" in title.lower()
            )
            tracks.append(
                SubtitleTrack(
                    codec=codec,
                    language=lang,
                    forced=forced,
                    hearing_impaired=hi,
                    title=title,
                )
            )
    return tuple(tracks), fps


def extract_release_group(stem: str) -> str:
    """Extract a trailing release group name from a release filename stem."""
    cleaned = stem.strip()
    if "-" not in cleaned:
        return ""
    candidate = cleaned.rsplit("-", 1)[-1].strip()
    candidate = re.sub(r"[\[\]\(\)]", "", candidate).strip()
    if not candidate or len(candidate) > 24:
        return ""
    if " " in candidate:
        return ""
    if candidate.lower() in _GROUP_IGNORE_TOKENS:
        return ""
    if not re.match(r"^[A-Za-z0-9._]+$", candidate):
        return ""
    return candidate


def _extract_title(raw_name: str, stop_positions: list[int]) -> str:
    end = min((pos for pos in stop_positions if pos > 0), default=len(raw_name))
    prefix = raw_name[:end]
    prefix = re.sub(r"[._]+", " ", prefix)
    prefix = re.sub(r"[\[\]\(\)]+", " ", prefix)
    prefix = re.sub(r"\s*-\s*$", "", prefix)
    prefix = re.sub(r"\s+", " ", prefix).strip(" -.")
    return prefix or raw_name


def parse_video_metadata(
    path: str,
    *,
    probe: bool = True,
    compute_hashes: bool = True,
    ffprobe_bin: str = "ffprobe",
) -> VideoMediaInfo:
    """Parse release metadata, embedded subtitle tracks, and hashes for a video."""
    stem = os.path.splitext(os.path.basename(path))[0]
    parent_name = os.path.basename(os.path.dirname(path))

    ep_match = _EPISODE_RE.search(stem) or _EPISODE_ALT_RE.search(stem)
    season: int | None = None
    episode: int | None = None
    stop_positions: list[int] = []
    if ep_match:
        season = int(ep_match.group(1))
        episode = int(ep_match.group(2))
        stop_positions.append(ep_match.start())

    year_match = _YEAR_RE.search(stem)
    if not year_match and parent_name:
        year_match = _YEAR_RE.search(parent_name)
    year = int(year_match.group(1)) if year_match else None
    if year_match and year_match.string == stem:
        stop_positions.append(year_match.start())

    tech_match = _TECH_BOUNDARY_RE.search(stem)
    if tech_match:
        stop_positions.append(tech_match.start())

    title = _extract_title(stem, stop_positions)
    release_group = extract_release_group(stem) or extract_release_group(parent_name)
    traits_source = f"{stem} {parent_name}".strip() if parent_name else stem
    traits = parse_release_traits(traits_source)

    embedded_tracks: tuple[SubtitleTrack, ...] = ()
    fps = 23.976
    os_hash = ""
    napi_hash = ""
    file_size = 0
    if os.path.isfile(path):
        if probe:
            embedded_tracks, fps = probe_video_subtitles(path, ffprobe_bin=ffprobe_bin)
        if compute_hashes:
            os_hash, file_size = compute_opensubtitles_hash(path)
            napi_hash = compute_napiprojekt_hash(path)
        else:
            file_size = os.path.getsize(path)

    return VideoMediaInfo(
        path=path,
        title=title,
        year=year,
        season=season,
        episode=episode,
        release_group=release_group,
        traits=traits,
        fps=fps,
        embedded_tracks=embedded_tracks,
        os_hash=os_hash,
        napi_hash=napi_hash,
        file_size=file_size,
    )


def find_existing_sidecar(video_path: str, lang: str) -> str | None:
    """Return the path of an existing sidecar SRT for lang, or None."""
    norm_lang = normalize_language_code(lang)
    tags = _SIDECAR_LANG_TAGS.get(norm_lang, (norm_lang,))
    base_no_ext = os.path.splitext(video_path)[0]
    for tag in tags:
        for suffix in (f".{tag}.srt", f".{tag}.sdh.srt", f".{tag}.hi.srt"):
            candidate = f"{base_no_ext}{suffix}"
            if os.path.isfile(candidate):
                return candidate
    return None


def check_sidecars_for_languages(
    video_path: str,
    requested_langs: tuple[str, ...],
    *,
    force: bool = False,
) -> tuple[list[str], list[SubtitleDownloadResult]]:
    """Separate languages with existing sidecars from those still needing inspection."""
    remaining: list[str] = []
    skipped: list[SubtitleDownloadResult] = []
    for raw_lang in requested_langs:
        lang = normalize_language_code(raw_lang)
        if not lang:
            continue
        if force:
            remaining.append(lang)
            continue
        existing = find_existing_sidecar(video_path, lang)
        if existing is not None:
            skipped.append(
                SubtitleDownloadResult(
                    video_path=video_path,
                    language=lang,
                    status="skipped_sidecar",
                    saved_path=existing,
                )
            )
            continue
        remaining.append(lang)
    return remaining, skipped


def filter_embedded_languages(
    video: VideoMediaInfo,
    candidate_langs: list[str] | tuple[str, ...],
    *,
    force: bool = False,
) -> tuple[list[str], list[SubtitleDownloadResult]]:
    """Filter out languages already covered by safe non-forced embedded text tracks."""
    if force:
        return [
            lang
            for raw_lang in candidate_langs
            if (lang := normalize_language_code(raw_lang))
        ], []
    needed: list[str] = []
    skipped: list[SubtitleDownloadResult] = []
    for raw_lang in candidate_langs:
        lang = normalize_language_code(raw_lang)
        if not lang:
            continue
        has_safe_embedded = any(
            track.language == lang and not track.forced and track.is_safe_text
            for track in video.embedded_tracks
        )
        if has_safe_embedded:
            skipped.append(
                SubtitleDownloadResult(
                    video_path=video.path,
                    language=lang,
                    status="skipped_embedded",
                )
            )
            continue
        needed.append(lang)
    return needed, skipped


def determine_needed_languages(
    video: VideoMediaInfo,
    requested_langs: tuple[str, ...],
    *,
    force: bool = False,
) -> tuple[list[str], list[SubtitleDownloadResult]]:
    """Determine which languages need downloading vs can be skipped."""
    remaining, sidecar_skipped = check_sidecars_for_languages(
        video.path, requested_langs, force=force
    )
    needed, embedded_skipped = filter_embedded_languages(video, remaining, force=force)
    return needed, sidecar_skipped + embedded_skipped


def enrich_video_hashes(
    info: VideoMediaInfo,
    *,
    need_os_hash: bool = True,
    need_napi_hash: bool = False,
) -> VideoMediaInfo:
    """Compute requested subtitle hashes lazily for an existing video file."""
    if not os.path.isfile(info.path):
        return info
    os_hash = info.os_hash
    napi_hash = info.napi_hash
    file_size = info.file_size
    if need_os_hash and not os_hash:
        os_hash, file_size = compute_opensubtitles_hash(info.path)
    elif file_size == 0:
        file_size = os.path.getsize(info.path)
    if need_napi_hash and not napi_hash:
        napi_hash = compute_napiprojekt_hash(info.path)
    return replace(info, os_hash=os_hash, napi_hash=napi_hash, file_size=file_size)
