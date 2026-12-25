"""Release parsing and image-quality-first scoring for qbit CLI."""

from __future__ import annotations

import math
import re

from qbit_cli.models import ReleaseTraits, SearchResult

_GIB = 1024**3


def _tok(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9])(?:{pattern})(?![A-Za-z0-9])", re.IGNORECASE)


_EPISODE_RE = _tok(r"s\d{1,2}[ ._-]?e\d{1,3}|\d{1,2}x\d{2}")
_SEASON_RE = _tok(
    r"s\d{1,2}(?:[ ._-]?(?:s\d{1,2}|complete))?|season[ ._-]?\d{1,2}|complete[ ._-]?series"
)

_RES_2160_RE = _tok(r"2160p|4k|uhd")
_RES_1080_RE = _tok(r"1080[pi]")
_RES_720_RE = _tok(r"720p")
_RES_480_RE = _tok(r"480p|576p")

_SRC_REMUX_RE = _tok(r"bdremux|remux")
_SRC_BLURAY_RE = _tok(r"blu[ ._-]?ray|uhdbd")
_SRC_BDRIP_RE = _tok(r"bdrip|brrip")
_SRC_WEBDL_RE = _tok(r"web[ ._-]?dl")
_SRC_WEBRIP_RE = _tok(r"web[ ._-]?rip")
_SRC_WEB_RE = _tok(r"web")
_SRC_HDTV_RE = _tok(r"hdtv|pdtv")

_HDR_DV_RE = _tok(r"dv|dovi|dolby[ ._-]?vision")
_HDR_10PLUS_RE = _tok(r"hdr10(?:\+|plus)")
_HDR_RE = _tok(r"hdr10|hdr")
_HDR_HLG_RE = _tok(r"hlg")

_BIT_8_RE = _tok(r"8[ ._-]?bits?")
_BIT_10_RE = _tok(r"10[ ._-]?bits?|hi10p?|main[ ._-]?10|yuv420p10|ma10p")

_VID_X265_RE = _tok(r"x265|h[ ._-]?265|hevc")
_VID_AV1_RE = _tok(r"av1")
_VID_X264_RE = _tok(r"x264|h[ ._-]?264|avc")

_CH = r"(?:[ ._-]?\d(?:[._]\d)?)?"
_AUD_DTS_RE = _tok(rf"dts(?:[ ._-]?(?:hd|ma|x|es|hra))*{_CH}")
_AUD_TRUEHD_RE = _tok(rf"true[ ._-]?hd{_CH}")
_AUD_EAC3_RE = _tok(rf"(?:ddp|dd\+|e[ ._-]?ac[ ._-]?3|eac3){_CH}")
_AUD_AC3_RE = _tok(
    rf"(?:ac[ ._-]?3|dd[ ._-]?[257](?:[._]\d)?|dolby[ ._-]?digital){_CH}"
)
_AUD_FLAC_RE = _tok(rf"flac{_CH}")
_AUD_PCM_RE = _tok(rf"(?:lpcm|pcm){_CH}")
_AUD_AAC_RE = _tok(rf"aac{_CH}")
_AUD_ATMOS_RE = _tok(r"(?:dolby[ ._-]?)?atmos")

_VIDEO_EXT_RE = re.compile(r"\.(?:mkv|mp4|avi|mov|wmv|ts|m2ts)$", re.IGNORECASE)
_BAD_EXT_RE = re.compile(r"\.(?:exe|bat|msi|scr)$", re.IGNORECASE)
_ED_DC_RE = _tok(
    r"director'?s?[ ._-]?cut|dir[ ._-]?cut|final[ ._-]?cut|ultimate[ ._-]?(?:cut|edition)"
)
_ED_EXT_RE = _tok(
    r"extended(?:[ ._-]?(?:cut|edition|ed|version|remastered))?|"
    r"ext[ ._-]?(?:cut|edition|ed|rem(?:astered)?|ver(?:sion)?)|"
    r"(?:19|20)\d{2}[ ._-]+ext"
)
_JUNK_RE = _tok(
    r"(?:hd)?cam(?:rip)?|(?:hd)?ts(?:rip)?|telesync|(?:hd)?tc|telecine|"
    r"(?:dvd|bd)?scr(?:eener)?|workprint|hsbs|sbs|hou|3d|sample"
)

_SIZE_CURVES: dict[tuple[str, bool], tuple[float, float, float, float]] = {
    ("movie", False): (6.0, 10.0, 20.0, 30.0),
    ("episode", False): (0.7, 1.5, 6.0, 10.0),
    ("season", False): (8.0, 15.0, 60.0, 95.0),
    ("movie", True): (25.0, 40.0, 100.0, 130.0),
    ("episode", True): (3.5, 6.0, 20.0, 30.0),
    ("season", True): (30.0, 50.0, 250.0, 350.0),
}

