"""Pure-stdlib subtitle providers: NapiProjekt, SubDL, and OpenSubtitles.com."""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Protocol

from qbit_cli.config import (
    SubsConfig,
    load_cached_token,
    save_cached_token,
)
from qbit_cli.models import SubtitleCandidate, VideoMediaInfo
from qbit_cli.subs_format import extract_srt_from_zip

NAPIPROJEKT_URL = "http://www.napiprojekt.pl/api/api-napiprojekt3.php"
SUBDL_API_URL = "https://api.subdl.com/api/v1/subtitles"
SUBDL_DL_BASE = "https://dl.subdl.com"
OPENSUBTITLES_API_BASE = "https://api.opensubtitles.com"
OPENSUBTITLES_USER_AGENT = "qsubs v1.0"
_TOKEN_TTL_SECONDS = 23 * 3600


class SubtitleProvider(Protocol):
    """Protocol implemented by all subtitle providers."""

    name: str

    def search(self, video: VideoMediaInfo, language: str) -> list[SubtitleCandidate]:
        """Return subtitle candidates matching video and language."""

    def download(self, candidate: SubtitleCandidate, video: VideoMediaInfo) -> bytes:
        """Download raw subtitle bytes for a chosen candidate."""


def select_provider_order(language: str, is_season_pack: bool) -> list[str]:
    """Return quota-smart provider query order for language and batch shape."""
    lang = language.lower()
    if lang == "pl":
        return ["napiprojekt", "subdl", "opensubtitles"]
    if is_season_pack:
        return ["subdl", "opensubtitles"]
    return ["opensubtitles", "subdl"]


def _candidate_has_edition(rel_low: str, edition: str) -> bool:
    if edition == "EXT":
        return "extended" in rel_low or " ext " in f" {rel_low} " or ".ext." in rel_low
    if edition == "DC":
        return "director" in rel_low or " dc " in f" {rel_low} " or ".dc." in rel_low
    return False


