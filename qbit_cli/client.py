"""HTTP client for the qBittorrent WebUI v2 API using Python stdlib."""

from __future__ import annotations

import http.cookiejar
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from qbit_cli.models import SearchResult, TorrentInfo
from qbit_cli.utils import extract_search_id, find_new_hashes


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

    def _request(self, method: str, url: str, data: bytes | None = None) -> str:
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Referer": f"{self.base_url}/"},
            method=method,
        )
        with self._opener.open(req, timeout=self.timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")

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
        self, query: str, poll_interval: float = 0.5
    ) -> list[SearchResult]:
        """Run a qBittorrent search job, poll until finished, and clean up."""
        start_raw = self.api_post(
            "/api/v2/search/start",
            {"pattern": query, "plugins": "all", "category": "all"},
        )
        search_id = extract_search_id(start_raw)
        try:
            while True:
                time.sleep(poll_interval)
                status_list = json.loads(
                    self.api_get("/api/v2/search/status", {"id": search_id})
                )
                if not status_list or status_list[0].get("status") != "Running":
                    break
            results_data = json.loads(
                self.api_get(
                    "/api/v2/search/results",
                    {"id": search_id, "limit": 200, "offset": 0},
                )
            )
            return [SearchResult.from_api(r) for r in results_data.get("results", [])]
        finally:
            for cleanup_path in ("/api/v2/search/stop", "/api/v2/search/delete"):
                try:
                    self.api_post(cleanup_path, {"id": search_id})
                except urllib.error.URLError:
                    pass

    def add_torrent(self, download_url: str, save_path: str) -> str:
        """Queue a torrent download in qBittorrent with an explicit save path."""
        return self.api_post(
            "/api/v2/torrents/add",
            {
                "urls": download_url,
                "savepath": save_path,
                "autoTMM": "false",
            },
        )

    def get_torrents(self, filter_name: str = "all") -> list[TorrentInfo]:
        """Fetch torrents from /api/v2/torrents/info matching filter_name."""
        raw = self.api_get("/api/v2/torrents/info", {"filter": filter_name})
        payload = json.loads(raw)
        if not isinstance(payload, list):
            raise ValueError(f"Unexpected torrents/info response: {raw}")
        return [TorrentInfo.from_api(item) for item in payload]

    def wait_for_new_torrents(
        self,
        before_hashes: set[str],
        timeout: float = 8.0,
        poll_interval: float = 0.5,
    ) -> set[str]:
        """Poll briefly after adding a torrent until new hash(es) appear."""
        deadline = time.monotonic() + timeout
        while True:
            current = self.get_torrents("all")
            new_hashes = find_new_hashes(before_hashes, current)
            if new_hashes:
                return new_hashes
            if time.monotonic() >= deadline:
                return set()
            time.sleep(poll_interval)
