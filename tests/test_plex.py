"""Tests for qbit_cli.plex."""

from __future__ import annotations

import urllib.error

from qbit_cli.plex import PlexClient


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

    def open(self, req, timeout: float = 10.0) -> _BytesResp:
        self.requests.append(req)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _BytesResp(item)


_SECTIONS_XML = b"""
<MediaContainer>
  <Directory key="1" type="movie" title="Movies">
    <Location id="1" path="/media/plex/Movies" />
  </Directory>
  <Directory key="2" type="show" title="Series">
    <Location id="2" path="/media/plex/Series" />
  </Directory>
</MediaContainer>
"""

_MOVIES_XML = b"""
<MediaContainer>
  <Video ratingKey="101" title="Dune">
    <Media>
      <Part file="/media/plex/Movies/Dune.2024/Dune.mkv" />
    </Media>
  </Video>
</MediaContainer>
"""


def test_plex_client_sections_match_and_refresh() -> None:
    opener = _FakeOpener([_SECTIONS_XML, b"", _MOVIES_XML, b""])
    client = PlexClient("http://127.0.0.1:32400/", "tok123", opener=opener)

    refreshed, warnings = client.refresh_for_videos(
        ["/media/plex/Movies/Dune.2024/Dune.mkv"]
    )
    assert refreshed == 2
    assert warnings == []
    assert opener.requests[0].full_url.endswith("/library/sections")
    assert opener.requests[0].get_header("X-plex-token") == "tok123"
    assert "/library/sections/1/refresh?path=" in opener.requests[1].full_url
    assert opener.requests[2].full_url.endswith("/library/sections/1/all")
    assert opener.requests[3].method == "PUT"
    assert opener.requests[3].full_url.endswith("/library/metadata/101/refresh")


def test_plex_client_handles_unreachable_server_and_unmatched_path() -> None:
    err_opener = _FakeOpener([urllib.error.URLError("down")])
    client = PlexClient("http://127.0.0.1:32400", "tok", opener=err_opener)
    refreshed, warnings = client.refresh_for_videos(["/media/plex/Movies/A.mkv"])
    assert refreshed == 0
    assert any("sections lookup failed" in w for w in warnings)

    unmatched_opener = _FakeOpener([_SECTIONS_XML])
    client2 = PlexClient("http://127.0.0.1:32400", "tok", opener=unmatched_opener)
    refreshed2, warnings2 = client2.refresh_for_videos(["/other/place/A.mkv"])
    assert refreshed2 == 0
    assert any("No Plex library section" in w for w in warnings2)
