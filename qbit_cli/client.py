"""HTTP client for the qBittorrent WebUI v2 API using Python stdlib."""

from __future__ import annotations

import http.cookiejar
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter

from qbit_cli.models import ProbeResult, SearchResult, TorrentInfo
from qbit_cli.utils import extract_search_id, find_new_hashes, probe_existing_torrent

logger = logging.getLogger(__name__)

DEFAULT_SEARCH_PLUGINS = "enabled"
DEFAULT_SEARCH_TIMEOUT = 10.0
SEARCH_MIN_WAIT = 4.0
SEARCH_PLATEAU_WINDOW = 0.0
SEARCH_RESULTS_LIMIT = 500


def _read_http_error_body(exc: urllib.error.HTTPError) -> str:
    """Extract decoded body text from an HTTPError, falling back to HTTP status text.

    Args:
        exc: HTTPError raised by urllib opener.

    Returns:
        Non-empty response body string or 'HTTP <code>: <reason>'.
    """
    body = ""
    if exc.fp is not None:
        body = exc.read().decode("utf-8", errors="replace").strip()
    return body or f"HTTP {exc.code}: {exc.reason}"


class QBitClient:
    """Thin stdlib client for qBittorrent WebUI API v2."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 15.0,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        if opener is None:
            cookie_jar = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(cookie_jar)
            )
        self._opener = opener
        self.last_search_timed_out: bool = False

    def _request(self, method: str, url: str, data: bytes | None = None) -> str:
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Referer": f"{self.base_url}/"},
            method=method,
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            logger.warning("HTTP error %s %s: %s", method, url, exc)
            raise
        except urllib.error.URLError as exc:
            logger.warning("URL error %s %s: %s", method, url, exc)
            raise

    def api_get(self, path: str, params: dict | None = None) -> str:
        """Send a GET request with query parameters to qBittorrent."""
        query = urllib.parse.urlencode(params or {})
        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{query}"
        return self._request("GET", url)

    def api_post(self, path: str, data: dict | None = None) -> str:
        """Send a form-encoded POST request to qBittorrent."""
        body = urllib.parse.urlencode(data or {}).encode("utf-8")
        return self._request("POST", f"{self.base_url}{path}", data=body)

    def search_torrents(
        self,
        query: str,
        poll_interval: float = 0.2,
        max_wait: float = DEFAULT_SEARCH_TIMEOUT,
        min_wait: float = SEARCH_MIN_WAIT,
        plateau_window: float = SEARCH_PLATEAU_WINDOW,
        plugins: str = DEFAULT_SEARCH_PLUGINS,
    ) -> list[SearchResult]:
        """Run a qBittorrent search job, poll incrementally, filter errors, and clean up."""
        self.last_search_timed_out = False
        logger.info(
            "search start query=%r plugins=%s max_wait=%.1fs plateau=%.1fs",
            query,
            plugins,
            max_wait,
            plateau_window,
        )
        start_raw = self.api_post(
            "/api/v2/search/start",
            {"pattern": query, "plugins": plugins, "category": "all"},
        )
        search_id = extract_search_id(start_raw)
        start_ts = time.monotonic()
        last_growth_ts = start_ts
        last_valid_total = 0
        raw_offset = 0
        poll_count = 0
        error_count = 0
        stop_reason = "stopped"
        valid_results: list[SearchResult] = []
        try:
            while True:
                time.sleep(poll_interval)
                remaining = SEARCH_RESULTS_LIMIT - raw_offset
                if remaining <= 0:
                    stop_reason = "limit_reached"
                    break
                poll_count += 1
                results_data = json.loads(
                    self.api_get(
                        "/api/v2/search/results",
                        {"id": search_id, "limit": remaining, "offset": raw_offset},
                    )
                )
                batch = results_data.get("results") or []
                raw_offset += len(batch)
                for raw_item in batch:
                    item = SearchResult.from_api(raw_item)
                    if item.is_plugin_error:
                        error_count += 1
                    else:
                        valid_results.append(item)
                status = results_data.get("status")
                if batch or status != "Running":
                    logger.debug(
                        "search id=%s poll=%d elapsed=%.2fs status=%s batch=%d valid=%d errors=%d",
                        search_id,
                        poll_count,
                        time.monotonic() - start_ts,
                        status,
                        len(batch),
                        len(valid_results),
                        error_count,
                    )
                if status != "Running":
                    stop_reason = "stopped"
                    break
                if raw_offset >= SEARCH_RESULTS_LIMIT:
                    stop_reason = "limit_reached"
                    break
                if max_wait > 0:
                    now = time.monotonic()
                    elapsed = now - start_ts
                    valid_total = len(valid_results)
                    if valid_total > last_valid_total:
                        last_valid_total = valid_total
                        last_growth_ts = now
                    effective_min_wait = min(min_wait, max_wait)
                    if elapsed >= max_wait:
                        self.last_search_timed_out = True
                        stop_reason = "timeout"
                        break
                    if (
                        plateau_window > 0
                        and elapsed >= effective_min_wait
                        and valid_total > 0
                        and (now - last_growth_ts) >= plateau_window
                    ):
                        self.last_search_timed_out = True
                        stop_reason = "plateau"
                        break
            engine_counts = Counter(r.engine_name or "unknown" for r in valid_results)
            engine_summary = ", ".join(
                f"{name}={count}" for name, count in sorted(engine_counts.items())
            )
            logger.info(
                "search done id=%s reason=%s elapsed=%.2fs polls=%d valid=%d errors=%d engines=%s",
                search_id,
                stop_reason,
                time.monotonic() - start_ts,
                poll_count,
                len(valid_results),
                error_count,
                engine_summary or "none",
            )
            return valid_results
        finally:
            for cleanup_path in ("/api/v2/search/stop", "/api/v2/search/delete"):
                try:
                    self.api_post(cleanup_path, {"id": search_id})
                except urllib.error.URLError:
                    pass

    def add_torrent(
        self, download_url: str, save_path: str, downloader: str = ""
    ) -> str:
        """Queue a torrent download in qBittorrent with an explicit save path."""
        payload = {
            "urls": download_url,
            "savepath": save_path,
            "autoTMM": "false",
        }
        if downloader and not download_url.lower().startswith("magnet:"):
            try:
                return self.api_post(
                    "/api/v2/torrents/add",
                    {**payload, "downloader": downloader},
                )
            except urllib.error.HTTPError as exc:
                if exc.code == 409:
                    return _read_http_error_body(exc)
                if exc.code not in {400, 415}:
                    raise
        try:
            return self.api_post("/api/v2/torrents/add", payload)
        except urllib.error.HTTPError as exc:
            if exc.code in {409, 415}:
                return _read_http_error_body(exc)
            raise

    def delete_torrents(self, hashes: set[str], delete_files: bool = True) -> None:
        """Delete the specified torrent hashes from qBittorrent."""
        if not hashes:
            return
        self.api_post(
            "/api/v2/torrents/delete",
            {
                "hashes": "|".join(sorted(hashes)),
                "deleteFiles": "true" if delete_files else "false",
            },
        )

    def get_torrents(self, filter_name: str = "all") -> list[TorrentInfo]:
        """Fetch torrents from /api/v2/torrents/info matching filter_name."""
        raw = self.api_get("/api/v2/torrents/info", {"filter": filter_name})
        payload = json.loads(raw)
        if not isinstance(payload, list):
            raise ValueError(f"Unexpected torrents/info response: {raw}")
        return [TorrentInfo.from_api(item) for item in payload]

    def get_preferences(self) -> dict:
        """Fetch application preferences from /api/v2/app/preferences."""
        raw = self.api_get("/api/v2/app/preferences")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError(f"Unexpected app/preferences response: {raw}")
        return payload

    def set_preferences(self, prefs: dict) -> None:
        """Update application preferences via /api/v2/app/setPreferences."""
        self.api_post("/api/v2/app/setPreferences", {"json": json.dumps(prefs)})

    def wait_for_new_torrents(
        self,
        before_hashes: set[str],
        timeout: float = 8.0,
        poll_interval: float = 0.5,
        expected_hashes: set[str] | None = None,
    ) -> set[str]:
        """Poll briefly after adding a torrent until new or expected hash(es) appear."""
        expected = {h.lower() for h in (expected_hashes or set()) if h}
        deadline = time.monotonic() + timeout
        while True:
            current = self.get_torrents("all")
            new_hashes = find_new_hashes(before_hashes, current)
            if new_hashes:
                return new_hashes
            if expected:
                matched = {
                    t.hash
                    for t in current
                    if t.hash
                    and (
                        t.hash.lower() in expected or t.infohash_v1.lower() in expected
                    )
                }
                if matched:
                    return matched
            if time.monotonic() >= deadline:
                return set()
            time.sleep(poll_interval)

    def verify_added_torrent(
        self,
        before_hashes: set[str],
        expected_hash: str | None = None,
        appear_timeout: float = 6.0,
        meta_timeout: float = 12.0,
        poll_interval: float = 0.5,
    ) -> ProbeResult:
        """Wait for a newly queued torrent to resolve metadata and show live seeds."""
        start = time.monotonic()
        discovered_new: set[str] = set()
        expected = expected_hash.lower() if expected_hash else None

        while True:
            current = self.get_torrents("all")
            discovered_new |= find_new_hashes(before_hashes, current)

            if not discovered_new and expected:
                existing_probe = probe_existing_torrent(current, expected)
                if existing_probe is not None:
                    logger.info(
                        "verify_added_torrent ok=%s hashes=%d reason=%r",
                        existing_probe.ok,
                        len(existing_probe.hashes),
                        existing_probe.reason,
                    )
                    return existing_probe

            if discovered_new:
                targets = [t for t in current if t.hash in discovered_new]
                if targets and all(t.is_failed_state for t in targets):
                    self.delete_torrents(discovered_new, delete_files=True)
                    probe = ProbeResult(
                        ok=False,
                        hashes=set(),
                        reason=f"Torrent entered '{targets[0].state}' state",
                    )
                    logger.info(
                        "verify_added_torrent ok=%s hashes=%d reason=%r",
                        probe.ok,
                        len(probe.hashes),
                        probe.reason,
                    )
                    return probe
                if any(t.has_live_swarm for t in targets):
                    probe = ProbeResult(ok=True, hashes=discovered_new)
                    logger.info(
                        "verify_added_torrent ok=%s hashes=%d reason=%r",
                        probe.ok,
                        len(probe.hashes),
                        probe.reason,
                    )
                    return probe

            now = time.monotonic()
            if not discovered_new and now >= start + appear_timeout:
                probe = ProbeResult(
                    ok=False,
                    hashes=set(),
                    reason="Torrent failed to appear in qBittorrent",
                )
                logger.info(
                    "verify_added_torrent ok=%s hashes=%d reason=%r",
                    probe.ok,
                    len(probe.hashes),
                    probe.reason,
                )
                return probe
            if discovered_new and now >= start + meta_timeout:
                self.delete_torrents(discovered_new, delete_files=True)
                probe = ProbeResult(
                    ok=False,
                    hashes=set(),
                    reason="No metadata or active seeds found",
                )
                logger.info(
                    "verify_added_torrent ok=%s hashes=%d reason=%r",
                    probe.ok,
                    len(probe.hashes),
                    probe.reason,
                )
                return probe
            time.sleep(poll_interval)
