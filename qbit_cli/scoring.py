"""Release parsing and image-quality-first scoring for qbit CLI."""

from __future__ import annotations

import math
import re

from qbit_cli.models import (
    DEFAULT_PRIORITY,
    PRIORITY_PROFILES,
    ReleaseTraits,
    SearchResult,
)

_GIB = 1024**3
TOP_RECOMMENDATIONS = 5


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
_DUAL_AUDIO_RE = _tok(r"(?:dual|multi)[ ._-]?audio|dual")
_ENG_DUB_RE = _tok(r"(?:english|eng)[ ._-]?dub(?:bed)?|dubbed|dub")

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

_REMASTERED_RE = _tok(r"(?:4k[ ._-]?)?remaster(?:ed)?|rm4k|restored")

_SIZE_CURVES: dict[tuple[str, str, bool, bool], tuple[float, float, float, float]] = {
    ("quality", "movie", False, False): (4.0, 9.0, 18.0, 28.0),
    ("quality", "movie", False, True): (5.5, 11.0, 24.0, 36.0),
    ("quality", "movie", True, False): (8.0, 18.0, 35.0, 55.0),
    ("quality", "movie", True, True): (10.0, 22.0, 48.0, 68.0),
    ("quality", "episode", False, False): (0.5, 1.0, 4.0, 7.0),
    ("quality", "episode", True, False): (1.2, 2.5, 8.0, 14.0),
    ("quality", "season", False, False): (5.0, 10.0, 40.0, 70.0),
    ("quality", "season", True, False): (10.0, 22.0, 80.0, 130.0),
    ("remux", "movie", False, False): (25.0, 40.0, 100.0, 135.0),
    ("remux", "movie", False, True): (30.0, 45.0, 150.0, 185.0),
    ("remux", "episode", False, False): (3.5, 6.0, 20.0, 30.0),
    ("remux", "season", False, False): (30.0, 50.0, 250.0, 350.0),
    ("fast", "movie", False, False): (2.0, 4.0, 15.0, 25.0),
    ("fast", "movie", False, True): (3.0, 5.0, 18.0, 30.0),
    ("fast", "episode", False, False): (0.3, 0.5, 3.0, 5.5),
    ("fast", "season", False, False): (3.0, 6.0, 30.0, 50.0),
    ("small", "movie", False, False): (1.2, 2.5, 8.0, 12.0),
    ("small", "movie", False, True): (1.8, 3.5, 10.0, 15.0),
    ("small", "episode", False, False): (0.15, 0.3, 1.5, 2.5),
    ("small", "season", False, False): (1.5, 3.0, 12.0, 20.0),
}

_ANIME_EPISODE_CURVES: dict[str, tuple[float, float, float, float]] = {
    "quality": (0.25, 0.40, 2.0, 3.5),
    "fast": (0.20, 0.35, 1.8, 3.0),
    "small": (0.15, 0.25, 1.2, 2.0),
    "remux": (1.5, 3.0, 10.0, 16.0),
}


def resolve_priority(priority: str | None = None, remux: bool = False) -> str:
    """Resolve the active scoring profile, keeping remux=True as shorthand."""
    if priority is not None:
        if priority not in PRIORITY_PROFILES:
            raise ValueError(f"Unknown priority: {priority}")
        return priority
    return "remux" if remux else DEFAULT_PRIORITY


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
    remastered = bool(_REMASTERED_RE.search(stripped))
    is_dual_audio = bool(_DUAL_AUDIO_RE.search(stripped))
    is_english_dub = bool(_ENG_DUB_RE.search(stripped))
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
        remastered=remastered,
        media_kind=media_kind,
        is_junk=is_junk,
        is_dual_audio=is_dual_audio,
        is_english_dub=is_english_dub,
    )