def score_candidate(
    candidate: SubtitleCandidate,
    video: VideoMediaInfo,
) -> SubtitleCandidate:
    """Compute sync-accuracy score and effective match_tier for a candidate."""
    tier = candidate.match_tier
    if tier == "hash":
        score = 1000
    elif tier == "release":
        score = 500
    else:
        score = 100

    rel_low = candidate.release_name.lower()
    group_match = bool(video.release_group and video.release_group.lower() in rel_low)
    src_match = bool(video.traits.source and video.traits.source.lower() in rel_low)
    res_match = bool(
        video.traits.resolution and video.traits.resolution.lower() in rel_low
    )

    if group_match:
        score += 200
    if src_match:
        score += 80
    if res_match:
        score += 30
    if tier == "title" and (group_match or (src_match and res_match)):
        tier = "release"
        score += 400

    if video.traits.edition:
        if _candidate_has_edition(rel_low, video.traits.edition):
            score += 90
        else:
            score -= 60
    elif _candidate_has_edition(rel_low, "EXT") or _candidate_has_edition(
        rel_low, "DC"
    ):
        score -= 40

    if candidate.hearing_impaired:
        score -= 40
    if candidate.forced:
        score -= 300
    score += min(max(candidate.download_count, 0) // 100, 20)

    return SubtitleCandidate(
        provider=candidate.provider,
        language=candidate.language,
        release_name=candidate.release_name,
        download_id=candidate.download_id,
        match_tier=tier,
        score=score,
        hearing_impaired=candidate.hearing_impaired,
        forced=candidate.forced,
        is_season_pack=candidate.is_season_pack,
        download_count=candidate.download_count,
        extra=candidate.extra,
    )


def _open_url(
    opener,
    request: urllib.request.Request,
    timeout: float,
) -> bytes:
    with opener.open(request, timeout=timeout) as resp:
        return resp.read()


class NapiProjektProvider:
    """Keyless Polish subtitle provider using NapiProjekt XML v3 API."""

    name = "napiprojekt"

    def __init__(self, timeout: float = 15.0, opener=None) -> None:
        self.timeout = timeout
        self._opener = opener or urllib.request.build_opener()
        self._cache: dict[str, bytes] = {}

    def _fetch_by_hash(self, napi_hash: str) -> bytes | None:
        payload = urllib.parse.urlencode(
            {
                "downloaded_subtitles_id": napi_hash,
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
        raw = _open_url(self._opener, req, self.timeout)
        root = ET.fromstring(raw)
        status_el = root.find("status")
        status_txt = (
            (status_el.text or "").strip().lower() if status_el is not None else ""
        )
        if status_txt in {"0", "failed", "error"}:
            return None
        content_el = root.find(".//subtitles/content")
        if content_el is None or not (content_el.text or "").strip():
            return None
        return base64.b64decode(content_el.text.strip())

    def search(self, video: VideoMediaInfo, language: str) -> list[SubtitleCandidate]:
        """Look up exact hash-matched Polish subtitles on NapiProjekt."""
        if language.lower() != "pl" or not video.napi_hash:
            return []
        raw_bytes = self._fetch_by_hash(video.napi_hash)
        if not raw_bytes:
            return []
        self._cache[video.napi_hash] = raw_bytes
        return [
            SubtitleCandidate(
                provider=self.name,
                language="pl",
                release_name=os.path.basename(video.path),
                download_id=video.napi_hash,
                match_tier="hash",
                score=1000,
            )
        ]

    def download(self, candidate: SubtitleCandidate, video: VideoMediaInfo) -> bytes:
        """Return cached NapiProjekt subtitle bytes (or re-fetch if uncached)."""
        cached = self._cache.get(candidate.download_id)
        if cached is not None:
            return cached
        raw_bytes = self._fetch_by_hash(candidate.download_id)
        if not raw_bytes:
            raise ValueError(
                f"NapiProjekt returned no subtitle for hash {candidate.download_id}"
            )
        self._cache[candidate.download_id] = raw_bytes
        return raw_bytes


class SubDLProvider:
    """SubDL REST API v1 provider with in-memory zip caching for season packs."""

    name = "subdl"

    def __init__(
        self,
        api_key: str,
        timeout: float = 15.0,
        opener=None,
    ) -> None:
        self.api_key = api_key
        self.timeout = timeout
        self._opener = opener or urllib.request.build_opener()
        self._zip_cache: dict[str, bytes] = {}

    def _query(self, params: dict[str, str | int]) -> list[dict]:
        full_params = {"api_key": self.api_key, **params}
        url = f"{SUBDL_API_URL}?{urllib.parse.urlencode(full_params)}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={"User-Agent": OPENSUBTITLES_USER_AGENT},
        )
        raw = _open_url(self._opener, req, self.timeout)
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return []
        subs = payload.get("subtitles")
        return subs if isinstance(subs, list) else []

    def search(self, video: VideoMediaInfo, language: str) -> list[SubtitleCandidate]:
        """Search SubDL by filename first, falling back to title/year/episode."""
        if not self.api_key:
            return []
        common: dict[str, str | int] = {
            "languages": language.upper(),
            "type": "tv" if video.is_episode else "movie",
            "subs_per_page": 30,
        }
        if video.is_episode and video.season is not None and video.episode is not None:
            common["season_number"] = video.season
            common["episode_number"] = video.episode

        items = self._query({**common, "file_name": os.path.basename(video.path)})
        if not items and video.title:
            fallback: dict[str, str | int] = {**common, "film_name": video.title}
            if video.year:
                fallback["year"] = video.year
            items = self._query(fallback)

        candidates: list[SubtitleCandidate] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_url = str(item.get("url") or "").strip()
            if not raw_url:
                continue
            dl_url = (
                raw_url
                if raw_url.startswith("http")
                else f"{SUBDL_DL_BASE}{raw_url if raw_url.startswith('/') else '/' + raw_url}"
            )
            rel_name = str(item.get("release_name") or item.get("name") or "").strip()
            is_pack = bool(
                item.get("episode") is None
                and (item.get("season") is not None or item.get("episode_end"))
            )
            candidates.append(
                SubtitleCandidate(
                    provider=self.name,
                    language=language.lower(),
                    release_name=rel_name,
                    download_id=dl_url,
                    match_tier="title",
                    hearing_impaired=bool(item.get("hi")),
                    is_season_pack=is_pack,
                )
            )
        return candidates

    def download(self, candidate: SubtitleCandidate, video: VideoMediaInfo) -> bytes:
        """Fetch zip archive (cached across season episodes) and extract SRT."""
        dl_url = candidate.download_id
        zip_bytes = self._zip_cache.get(dl_url)
        if zip_bytes is None:
            req = urllib.request.Request(
                dl_url,
                method="GET",
                headers={"User-Agent": OPENSUBTITLES_USER_AGENT},
            )
            zip_bytes = _open_url(self._opener, req, self.timeout)
            self._zip_cache[dl_url] = zip_bytes
        extracted = extract_srt_from_zip(zip_bytes, video)
        if extracted is None:
            raise ValueError(
                f"No matching subtitle found in SubDL archive for {os.path.basename(video.path)}"
            )
        return extracted


class OpenSubtitlesProvider:
    """OpenSubtitles.com REST API v1 provider with cached JWT login."""

    name = "opensubtitles"

    def __init__(
        self,
        api_key: str,
        username: str = "",
        password: str = "",
        token_cache_path: str | None = None,
        timeout: float = 15.0,
        opener=None,
    ) -> None:
        self.api_key = api_key
        self.username = username
        self.password = password
        self.token_cache_path = token_cache_path
        self.timeout = timeout
        self._opener = opener or urllib.request.build_opener()
        self._token = ""
        self._api_base = OPENSUBTITLES_API_BASE

    def _base_headers(self, token: str = "") -> dict[str, str]:
        headers = {
            "Api-Key": self.api_key,
            "User-Agent": OPENSUBTITLES_USER_AGENT,
            "Accept": "application/json",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _login(self) -> tuple[str, str]:
        if not self.username or not self.password:
            return "", OPENSUBTITLES_API_BASE
        body = json.dumps(
            {"username": self.username, "password": self.password}
        ).encode("utf-8")
        headers = {
            **self._base_headers(),
            "Content-Type": "application/json",
        }
        req = urllib.request.Request(
            f"{OPENSUBTITLES_API_BASE}/api/v1/login",
            data=body,
            method="POST",
            headers=headers,
        )
        raw = _open_url(self._opener, req, self.timeout)
        payload = json.loads(raw.decode("utf-8"))
        token = str(payload.get("token") or "").strip()
        raw_base = str(payload.get("base_url") or "").strip()
        if raw_base:
            base_url = (
                raw_base if raw_base.startswith("http") else f"https://{raw_base}"
            ).rstrip("/")
        else:
            base_url = OPENSUBTITLES_API_BASE
        if token:
            self._token = token
            self._api_base = base_url
            save_cached_token(
                token,
                base_url,
                time.time() + _TOKEN_TTL_SECONDS,
                path=self.token_cache_path,
            )
        return token, base_url

    def _ensure_token(self) -> tuple[str, str]:
        if self._token:
            return self._token, self._api_base
        cached_token, cached_base = load_cached_token(path=self.token_cache_path)
        if cached_token:
            self._token = cached_token
            self._api_base = cached_base or OPENSUBTITLES_API_BASE
            return self._token, self._api_base
        return self._login()

    def _search_raw(self, params: dict[str, str | int]) -> list[dict]:
        url = f"{self._api_base}/api/v1/subtitles?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, method="GET", headers=self._base_headers())
        raw = _open_url(self._opener, req, self.timeout)
        payload = json.loads(raw.decode("utf-8"))
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, list) else []

    def search(self, video: VideoMediaInfo, language: str) -> list[SubtitleCandidate]:
        """Search OpenSubtitles by moviehash + metadata, falling back to query."""
        if not self.api_key:
            return []
        base_params: dict[str, str | int] = {"languages": language.lower()}
        if video.title:
            base_params["query"] = video.title
        if video.year:
            base_params["year"] = video.year
        if video.is_episode and video.season is not None and video.episode is not None:
            base_params["season_number"] = video.season
            base_params["episode_number"] = video.episode

        items: list[dict] = []
        if video.os_hash:
            items = self._search_raw({**base_params, "moviehash": video.os_hash})
        if not items and video.title:
            items = self._search_raw(base_params)

        regular: list[SubtitleCandidate] = []
        forced_only: list[SubtitleCandidate] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes")
            if not isinstance(attrs, dict):
                continue
            files = attrs.get("files")
            if not isinstance(files, list) or not files:
                continue
            first_file = files[0]
            file_id = (
                first_file.get("file_id") if isinstance(first_file, dict) else None
            )
            if file_id is None:
                continue
            is_forced = bool(attrs.get("foreign_parts_only"))
            cand = SubtitleCandidate(
                provider=self.name,
                language=language.lower(),
                release_name=str(
                    attrs.get("release") or first_file.get("file_name") or ""
                ).strip(),
                download_id=str(file_id),
                match_tier="hash" if attrs.get("moviehash_match") else "title",
                hearing_impaired=bool(attrs.get("hearing_impaired")),
                forced=is_forced,
                download_count=int(attrs.get("download_count") or 0),
            )
            if is_forced:
                forced_only.append(cand)
            else:
                regular.append(cand)
        return regular if regular else forced_only

    def _request_download_link(
        self,
        file_id: int,
        token: str,
        base_url: str,
    ) -> str:
        body = json.dumps({"file_id": file_id, "sub_format": "srt"}).encode("utf-8")
        headers = {
            **self._base_headers(token=token),
            "Content-Type": "application/json",
        }
        req = urllib.request.Request(
            f"{base_url}/api/v1/download",
            data=body,
            method="POST",
            headers=headers,
        )
        raw = _open_url(self._opener, req, self.timeout)
        payload = json.loads(raw.decode("utf-8"))
        link = str(payload.get("link") or "").strip()
        if not link:
            raise ValueError(
                f"OpenSubtitles download response missing link for file_id={file_id}"
            )
        return link

    def download(self, candidate: SubtitleCandidate, video: VideoMediaInfo) -> bytes:
        """Request a temporary download link (retrying login once on 401) and fetch."""
        file_id = int(candidate.download_id)
        token, base_url = self._ensure_token()
        try:
            link = self._request_download_link(file_id, token, base_url)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and self.username and self.password:
                self._token = ""
                token, base_url = self._login()
                link = self._request_download_link(file_id, token, base_url)
            else:
                raise
        req = urllib.request.Request(
            link,
            method="GET",
            headers={"User-Agent": OPENSUBTITLES_USER_AGENT},
        )
        return _open_url(self._opener, req, self.timeout)


def build_providers(
    config: SubsConfig,
    token_cache_path: str | None = None,
) -> dict[str, SubtitleProvider]:
    """Build available subtitle providers from SubsConfig."""
    providers: dict[str, SubtitleProvider] = {"napiprojekt": NapiProjektProvider()}
    if config.subdl_api_key:
        providers["subdl"] = SubDLProvider(api_key=config.subdl_api_key)
    if config.opensubtitles_api_key:
        providers["opensubtitles"] = OpenSubtitlesProvider(
            api_key=config.opensubtitles_api_key,
            username=config.opensubtitles_username,
            password=config.opensubtitles_password,
            token_cache_path=token_cache_path,
        )
    return providers
