"""Subtitle encoding detection, format conversion to UTF-8 SRT, and zip extraction."""

from __future__ import annotations

import io
import os
import re
import zipfile

from qbit_cli.models import VideoMediaInfo

_SRT_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3}\s*-->\s*\d{2}:\d{2}:\d{2},\d{3}")
_VTT_TIME_RE = re.compile(
    r"^(?:\d{2}:)?\d{2}:\d{2}\.\d{3}\s*-->\s*(?:\d{2}:)?\d{2}:\d{2}\.\d{3}"
)
_MPL2_LINE_RE = re.compile(r"^\[(\d+)\]\[(\d+)\](.*)$")
_MICRODVD_LINE_RE = re.compile(r"^\{(\d+)\}\{(\d+)\}(.*)$")
_TMPLAYER_LINE_RE = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})[:=](.*)$")
_SUBTITLE_EXTS: frozenset[str] = frozenset({".srt", ".vtt", ".txt", ".sub"})
_EXT_PRIORITY: dict[str, int] = {".srt": 40, ".vtt": 25, ".txt": 20, ".sub": 10}


def decode_subtitle_bytes(raw: bytes, language: str = "en") -> str:
    """Decode raw subtitle bytes to Unicode, prioritizing CP1250 for Polish."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    encodings: tuple[str, ...] = (
        ("utf-8", "cp1250", "iso-8859-2", "latin-1")
        if language.lower() == "pl"
        else ("utf-8", "cp1252", "cp1250", "latin-1")
    )
    for enc in encodings:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def detect_subtitle_format(text: str) -> str:
    """Identify subtitle format from the first non-empty lines of text."""
    lines = [
        line.strip()
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    ]
    if not lines:
        return "unknown"
    if lines[0].upper().startswith("WEBVTT"):
        return "vtt"
    sample = lines[:12]
    if any(_SRT_TIME_RE.match(line) for line in sample):
        return "srt"
    if any(_VTT_TIME_RE.match(line) for line in sample):
        return "vtt"
    if _MPL2_LINE_RE.match(sample[0]):
        return "mpl2"
    if _MICRODVD_LINE_RE.match(sample[0]):
        return "microdvd"
    if _TMPLAYER_LINE_RE.match(sample[0]):
        return "tmplayer"
    return "unknown"


def _format_srt_timestamp(seconds: float) -> str:
    total_ms = max(0, round(seconds * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _format_polish_lines(raw_text: str) -> str:
    parts: list[str] = []
    for part in raw_text.split("|"):
        line = part.strip()
        if not line:
            continue
        if line.startswith("/"):
            inner = line[1:].strip()
            line = f"<i>{inner}</i>" if inner else ""
        if line:
            parts.append(line)
    return "\n".join(parts)


def convert_mpl2_to_srt(text: str) -> str:
    """Convert MPL2 ([decisec][decisec]text) subtitles to SubRip SRT."""
    cues: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        match = _MPL2_LINE_RE.match(line.strip())
        if not match:
            continue
        start_s = int(match.group(1)) / 10.0
        end_s = int(match.group(2)) / 10.0
        body = _format_polish_lines(match.group(3))
        if not body:
            continue
        idx = len(cues) + 1
        cues.append(
            f"{idx}\n{_format_srt_timestamp(start_s)} --> "
            f"{_format_srt_timestamp(end_s)}\n{body}"
        )
    return "\n\n".join(cues) + ("\n" if cues else "")


def convert_microdvd_to_srt(text: str, fps: float = 23.976) -> str:
    """Convert MicroDVD ({frame}{frame}text) subtitles to SubRip SRT."""
    effective_fps = fps if fps > 0 else 23.976
    cues: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        match = _MICRODVD_LINE_RE.match(line.strip())
        if not match:
            continue
        start_f = int(match.group(1))
        end_f = int(match.group(2))
        raw_body = match.group(3).strip()
        if not cues and start_f <= 1 and end_f <= 1:
            try:
                header_fps = float(raw_body.replace(",", "."))
                if 1.0 < header_fps <= 120.0:
                    effective_fps = header_fps
                    continue
            except ValueError:
                pass
        body = raw_body.replace("{y:i}", "").replace("{Y:i}", "").strip()
        body = _format_polish_lines(body)
        if not body:
            continue
        start_s = start_f / effective_fps
        end_s = max(start_s + 0.1, end_f / effective_fps)
        idx = len(cues) + 1
        cues.append(
            f"{idx}\n{_format_srt_timestamp(start_s)} --> "
            f"{_format_srt_timestamp(end_s)}\n{body}"
        )
    return "\n\n".join(cues) + ("\n" if cues else "")


def convert_tmplayer_to_srt(text: str) -> str:
    """Convert TMPlayer (HH:MM:SS:text) subtitles to SubRip SRT."""
    entries: list[tuple[float, str]] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        match = _TMPLAYER_LINE_RE.match(line.strip())
        if not match:
            continue
        start_s = (
            int(match.group(1)) * 3600 + int(match.group(2)) * 60 + int(match.group(3))
        )
        body = _format_polish_lines(match.group(4))
        if body:
            entries.append((float(start_s), body))
    cues: list[str] = []
    for idx, (start_s, body) in enumerate(entries, start=1):
        if idx < len(entries):
            end_s = min(entries[idx][0], start_s + 4.0)
            end_s = max(start_s + 0.5, end_s)
        else:
            end_s = start_s + 4.0
        cues.append(
            f"{idx}\n{_format_srt_timestamp(start_s)} --> "
            f"{_format_srt_timestamp(end_s)}\n{body}"
        )
    return "\n\n".join(cues) + ("\n" if cues else "")


def _normalize_vtt_ts(ts: str) -> str:
    cleaned = ts.strip().split(" ", 1)[0].replace(".", ",")
    if cleaned.count(":") == 1:
        cleaned = f"00:{cleaned}"
    return cleaned


def convert_vtt_to_srt(text: str) -> str:
    """Convert WebVTT subtitles to SubRip SRT."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", normalized)
    cues: list[str] = []
    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        first = lines[0].strip().upper()
        if first.startswith("WEBVTT") or first.startswith("NOTE"):
            continue
        if len(lines) >= 2 and "-->" in lines[1]:
            timing_line = lines[1]
            payload = lines[2:]
        elif "-->" in lines[0]:
            timing_line = lines[0]
            payload = lines[1:]
        else:
            continue
        if not payload or "-->" not in timing_line:
            continue
        left, right = timing_line.split("-->", 1)
        idx = len(cues) + 1
        cues.append(
            f"{idx}\n{_normalize_vtt_ts(left)} --> {_normalize_vtt_ts(right)}\n"
            + "\n".join(payload)
        )
    return "\n\n".join(cues) + ("\n" if cues else "")