def score_size_gib(
    size_gib: float,
    media_kind: str,
    remux: bool = False,
    extended: bool = False,
    *,
    priority: str | None = None,
    resolution: str = "",
    is_anime: bool = False,
) -> float:
    """Score a torrent size in GiB against the curve for profile, media_kind, resolution, and edition."""
    if size_gib <= 0:
        return 0.0
    mode = resolve_priority(priority, remux)
    if is_anime and media_kind == "episode":
        curve = _ANIME_EPISODE_CURVES.get(mode, _ANIME_EPISODE_CURVES["quality"])
    else:
        is_4k = mode == "quality" and resolution == "2160p"
        is_ext = extended and media_kind == "movie"
        curve = _SIZE_CURVES.get((mode, media_kind, is_4k, is_ext))
        if curve is None:
            curve = _SIZE_CURVES[(mode, media_kind, is_4k, False)]
    low, min_ideal, max_ideal, high = curve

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
    result: SearchResult,
    query: str = "",
    remux: bool = False,
    *,
    priority: str | None = None,
    is_anime: bool = False,
) -> float:
    """Compute a composite quality score tailored for LG C5 OLED + WiiM Amp Pro."""
    if result.seeders <= 0 or not result.download_url:
        return -1000.0

    mode = resolve_priority(priority, remux)
    traits = parse_release_traits(result.file_name, query=query)
    media_kind = (
        "episode" if is_anime and traits.media_kind == "movie" else traits.media_kind
    )
    size_gib = max(0.0, float(result.file_size or 0) / _GIB)
    score = -500.0 if traits.is_junk else 0.0
    score += score_size_gib(
        size_gib,
        media_kind,
        extended=bool(traits.edition),
        priority=mode,
        resolution=traits.resolution,
        is_anime=is_anime,
    )
    if traits.edition:
        score += 12.0
    if traits.remastered:
        score += 6.0

    if is_anime:
        res_weights = {"2160p": 28.0, "1080p": 28.0, "720p": -10.0, "480p": -30.0}
    elif mode == "fast":
        res_weights = {"2160p": 22.0, "1080p": 22.0, "720p": -6.0, "480p": -25.0}
    elif mode == "small":
        res_weights = {"1080p": 24.0, "2160p": 16.0, "720p": 2.0, "480p": -25.0}
    else:
        res_weights = {"2160p": 28.0, "1080p": 20.0, "720p": -10.0, "480p": -30.0}
    score += res_weights.get(traits.resolution, 0.0)

    if traits.resolution == "2160p":
        if size_gib > 0:
            if (
                (media_kind == "movie" and size_gib < 6.0)
                or (media_kind == "episode" and size_gib < 1.0)
                or (media_kind == "season" and size_gib < 10.0)
            ):
                score -= 35.0
            elif mode in {"quality", "remux"}:
                movie_thresh = 15.0 if traits.edition else 12.0
                if (
                    (media_kind == "movie" and size_gib < movie_thresh)
                    or (media_kind == "episode" and size_gib < 1.8)
                    or (media_kind == "season" and size_gib < 15.0)
                ):
                    score -= 14.0
            elif media_kind == "movie" and size_gib < 8.0:
                score -= 14.0
        if not traits.hdr:
            score -= 10.0

    score += {
        "DV+HDR": 18.0,
        "HDR10+": 15.0,
        "DV": 15.0,
        "HDR": 15.0,
        "HLG": 10.0,
    }.get(traits.hdr, 0.0)

    if mode == "small":
        bit_weights = {"10b": 14.0, "10b*": 11.0, "8b": -8.0}
    else:
        bit_weights = {"10b": 12.0, "10b*": 10.0, "8b": -8.0}
    score += bit_weights.get(traits.bit_depth, 0.0)

    if mode == "small":
        if traits.video_codec in {"x265", "AV1"}:
            score += 18.0
        elif traits.video_codec == "x264":
            score -= 8.0
    elif mode == "remux":
        if traits.video_codec == "x265":
            score += 12.0
        elif traits.video_codec == "AV1":
            score += 8.0
    else:
        if traits.video_codec == "x265":
            score += 12.0
        elif traits.video_codec == "AV1":
            score += 10.0
        elif traits.video_codec == "x264":
            score -= 4.0

    if mode == "remux":
        score += {"REMUX": 45.0, "BluRay": 15.0, "WEB-DL": 5.0}.get(traits.source, 0.0)
    elif mode == "fast":
        score += {
            "REMUX": -35.0,
            "BluRay": 9.0,
            "WEB-DL": 9.0,
            "WEBRip": 5.0,
            "BDRip": 5.0,
            "HDTV": -2.0,
        }.get(traits.source, 0.0)
    elif mode == "small":
        score += {
            "REMUX": -45.0,
            "BluRay": 8.0,
            "WEB-DL": 8.0,
            "WEBRip": 5.0,
            "BDRip": 5.0,
            "HDTV": -2.0,
        }.get(traits.source, 0.0)
    else:
        score += {
            "REMUX": -20.0,
            "BluRay": 10.0,
            "WEB-DL": 9.0,
            "WEBRip": 4.0,
            "BDRip": 4.0,
            "HDTV": -4.0,
        }.get(traits.source, 0.0)

    if traits.dts_only:
        score -= 35.0
    elif mode == "remux":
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

    if is_anime:
        if traits.is_dual_audio:
            score += 18.0
        elif traits.is_english_dub:
            score += 12.0

    if mode == "fast":
        score += min(45.0, math.log10(result.seeders + 1) * 15.0)
        if result.seeders < 10:
            score -= 25.0
        elif result.seeders < 25:
            score -= 10.0
    elif mode == "remux":
        score += min(14.0, math.log10(result.seeders + 1) * 8.5)
        if result.seeders < 3:
            score -= 15.0
        elif result.seeders < 8:
            score -= 6.0
    elif mode == "small":
        score += min(16.0, math.log10(result.seeders + 1) * 9.0)
        if result.seeders < 5:
            score -= 15.0
        elif result.seeders < 10:
            score -= 6.0
    else:
        score += min(14.0, math.log10(result.seeders + 1) * 8.5)
        if result.seeders < 5:
            score -= 15.0
        elif result.seeders < 10:
            score -= 6.0
    return score


