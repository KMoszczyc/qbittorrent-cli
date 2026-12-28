"""Tests for qbit_cli.subs_providers."""

from __future__ import annotations

import base64
import io
import json
import urllib.error
import zipfile
from pathlib import Path

import pytest

from qbit_cli.config import SubsConfig
from qbit_cli.models import ReleaseTraits, SubtitleCandidate, VideoMediaInfo
from qbit_cli.subs_providers import (
    NapiProjektProvider,
    OpenSubtitlesProvider,
    SubDLProvider,
    build_providers,
    score_candidate,
    select_provider_order,
)


class _BytesResp:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> _BytesResp:
        return self

    def __exit__(self, *args) -> None:
        return None


class _FakeOpener:
    def __init__(self, responses: list[bytes | Exception]) -> None:
        self._responses = list(responses)
        self.requests: list = []

    def open(self, req, timeout: float = 15.0) -> _BytesResp:
        self.requests.append(req)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _BytesResp(item)


@pytest.mark.parametrize(
    ("lang", "is_pack", "expected"),
    [
        ("pl", False, ["napiprojekt", "subdl", "opensubtitles"]),
        ("pl", True, ["napiprojekt", "subdl", "opensubtitles"]),
        ("en", False, ["opensubtitles", "subdl"]),
        ("en", True, ["subdl", "opensubtitles"]),
    ],
)
def test_select_provider_order(lang: str, is_pack: bool, expected: list[str]) -> None:
    assert select_provider_order(lang, is_pack) == expected


def test_score_candidate_prefers_hash_release_and_non_sdh() -> None:
    video = VideoMediaInfo(
        path="/media/LOTR.2001.EXTENDED.1080p.BluRay.x265-FLUX.mkv",
        title="LOTR",
        year=2001,
        release_group="FLUX",
        traits=ReleaseTraits(resolution="1080p", source="BluRay", edition="EXT"),
    )
    hash_c = score_candidate(
        SubtitleCandidate("os", "en", "LOTR.2001", "1", match_tier="hash"), video
    )
    rel_c = score_candidate(
        SubtitleCandidate(
            "subdl",
            "en",
            "LOTR.2001.EXTENDED.1080p.BluRay-FLUX",
            "2",
            match_tier="title",
        ),
        video,
    )
    sdh_c = score_candidate(
        SubtitleCandidate(
            "subdl",
            "en",
            "LOTR.2001.EXTENDED.1080p.BluRay-FLUX",
            "3",
            match_tier="title",
            hearing_impaired=True,
        ),
        video,
    )
    loose_c = score_candidate(
        SubtitleCandidate("subdl", "en", "LOTR.2001.WEB-DL", "4", match_tier="title"),
        video,
    )
    assert hash_c.score > rel_c.score > sdh_c.score > loose_c.score
    assert rel_c.match_tier == "release"
    assert loose_c.match_tier == "title"


def test_napiprojekt_provider_caches_xml_base64_and_handles_missing() -> None:
    sub_bytes = "1\n00:00:01,000 --> 00:00:02,000\nCześć\n".encode("utf-8")
    b64 = base64.b64encode(sub_bytes).decode("ascii")
    xml_ok = (
        f"<result><status>success</status>"
        f"<subtitles><content>{b64}</content></subtitles></result>"
    ).encode("utf-8")
    opener = _FakeOpener([xml_ok])
    provider = NapiProjektProvider(opener=opener)
    video = VideoMediaInfo(path="/m.mkv", title="M", napi_hash="deadbeef")

    assert provider.search(video, "en") == []
    cands = provider.search(video, "pl")
    assert len(cands) == 1
    assert cands[0].match_tier == "hash"
    assert provider.download(cands[0], video) == sub_bytes
    assert len(opener.requests) == 1
    body = opener.requests[0].data or b""
    assert b"mode=1" in body
    assert b"downloaded_subtitles_txt=1" in body

    no_status_xml = (
        f"<result><subtitles><content>{b64}</content></subtitles></result>"
    ).encode("utf-8")
    no_status_cands = NapiProjektProvider(opener=_FakeOpener([no_status_xml])).search(
        video, "pl"
    )
    assert len(no_status_cands) == 1

    status_o_xml = (
        f"<result><status>O</status>"
        f"<subtitles><content>{b64}</content></subtitles></result>"
    ).encode("utf-8")
    assert (
        len(NapiProjektProvider(opener=_FakeOpener([status_o_xml])).search(video, "pl"))
        == 1
    )

    neg_opener = _FakeOpener([b"<result><status>0</status></result>"])
    assert NapiProjektProvider(opener=neg_opener).search(video, "pl") == []

    miss_opener = _FakeOpener(
        [b"<result><response_time>0.011 s.</response_time></result>"]
    )
    assert NapiProjektProvider(opener=miss_opener).search(video, "pl") == []