def convert_to_srt(text: str, fps: float = 23.976) -> str:
    """Convert detected subtitle text format into clean LF-normalized SRT."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    fmt = detect_subtitle_format(cleaned)
    if fmt == "mpl2":
        return convert_mpl2_to_srt(cleaned)
    if fmt == "microdvd":
        return convert_microdvd_to_srt(cleaned, fps=fps)
    if fmt == "tmplayer":
        return convert_tmplayer_to_srt(cleaned)
    if fmt == "vtt":
        return convert_vtt_to_srt(cleaned)
    return cleaned.strip() + "\n" if cleaned.strip() else ""


def normalize_subtitle_to_utf8_srt(
    raw: bytes,
    language: str = "en",
    fps: float = 23.976,
) -> str:
    """Decode subtitle bytes and convert to UTF-8 SubRip SRT text."""
    text = decode_subtitle_bytes(raw, language=language)
    return convert_to_srt(text, fps=fps)


def _matches_episode(name: str, season: int, episode: int) -> bool:
    patterns = (
        rf"(?i)S0?{season}[\s._\-]?E0?{episode}(?!\d)",
        rf"(?i)(?:^|[\s._\-\[])0?{season}x0?{episode}(?!\d)",
    )
    return any(re.search(pat, name) for pat in patterns)


def extract_srt_from_zip(zip_bytes: bytes, video: VideoMediaInfo) -> bytes | None:
    """Extract the best matching subtitle file bytes from a zip (or raw SRT)."""
    if not zipfile.is_zipfile(io.BytesIO(zip_bytes)):
        decoded = decode_subtitle_bytes(zip_bytes)
        if detect_subtitle_format(decoded) != "unknown":
            return zip_bytes
        return None

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        members: list[zipfile.ZipInfo] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            norm = info.filename.replace("\\", "/")
            if "__MACOSX/" in norm:
                continue
            base = os.path.basename(norm)
            ext = os.path.splitext(base)[1].lower()
            if ext not in _SUBTITLE_EXTS:
                continue
            if base.lower() in {"readme.txt", "info.txt", "license.txt"}:
                continue
            members.append(info)

        if not members:
            return None

        if video.is_episode and video.season is not None and video.episode is not None:
            ep_members = [
                m
                for m in members
                if _matches_episode(
                    os.path.basename(m.filename), video.season, video.episode
                )
            ]
            if ep_members:
                members = ep_members
            elif len(members) > 1:
                return None

        group_l = video.release_group.lower()
        res_l = video.traits.resolution.lower()
        src_l = video.traits.source.lower()
        ed_l = video.traits.edition.lower()

        def _rank(info: zipfile.ZipInfo) -> tuple[int, str]:
            base = os.path.basename(info.filename)
            low = base.lower()
            ext = os.path.splitext(base)[1].lower()
            score = _EXT_PRIORITY.get(ext, 0)
            if group_l and group_l in low:
                score += 100
            if src_l and src_l in low:
                score += 40
            if res_l and res_l in low:
                score += 20
            if ed_l == "ext" and ("extended" in low or ".ext." in low):
                score += 50
            if ed_l == "dc" and ("director" in low or ".dc." in low):
                score += 50
            if "forced" in low:
                score -= 200
            if "sample" in low:
                score -= 300
            return score, base

        best = max(members, key=_rank)
        return zf.read(best.filename)
