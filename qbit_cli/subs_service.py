"""Subtitle download orchestration, hook management, and sidecar writing."""

from __future__ import annotations

import os
import tempfile
import urllib.error
from collections.abc import Callable
from datetime import datetime, timezone

from qbit_cli.client import QBitClient
from qbit_cli.config import SubsConfig, default_log_path
from qbit_cli.models import (
    SubtitleCandidate,
    SubtitleDownloadResult,
    TorrentInfo,
    VideoMediaInfo,
)
from qbit_cli.plex import PlexClient
from qbit_cli.subs_format import normalize_subtitle_to_utf8_srt
from qbit_cli.subs_media import (
    determine_needed_languages,
    parse_video_metadata,
)
from qbit_cli.subs_providers import (
    SubtitleProvider,
    build_providers,
    score_candidate,
    select_provider_order,
)

PickCallback = Callable[
    [VideoMediaInfo, str, list[SubtitleCandidate]],
    SubtitleCandidate | None,
]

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


def write_sidecar_atomic(dest_path: str, content: str) -> None:
    """Atomically write UTF-8 subtitle text to dest_path."""
    parent = os.path.dirname(os.path.abspath(dest_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".qsubs_", suffix=".tmp", dir=parent or None)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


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
) -> tuple[list[SubtitleCandidate], list[str]]:
    candidates: list[SubtitleCandidate] = []
    errors: list[str] = []
    for name in order:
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
            break
    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates, errors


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
        parse_video_metadata(
            path,
            probe=True,
            compute_hashes=not dry_run,
            ffprobe_bin=ffprobe_bin,
        )
        for path in video_paths
    ]
    is_season_pack = sum(1 for info in infos if info.is_episode) >= 2
    provider_map = providers if providers is not None else build_providers(config)

    results: list[SubtitleDownloadResult] = []
    downloaded_videos: list[str] = []
    warnings: list[str] = []

    for info in infos:
        needed, skipped = determine_needed_languages(info, target_langs, force=force)
        results.extend(skipped)
        if not needed:
            continue
        video_had_download = False
        for lang in needed:
            if dry_run:
                results.append(
                    SubtitleDownloadResult(
                        video_path=info.path,
                        language=lang,
                        status="dry_run",
                    )
                )
                continue

            order = select_provider_order(lang, is_season_pack)
            candidates, search_errors = _search_and_rank(
                provider_map,
                order,
                info,
                lang,
                stop_on_hash=(pick_callback is None),
            )
            if not candidates:
                if search_errors:
                    results.append(
                        SubtitleDownloadResult(
                            video_path=info.path,
                            language=lang,
                            status="error",
                            error="; ".join(search_errors),
                        )
                    )
                else:
                    results.append(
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
                    results.append(
                        SubtitleDownloadResult(
                            video_path=info.path,
                            language=lang,
                            status="not_found",
                            warning="skipped by user",
                        )
                    )
                    continue
                chosen_list = [picked]

            outcome = _try_download_candidates(provider_map, chosen_list, info, lang)
            if outcome is None:
                results.append(
                    SubtitleDownloadResult(
                        video_path=info.path,
                        language=lang,
                        status="not_found",
                    )
                )
            else:
                results.append(outcome)
                if outcome.status == "downloaded":
                    video_had_download = True
        if video_had_download:
            downloaded_videos.append(info.path)

    if downloaded_videos and refresh_plex and not dry_run:
        active_plex = plex_client
        if active_plex is None and config.plex_token:
            active_plex = PlexClient(config.plex_url, config.plex_token)
        if active_plex is not None:
            _, plex_warnings = active_plex.refresh_for_videos(downloaded_videos)
            warnings.extend(plex_warnings)

    return results, warnings