def test_subdl_provider_search_fallback_and_zip_cache() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Show.S01E01.srt", b"1\n00:00:01,000 --> 00:00:02,000\nEp1\n")
        zf.writestr("Show.S01E02.srt", b"1\n00:00:01,000 --> 00:00:02,000\nEp2\n")
    zip_data = buf.getvalue()

    opener = _FakeOpener(
        [
            json.dumps({"subtitles": []}).encode("utf-8"),
            json.dumps(
                {
                    "subtitles": [
                        {
                            "url": "/subtitle/123-456.zip",
                            "release_name": "Show.S01.WEB-DL",
                            "hi": False,
                            "season": 1,
                        }
                    ]
                }
            ).encode("utf-8"),
            zip_data,
        ]
    )
    provider = SubDLProvider(api_key="k", opener=opener)
    ep1 = VideoMediaInfo(path="/Show.S01E01.mkv", title="Show", season=1, episode=1)
    ep2 = VideoMediaInfo(path="/Show.S01E02.mkv", title="Show", season=1, episode=2)

    cands = provider.search(ep1, "en")
    assert len(cands) == 1
    assert cands[0].is_season_pack is True
    assert cands[0].download_id == "https://dl.subdl.com/subtitle/123-456.zip"

    assert b"Ep1" in provider.download(cands[0], ep1)
    assert b"Ep2" in provider.download(cands[0], ep2)
    # 2 searches + only 1 zip download across both episodes
    assert len(opener.requests) == 3
    assert opener.requests[-1].get_header("User-agent") == "qsubs v1.0"


def test_opensubtitles_provider_search_login_and_401_retry(tmp_path: Path) -> None:
    cache_file = str(tmp_path / "tok.json")
    search_resp = json.dumps(
        {
            "data": [
                {
                    "attributes": {
                        "release": "Dune.2024.WEB-DL-FLUX",
                        "moviehash_match": True,
                        "hearing_impaired": False,
                        "foreign_parts_only": False,
                        "download_count": 500,
                        "files": [{"file_id": 42, "file_name": "dune.srt"}],
                    }
                }
            ]
        }
    ).encode("utf-8")
    login_resp = json.dumps(
        {"token": "jwt-1", "base_url": "api.opensubtitles.com"}
    ).encode("utf-8")
    dl_json = json.dumps({"link": "https://cdn.example/dune.srt"}).encode("utf-8")
    srt_bytes = b"1\n00:00:01,000 --> 00:00:02,000\nDune\n"
    err_401 = urllib.error.HTTPError("https://api", 401, "Unauthorized", {}, None)

    opener = _FakeOpener(
        [search_resp, login_resp, err_401, login_resp, dl_json, srt_bytes]
    )
    provider = OpenSubtitlesProvider(
        api_key="os-key",
        username="u",
        password="p",
        token_cache_path=cache_file,
        opener=opener,
    )
    video = VideoMediaInfo(
        path="/Dune.2024.mkv", title="Dune", year=2024, os_hash="0123456789abcdef"
    )
    cands = provider.search(video, "en")
    assert len(cands) == 1
    assert cands[0].match_tier == "hash"
    assert cands[0].download_id == "42"
    assert provider.download(cands[0], video) == srt_bytes
    assert opener.requests[-1].get_header("User-agent") == "qsubs v1.0"


def test_build_providers_respects_configured_keys() -> None:
    only_napi = build_providers(SubsConfig())
    assert list(only_napi.keys()) == ["napiprojekt"]

    all_three = build_providers(
        SubsConfig(subdl_api_key="s", opensubtitles_api_key="o")
    )
    assert set(all_three.keys()) == {"napiprojekt", "subdl", "opensubtitles"}