def is_acceptable_episode_candidate(
    result: SearchResult,
    query: str = "",
    *,
    is_anime: bool = False,
    priority: str | None = None,
) -> bool:
    """Enforce the >=1080p, non-junk, non-DTS-only, non-starved episode floor."""
    if result.seeders <= 0 or not result.download_url:
        return False
    traits = parse_release_traits(result.file_name, query=query)
    if traits.is_junk or traits.dts_only:
        return False
    if traits.resolution not in {"2160p", "1080p"}:
        return False
    if result.file_size and result.file_size > 0:
        size_gib = float(result.file_size) / _GIB
        if is_anime:
            if size_gib < 0.20:
                return False
        elif traits.resolution == "2160p":
            if size_gib < 1.0:
                return False
        else:
            mode = resolve_priority(priority)
            min_1080p = 0.25 if mode == "small" else 0.45
            if size_gib < min_1080p:
                return False
    return True


def rank_recommendations(
    results: list[SearchResult],
    query: str = "",
    remux: bool = False,
    *,
    priority: str | None = None,
    top_n: int = TOP_RECOMMENDATIONS,
    is_anime: bool = False,
) -> tuple[dict[SearchResult, int], list[SearchResult]]:
    """Return top-N recommendation badges and eligible candidates ordered best-first."""
    mode = resolve_priority(priority, remux)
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
            score_search_result(item, query=query, priority=mode, is_anime=is_anime),
            item.seeders,
        ),
        reverse=True,
    )
    if top_n <= 0:
        return {}, ordered
    ranks: dict[SearchResult, int] = {}
    rank = 1
    for item in ordered:
        if item in ranks:
            continue
        ranks[item] = rank
        rank += 1
        if rank > top_n:
            break
    return ranks, ordered