_STARVED_4K_THRESHOLDS: dict[str, float] = {
    "movie": 7.0,
    "episode": 1.0,
    "season": 10.0,
}


def detect_media_kind(title: str, query: str = "") -> str:
    """Classify a search/release as 'episode', 'season', or 'movie'."""
    combined = f"{query} {title}"
    if _EPISODE_RE.search(combined):
        return "episode"
    if _SEASON_RE.search(combined):
        return "season"
    return "movie"


def parse_release_traits(title: str, query: str = "") -> ReleaseTraits:
    """Parse resolution, HDR, bit depth, codecs, source, media kind, and junk flags."""
    if _RES_2160_RE.search(title):
        resolution = "2160p"
    elif _RES_1080_RE.search(title):
        resolution = "1080p"
    elif _RES_720_RE.search(title):
        resolution = "720p"
    elif _RES_480_RE.search(title):
        resolution = "480p"
    else:
        resolution = ""

    if _SRC_REMUX_RE.search(title):
        source = "REMUX"
    elif _SRC_BLURAY_RE.search(title):
        source = "BluRay"
    elif _SRC_BDRIP_RE.search(title):
        source = "BDRip"
    elif _SRC_WEBDL_RE.search(title):
        source = "WEB-DL"
    elif _SRC_WEBRIP_RE.search(title):
        source = "WEBRip"
    elif _SRC_WEB_RE.search(title):
        source = "WEB-DL"
    elif _SRC_HDTV_RE.search(title):
        source = "HDTV"
    else:
        source = ""

    has_dv = bool(_HDR_DV_RE.search(title))
    has_hdr10plus = bool(_HDR_10PLUS_RE.search(title))
    has_hdr = bool(_HDR_RE.search(title))
    has_hlg = bool(_HDR_HLG_RE.search(title))
    if has_dv and (has_hdr or has_hdr10plus):
        hdr = "DV+HDR"
    elif has_dv:
        hdr = "DV"
    elif has_hdr10plus:
        hdr = "HDR10+"
    elif has_hdr:
        hdr = "HDR"
    elif has_hlg:
        hdr = "HLG"
    else:
        hdr = ""

    if _BIT_8_RE.search(title):
        bit_depth = "8b"
    elif _BIT_10_RE.search(title):
        bit_depth = "10b"
    elif hdr or (resolution == "2160p" and source in {"REMUX", "BluRay"}):
        bit_depth = "10b*"
    else:
        bit_depth = "-"

    if _VID_X265_RE.search(title):
        video_codec = "x265"
    elif _VID_AV1_RE.search(title):
        video_codec = "AV1"
    elif _VID_X264_RE.search(title):
        video_codec = "x264"
    else:
        video_codec = ""

    has_dts = bool(_AUD_DTS_RE.search(title))
    has_truehd = bool(_AUD_TRUEHD_RE.search(title))
    has_eac3 = bool(_AUD_EAC3_RE.search(title))
    has_ac3 = bool(_AUD_AC3_RE.search(title))
    has_flac = bool(_AUD_FLAC_RE.search(title))
    has_pcm = bool(_AUD_PCM_RE.search(title))
    has_aac = bool(_AUD_AAC_RE.search(title))
    has_atmos = bool(_AUD_ATMOS_RE.search(title))

    non_dts = any(
        [has_truehd, has_eac3, has_ac3, has_flac, has_pcm, has_aac, has_atmos]
    )
    dts_only = has_dts and not non_dts

    if has_truehd:
        audio_codec = "TrueHD"
    elif has_flac:
        audio_codec = "FLAC"
    elif has_pcm:
        audio_codec = "PCM"
    elif has_eac3:
        audio_codec = "EAC3"
    elif has_ac3:
        audio_codec = "AC3"
    elif has_aac:
        audio_codec = "AAC"
    elif has_atmos:
        audio_codec = "EAC3"
    elif has_dts:
        audio_codec = "DTS"
    else:
        audio_codec = ""

    stripped = _VIDEO_EXT_RE.sub("", title.strip())
    is_junk = bool(_BAD_EXT_RE.search(title.strip()) or _JUNK_RE.search(stripped))
    if _ED_DC_RE.search(stripped):
        edition = "DC"
    elif _ED_EXT_RE.search(stripped):
        edition = "EXT"
    else:
        edition = ""
    media_kind = detect_media_kind(title, query=query)

    return ReleaseTraits(
        resolution=resolution,
        hdr=hdr,
        bit_depth=bit_depth,
        video_codec=video_codec,
        audio_codec=audio_codec,
        has_dts=has_dts,
        dts_only=dts_only,
        source=source,
        edition=edition,
        media_kind=media_kind,
        is_junk=is_junk,
    )


