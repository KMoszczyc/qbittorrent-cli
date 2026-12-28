"""Subtitle download orchestration, hook management, and sidecar writing."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone

from qbit_cli.client import QBitClient
from qbit_cli.config import SubsConfig, default_log_path
from qbit_cli.models import (
    CheckResult,
    SubtitleCandidate,
    SubtitleDownloadResult,
    TorrentInfo,
    VideoMediaInfo,
)
from qbit_cli.plex import PlexClient
from qbit_cli.subs_format import normalize_subtitle_to_utf8_srt
from qbit_cli.subs_media import (
    check_sidecars_for_languages,
    enrich_video_hashes,
    filter_embedded_languages,
    parse_video_metadata,
    probe_video_subtitles,
)
from qbit_cli.subs_providers import (
    NAPIPROJEKT_URL,
    OPENSUBTITLES_API_BASE,
    OPENSUBTITLES_USER_AGENT,
    SUBDL_API_URL,
    OpenSubtitlesProvider,
    SubtitleProvider,
    build_providers,
    score_candidate,
    select_provider_order,
)

PickCallback = Callable[
    [VideoMediaInfo, str, list[SubtitleCandidate]],
    SubtitleCandidate | None,
]
ProgressCallback = Callable[[int, int, str, list[SubtitleDownloadResult]], None]

_LOOSE_MATCH_WARNING = (
    "loose match (no hash/release match) — check sync; run qsubs -i to pick another"
)


def build_sidecar_path(
    video_path: str,
    language: str,
    hearing_impaired: bool = False,
) -> str:
    """Build Plex-compliant sidecar SRT path (<stem>.<lang>[.sdh].srt)."""
    stem = os.path.splitext(video_path)[0]
    lang = language.strip().lower()
    if hearing_impaired:
        return f"{stem}.{lang}.sdh.srt"
    return f"{stem}.{lang}.srt"


def resolve_torrent_content_path(torrent: TorrentInfo) -> str:
    """Resolve the on-disk content path for a qBittorrent torrent."""
    if torrent.content_path.strip():
        return torrent.content_path.strip()
    return os.path.join(torrent.save_path, torrent.name)


def write_sidecar_atomic(dest_path: str, content: str, mode: int = 0o644) -> None:
    """Atomically write UTF-8 subtitle text to dest_path with readable mode."""
    parent = os.path.dirname(os.path.abspath(dest_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".qsubs_", suffix=".tmp", dir=parent or None)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def ensure_sidecar_readable(path: str) -> bool:
    """Ensure an existing POSIX sidecar file has group/other read bits (e.g. 0600 -> 0644)."""
    if os.name == "nt":
        return False
    try:
        current_mode = stat.S_IMODE(os.stat(path).st_mode)
        if (current_mode & 0o044) == 0o044:
            return False
        os.chmod(path, current_mode | 0o044)
        return True
    except OSError:
        return False


def build_hook_command(qsubs_script_path: str, python_bin: str = "python3") -> str:
    """Build the qBittorrent autorun command invoking qsubs.sh on completion."""
    abs_script = os.path.abspath(qsubs_script_path)
    return f'{python_bin} "{abs_script}" --hook "%F"'


def install_qbit_hook(
    client: QBitClient,
    qsubs_script_path: str,
    *,
    force: bool = False,
    python_bin: str = "python3",
) -> tuple[bool, str]:
    """Configure qBittorrent autorun_program via API without clobbering unrelated hooks."""
    cmd = build_hook_command(qsubs_script_path, python_bin=python_bin)
    prefs = client.get_preferences()
    existing_enabled = bool(prefs.get("autorun_enabled"))
    existing_cmd = str(prefs.get("autorun_program") or "").strip()
    if (
        existing_enabled
        and existing_cmd
        and existing_cmd != cmd
        and "qsubs.sh" not in existing_cmd
        and not force
    ):
        return (
            False,
            f"Existing autorun_program is already set to: {existing_cmd}\n"
            f"Re-run with --force to replace it with: {cmd}",
        )
    client.set_preferences({"autorun_enabled": True, "autorun_program": cmd})
    return True, cmd


def append_hook_log(
    message: str,
    log_path: str | None = None,
    max_bytes: int = 512_000,
) -> None:
    """Append a timestamped line to qsubs.log with simple single-file rotation."""
    target = log_path or default_log_path()
    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.isfile(target) and os.path.getsize(target) >= max_bytes:
        backup = f"{target}.1"
        os.replace(target, backup)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(f"[{stamp}] {message}\n")


def _search_and_rank(
    provider_map: dict[str, SubtitleProvider],
    order: list[str],
    video: VideoMediaInfo,
    language: str,
    *,
    stop_on_hash: bool,
) -> tuple[list[SubtitleCandidate], list[str], list[str]]:
    candidates: list[SubtitleCandidate] = []
    errors: list[str] = []
    remaining: list[str] = []
    for idx, name in enumerate(order):
        provider = provider_map.get(name)
        if provider is None:
            continue
        try:
            raw_cands = provider.search(video, language)
        except (urllib.error.URLError, OSError, ValueError, RuntimeError) as exc:
            errors.append(f"{name}: {exc}")
            continue
        scored = [score_candidate(c, video) for c in raw_cands]
        candidates.extend(scored)
        if stop_on_hash and any(c.match_tier == "hash" for c in scored):
            remaining = order[idx + 1 :]
            break
    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates, errors, remaining


def _try_download_candidates(
    provider_map: dict[str, SubtitleProvider],
    ordered_candidates: list[SubtitleCandidate],
    video: VideoMediaInfo,
    language: str,
) -> SubtitleDownloadResult | None:
    last_error = ""
    for cand in ordered_candidates:
        provider = provider_map.get(cand.provider)
        if provider is None:
            continue
        try:
            raw_bytes = provider.download(cand, video)
        except (urllib.error.URLError, OSError, ValueError, RuntimeError) as exc:
            last_error = f"{cand.provider}: {exc}"
            continue
        srt_text = normalize_subtitle_to_utf8_srt(
            raw_bytes, language=language, fps=video.fps
        )
        if not srt_text.strip():
            last_error = f"{cand.provider}: empty subtitle content"
            continue
        dest = build_sidecar_path(
            video.path, language, hearing_impaired=cand.hearing_impaired
        )
        write_sidecar_atomic(dest, srt_text)
        warning = _LOOSE_MATCH_WARNING if cand.match_tier == "title" else ""
        return SubtitleDownloadResult(
            video_path=video.path,
            language=language,
            status="downloaded",
            provider=cand.provider,
            saved_path=dest,
            match_tier=cand.match_tier,
            hearing_impaired=cand.hearing_impaired,
            warning=warning,
        )
    if last_error:
        return SubtitleDownloadResult(
            video_path=video.path,
            language=language,
            status="error",
            error=last_error,
        )
    return None


def process_videos(
    video_paths: list[str],
    config: SubsConfig,
    languages: tuple[str, ...] | None = None,
    *,
    force: bool = False,
    dry_run: bool = False,
    pick_callback: PickCallback | None = None,
    on_video_done: ProgressCallback | None = None,
    refresh_plex: bool = True,
    providers: dict[str, SubtitleProvider] | None = None,
    plex_client: PlexClient | None = None,
    ffprobe_bin: str = "ffprobe",
) -> tuple[list[SubtitleDownloadResult], list[str]]:
    """Inspect, download, normalize, save, and Plex-refresh subtitles for videos."""
    if not video_paths:
        return [], []
    target_langs = languages if languages is not None else config.languages
    infos = [
        parse_video_metadata(path, probe=False, compute_hashes=False)
        for path in video_paths
    ]
    is_season_pack = sum(1 for info in infos if info.is_episode) >= 2
    provider_map = providers if providers is not None else build_providers(config)

    results: list[SubtitleDownloadResult] = []
    videos_to_refresh: list[str] = []
    warnings: list[str] = []
    total = len(infos)

    for idx, info in enumerate(infos, start=1):
        video_results: list[SubtitleDownloadResult] = []
        video_needs_refresh = False
        remaining_langs, sidecar_skipped = check_sidecars_for_languages(
            info.path, target_langs, force=force
        )
        for res in sidecar_skipped:
            if (
                not dry_run
                and res.status == "skipped_sidecar"
                and res.saved_path
                and ensure_sidecar_readable(res.saved_path)
            ):
                video_results.append(replace(res, warning="fixed permissions"))
                video_needs_refresh = True
            else:
                video_results.append(res)

        if remaining_langs:
            if os.path.isfile(info.path):
                tracks, fps = probe_video_subtitles(info.path, ffprobe_bin=ffprobe_bin)
                info = replace(info, embedded_tracks=tracks, fps=fps)
            needed, embedded_skipped = filter_embedded_languages(
                info, remaining_langs, force=force
            )
            video_results.extend(embedded_skipped)
            if needed and not dry_run:
                info = enrich_video_hashes(
                    info,
                    need_os_hash=True,
                    need_napi_hash="pl" in needed,
                )

            for lang in needed:
                if dry_run:
                    video_results.append(
                        SubtitleDownloadResult(
                            video_path=info.path,
                            language=lang,
                            status="dry_run",
                        )
                    )
                    continue

                order = select_provider_order(lang, is_season_pack)
                candidates, search_errors, remaining = _search_and_rank(
                    provider_map,
                    order,
                    info,
                    lang,
                    stop_on_hash=(pick_callback is None),
                )
                if not candidates:
                    if search_errors:
                        video_results.append(
                            SubtitleDownloadResult(
                                video_path=info.path,
                                language=lang,
                                status="error",
                                error="; ".join(search_errors),
                            )
                        )
                    else:
                        video_results.append(
                            SubtitleDownloadResult(
                                video_path=info.path,
                                language=lang,
                                status="not_found",
                            )
                        )
                    continue

                chosen_list = candidates
                if pick_callback is not None:
                    picked = pick_callback(info, lang, candidates)
                    if picked is None:
                        video_results.append(
                            SubtitleDownloadResult(
                                video_path=info.path,
                                language=lang,
                                status="not_found",
                                warning="skipped by user",
                            )
                        )
                        continue
                    chosen_list = [picked]

                outcome = _try_download_candidates(
                    provider_map, chosen_list, info, lang
                )
                if (
                    (outcome is None or outcome.status != "downloaded")
                    and pick_callback is None
                    and remaining
                ):
                    fb_candidates, _, _ = _search_and_rank(
                        provider_map,
                        remaining,
                        info,
                        lang,
                        stop_on_hash=False,
                    )
                    if fb_candidates:
                        fb_outcome = _try_download_candidates(
                            provider_map, fb_candidates, info, lang
                        )
                        if fb_outcome is not None and fb_outcome.status == "downloaded":
                            outcome = fb_outcome
                if outcome is None:
                    video_results.append(
                        SubtitleDownloadResult(
                            video_path=info.path,
                            language=lang,
                            status="not_found",
                        )
                    )
                else:
                    video_results.append(outcome)
                    if outcome.status == "downloaded":
                        video_needs_refresh = True

        results.extend(video_results)
        if video_needs_refresh:
            videos_to_refresh.append(info.path)
        if on_video_done is not None:
            on_video_done(idx, total, info.path, video_results)

    if videos_to_refresh and refresh_plex and not dry_run:
        active_plex = plex_client
        if active_plex is None and config.plex_token:
            active_plex = PlexClient(config.plex_url, config.plex_token)
        if active_plex is not None:
            _, plex_warnings = active_plex.refresh_for_videos(videos_to_refresh)
            warnings.extend(plex_warnings)

    return results, warnings


def _http_read(opener, req: urllib.request.Request, timeout: float) -> bytes:
    active_opener = opener or urllib.request.build_opener()
    with active_opener.open(req, timeout=timeout) as resp:
        return resp.read()


def _format_http_error(exc: urllib.error.HTTPError) -> str:
    body = ""
    try:
        if exc.fp is not None:
            body = exc.read().decode("utf-8", errors="replace").strip()
    except (OSError, AttributeError):
        body = ""
    if body:
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            msg = str(parsed.get("message") or parsed.get("error") or "").strip()
            if msg:
                return f"HTTP {exc.code}: {msg}"
        single_line = " ".join(body.split())
        if single_line:
            return f"HTTP {exc.code}: {single_line[:120]}"
    return f"HTTP {exc.code}: {exc.reason}"


def check_qbit(client: QBitClient) -> CheckResult:
    """Verify qBittorrent WebUI connectivity and completion hook status."""
    try:
        prefs = client.get_preferences()
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        return CheckResult("qBittorrent", "error", str(exc))
    enabled = bool(prefs.get("autorun_enabled"))
    program = str(prefs.get("autorun_program") or "")
    if enabled and "qsubs.sh" in program:
        return CheckResult("qBittorrent", "ok", "reachable, completion hook active")
    return CheckResult("qBittorrent", "ok", "reachable (completion hook not installed)")


def check_ffprobe(ffprobe_bin: str = "ffprobe") -> CheckResult:
    """Verify ffprobe availability for smart VOBSUB/PGS detection."""
    try:
        proc = subprocess.run(
            [ffprobe_bin, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return CheckResult(
            "ffprobe",
            "warn",
            "not found (install ffmpeg for smart VOBSUB/PGS detection)",
        )
    if proc.returncode != 0:
        return CheckResult(
            "ffprobe",
            "warn",
            "not found (install ffmpeg for smart VOBSUB/PGS detection)",
        )
    first_line = (proc.stdout or "").strip().splitlines()
    detail = first_line[0] if first_line else "available"
    return CheckResult("ffprobe", "ok", detail)


def check_napiprojekt(opener=None, timeout: float = 10.0) -> CheckResult:
    """Verify NapiProjekt XML v3 endpoint reachability without downloading subs."""
    payload = urllib.parse.urlencode(
        {
            "downloaded_subtitles_id": "0" * 32,
            "downloaded_subtitles_lang": "PL",
            "downloaded_subtitles_txt": "1",
            "client": "NapiProjektPython",
            "client_ver": "0.1",
            "mode": "1",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        NAPIPROJEKT_URL,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        raw = _http_read(opener, req, timeout)
        root = ET.fromstring(raw)
        is_valid_result = root.tag == "result" and any(
            root.find(tag) is not None
            for tag in ("response_time", "status", "subtitles")
        )
        if not is_valid_result:
            return CheckResult("NapiProjekt", "error", "unexpected XML response")
        return CheckResult("NapiProjekt", "ok", "reachable (keyless PL)")
    except (urllib.error.URLError, OSError, ET.ParseError, ValueError) as exc:
        return CheckResult("NapiProjekt", "error", str(exc))


def check_subdl(
    config: SubsConfig,
    opener=None,
    timeout: float = 10.0,
) -> CheckResult:
    """Verify SubDL API key via a lightweight search (no zip download)."""
    if not config.subdl_api_key:
        return CheckResult("SubDL", "skip", "not configured")
    query = urllib.parse.urlencode(
        {
            "api_key": config.subdl_api_key,
            "film_name": "Matrix",
            "year": 1999,
            "type": "movie",
            "languages": "EN",
            "subs_per_page": 1,
        }
    )
    req = urllib.request.Request(f"{SUBDL_API_URL}?{query}", method="GET")
    try:
        raw = _http_read(opener, req, timeout)
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return CheckResult("SubDL", "error", "unexpected JSON response")
        if payload.get("status") is False:
            reason = str(payload.get("error") or "status=false")
            return CheckResult("SubDL", "error", reason)
        return CheckResult("SubDL", "ok", "API key valid")
    except urllib.error.HTTPError as exc:
        return CheckResult("SubDL", "error", _format_http_error(exc))
    except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError) as exc:
        return CheckResult("SubDL", "error", str(exc))


def check_opensubtitles(
    config: SubsConfig,
    opener=None,
    timeout: float = 10.0,
    token_cache_path: str | None = None,
) -> CheckResult:
    """Verify OpenSubtitles API key and optional account login without downloads."""
    if not config.opensubtitles_api_key:
        return CheckResult("OpenSubtitles", "skip", "not configured")
    query = urllib.parse.urlencode({"query": "Matrix", "year": 1999, "languages": "en"})
    headers = {
        "Api-Key": config.opensubtitles_api_key,
        "User-Agent": OPENSUBTITLES_USER_AGENT,
        "Accept": "application/json",
    }
    req = urllib.request.Request(
        f"{OPENSUBTITLES_API_BASE}/api/v1/subtitles?{query}",
        method="GET",
        headers=headers,
    )
    try:
        raw = _http_read(opener, req, timeout)
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict) or "data" not in payload:
            return CheckResult("OpenSubtitles", "error", "unexpected JSON response")
        if config.opensubtitles_username and config.opensubtitles_password:
            provider = OpenSubtitlesProvider(
                api_key=config.opensubtitles_api_key,
                username=config.opensubtitles_username,
                password=config.opensubtitles_password,
                token_cache_path=token_cache_path,
                timeout=timeout,
                opener=opener,
            )
            token, _ = provider._login()
            if not token:
                return CheckResult("OpenSubtitles", "error", "login returned no token")
            return CheckResult("OpenSubtitles", "ok", "API key & login valid")
        return CheckResult("OpenSubtitles", "ok", "API key valid (anonymous/dev mode)")
    except urllib.error.HTTPError as exc:
        return CheckResult("OpenSubtitles", "error", _format_http_error(exc))
    except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError) as exc:
        return CheckResult("OpenSubtitles", "error", str(exc))


def check_plex(
    config: SubsConfig,
    plex_client: PlexClient | None = None,
    opener=None,
) -> CheckResult:
    """Verify Plex server connectivity, token, and discovered library sections."""
    if not config.plex_token:
        return CheckResult("Plex", "skip", "not configured")
    client = plex_client or PlexClient(
        config.plex_url, config.plex_token, opener=opener
    )
    try:
        sections = client.get_sections()
    except urllib.error.HTTPError as exc:
        return CheckResult("Plex", "error", _format_http_error(exc))
    except (urllib.error.URLError, OSError, ET.ParseError, ValueError) as exc:
        return CheckResult("Plex", "error", str(exc))
    if not sections:
        return CheckResult("Plex", "warn", "connected, but 0 library sections found")
    return CheckResult("Plex", "ok", f"{len(sections)} library section(s) found")


def run_connectivity_checks(
    config: SubsConfig,
    qbit_client: QBitClient,
    *,
    ffprobe_bin: str = "ffprobe",
    plex_client: PlexClient | None = None,
    opener=None,
    token_cache_path: str | None = None,
) -> list[CheckResult]:
    """Run all zero-quota connectivity checks for qsubs integrations."""
    return [
        check_qbit(qbit_client),
        check_ffprobe(ffprobe_bin=ffprobe_bin),
        check_napiprojekt(opener=opener),
        check_subdl(config, opener=opener),
        check_opensubtitles(config, opener=opener, token_cache_path=token_cache_path),
        check_plex(config, plex_client=plex_client, opener=opener),
    ]
