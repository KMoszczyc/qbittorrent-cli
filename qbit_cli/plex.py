"""Pure-stdlib Plex Media Server HTTP client for partial scans and metadata refresh."""

from __future__ import annotations

import os
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


def _norm_plex_path(path: str) -> str:
    text = path.strip().replace("\\", "/")
    while "//" in text and not text.startswith("//"):
        text = text.replace("//", "/")
    if len(text) > 1:
        text = text.rstrip("/")
    return text


class PlexClient:
    """Minimal Plex API client to make newly downloaded SRTs appear immediately."""

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float = 10.0,
        opener=None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.timeout = timeout
        self._opener = opener or urllib.request.build_opener()

    def _request(self, method: str, path: str) -> bytes:
        headers = {
            "X-Plex-Token": self.token,
            "Accept": "application/xml",
        }
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            method=method,
            headers=headers,
        )
        with self._opener.open(req, timeout=self.timeout) as resp:
            return resp.read()

    def get_sections(self) -> list[tuple[str, str, list[str]]]:
        """Return [(section_id, section_type, [location_paths]), ...] from Plex."""
        raw = self._request("GET", "/library/sections")
        root = ET.fromstring(raw)
        sections: list[tuple[str, str, list[str]]] = []
        for directory in root.findall("Directory"):
            sec_id = str(directory.get("key") or "").strip()
            sec_type = str(directory.get("type") or "").strip()
            locations = [
                str(loc.get("path") or "").strip()
                for loc in directory.findall("Location")
                if str(loc.get("path") or "").strip()
            ]
            if sec_id and locations:
                sections.append((sec_id, sec_type, locations))
        return sections

    def find_section_for_path(
        self,
        path: str,
        sections: list[tuple[str, str, list[str]]] | None = None,
    ) -> tuple[str, str] | None:
        """Return (section_id, section_type) matching the longest location prefix."""
        sec_list = sections if sections is not None else self.get_sections()
        norm_target = _norm_plex_path(path).lower()
        best_match: tuple[int, str, str] | None = None
        for sec_id, sec_type, locations in sec_list:
            for loc in locations:
                norm_loc = _norm_plex_path(loc).lower()
                if norm_target == norm_loc or norm_target.startswith(f"{norm_loc}/"):
                    length = len(norm_loc)
                    if best_match is None or length > best_match[0]:
                        best_match = (length, sec_id, sec_type)
        if best_match is None:
            return None
        return best_match[1], best_match[2]

    def refresh_path(self, section_id: str, folder_path: str) -> None:
        """Trigger a partial library scan for folder_path."""
        query = urllib.parse.urlencode({"path": folder_path})
        self._request("GET", f"/library/sections/{section_id}/refresh?{query}")

    def find_rating_keys_for_paths(
        self,
        section_id: str,
        section_type: str,
        video_paths: list[str],
    ) -> list[str]:
        """Return Plex ratingKeys whose Media/Part file matches any of video_paths."""
        if not video_paths:
            return []
        target_set = {_norm_plex_path(p).lower() for p in video_paths}
        query = "?type=4" if section_type == "show" else ""
        raw = self._request("GET", f"/library/sections/{section_id}/all{query}")
        root = ET.fromstring(raw)
        rating_keys: list[str] = []
        seen: set[str] = set()
        for video in root.findall(".//Video"):
            rk = str(video.get("ratingKey") or "").strip()
            if not rk or rk in seen:
                continue
            for part in video.findall(".//Part"):
                file_attr = str(part.get("file") or "").strip()
                if file_attr and _norm_plex_path(file_attr).lower() in target_set:
                    seen.add(rk)
                    rating_keys.append(rk)
                    break
        return rating_keys

    def refresh_metadata(self, rating_key: str) -> None:
        """Trigger metadata refresh for a specific Plex item by ratingKey."""
        self._request("PUT", f"/library/metadata/{rating_key}/refresh")

    def refresh_for_videos(self, video_paths: list[str]) -> tuple[int, list[str]]:
        """Trigger partial folder scans and item metadata refreshes for video_paths."""
        if not video_paths or not self.token:
            return 0, []
        warnings: list[str] = []
        refreshed = 0
        try:
            sections = self.get_sections()
        except (urllib.error.URLError, OSError, ET.ParseError, ValueError) as exc:
            return 0, [f"Plex sections lookup failed: {exc}"]

        grouped: dict[tuple[str, str], list[str]] = {}
        for vpath in video_paths:
            match = self.find_section_for_path(vpath, sections=sections)
            if match is None:
                warnings.append(f"No Plex library section matched path: {vpath}")
                continue
            grouped.setdefault(match, []).append(vpath)

        for (sec_id, sec_type), paths in grouped.items():
            folders = sorted({os.path.dirname(p) or p for p in paths})
            for folder in folders:
                try:
                    self.refresh_path(sec_id, folder)
                    refreshed += 1
                except (urllib.error.URLError, OSError, ValueError) as exc:
                    warnings.append(f"Plex folder scan failed for {folder}: {exc}")
            try:
                rating_keys = self.find_rating_keys_for_paths(sec_id, sec_type, paths)
                for rk in rating_keys:
                    try:
                        self.refresh_metadata(rk)
                        refreshed += 1
                    except (urllib.error.URLError, OSError, ValueError) as exc:
                        warnings.append(
                            f"Plex metadata refresh failed for ratingKey={rk}: {exc}"
                        )
            except (urllib.error.URLError, OSError, ET.ParseError, ValueError) as exc:
                warnings.append(f"Plex item lookup failed for section {sec_id}: {exc}")
        return refreshed, warnings