def score_size_gib(
    size_gib: float, media_kind: str, remux: bool, extended: bool = False
) -> float:
    """Score a torrent size in GiB against the target curve for media_kind and profile."""
    if size_gib <= 0:
        return 0.0
    if extended and media_kind == "movie":
        low, min_ideal, max_ideal, high = (
            (25.0, 40.0, 145.0, 175.0) if remux else (6.0, 10.0, 26.0, 38.0)
        )
    else:
        low, min_ideal, max_ideal, high = _SIZE_CURVES[(media_kind, remux)]
    if min_ideal <= size_gib <= max_ideal:
        return 35.0
    if low <= size_gib < min_ideal:
        ratio = (size_gib - low) / (min_ideal - low)
        return 8.0 + ratio * (35.0 - 8.0)
    if max_ideal < size_gib <= high:
        ratio = (size_gib - max_ideal) / (high - max_ideal)
        return 35.0 - ratio * (35.0 - 5.0)
    if size_gib < low:
        return -15.0
    over_ratio = (size_gib - high) / max(high, 1.0)
    return max(-25.0, 5.0 - over_ratio * 30.0)


def score_search_result(
    result: SearchResult, query: str = "", remux: bool = False
) -> float:
    """Compute a composite quality score tailored for LG C5 OLED + WiiM Amp Pro."""
    if result.seeders <= 0 or not result.download_url:
        return -1000.0

    traits = parse_release_traits(result.file_name, query=query)
    size_gib = max(0.0, float(result.file_size or 0) / _GIB)
    score = -500.0 if traits.is_junk else 0.0
    score += score_size_gib(
        size_gib, traits.media_kind, remux=remux, extended=bool(traits.edition)
    )
    if traits.edition:
        score += 12.0

    score += {
        "2160p": 28.0,
        "1080p": 20.0,
        "720p": -10.0,
        "480p": -30.0,
    }.get(traits.resolution, 0.0)

    if traits.resolution == "2160p" and size_gib > 0:
        if traits.media_kind == "movie" and size_gib < 4.5:
            score -= 35.0
        elif size_gib < _STARVED_4K_THRESHOLDS[traits.media_kind]:
            score -= 24.0

    score += {
        "DV+HDR": 18.0,
        "HDR10+": 15.0,
        "DV": 15.0,
        "HDR": 15.0,
        "HLG": 10.0,
    }.get(traits.hdr, 0.0)

    score += {
        "10b": 12.0,
        "10b*": 10.0,
        "8b": -8.0,
    }.get(traits.bit_depth, 0.0)

    if traits.video_codec == "x265":
        score += 12.0
    elif traits.video_codec == "AV1":
        score += 8.0
    elif traits.video_codec == "x264" and not remux:
        score -= 4.0

    if remux:
        score += {"REMUX": 45.0, "BluRay": 15.0, "WEB-DL": 5.0}.get(traits.source, 0.0)
    else:
        score += {
            "REMUX": -25.0,
            "BluRay": 10.0,
            "WEB-DL": 9.0,
            "WEBRip": 4.0,
            "BDRip": 4.0,
            "HDTV": -4.0,
        }.get(traits.source, 0.0)

    if traits.dts_only:
        score -= 35.0
    elif remux:
        if traits.audio_codec in {"TrueHD", "FLAC", "PCM"}:
            score += 12.0
        elif traits.audio_codec in {"EAC3", "AC3", "AAC"}:
            score += 4.0
    else:
        if traits.audio_codec in {"EAC3", "AC3", "FLAC", "PCM"}:
            score += 6.0
        elif traits.audio_codec == "AAC":
            score += 4.0
        elif traits.audio_codec == "TrueHD":
            score += 2.0

    score += min(26.0, math.log10(result.seeders + 1) * 11.0)
    if result.seeders < 5:
        score -= 15.0
    elif result.seeders < 10:
        score -= 6.0
    return score


def rank_recommendations(
    results: list[SearchResult], query: str = "", remux: bool = False
) -> tuple[dict[SearchResult, int], list[SearchResult]]:
    """Return top-3 recommendation badges and eligible candidates ordered best-first."""
    eligible = [
        item
        for item in results
        if item.seeders > 0
        and bool(item.download_url)
        and not parse_release_traits(item.file_name, query=query).is_junk
    ]
    ordered = sorted(
        eligible,
        key=lambda item: (
            score_search_result(item, query=query, remux=remux),
            item.seeders,
        ),
        reverse=True,
    )
    ranks: dict[SearchResult, int] = {}
    rank = 1
    for item in ordered:
        if item in ranks:
            continue
        ranks[item] = rank
        rank += 1
        if rank > 3:
            break
    return ranks, ordered
