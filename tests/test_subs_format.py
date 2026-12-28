"""Tests for qbit_cli.subs_format."""

from __future__ import annotations

import io
import zipfile

import pytest

from qbit_cli.models import VideoMediaInfo
from qbit_cli.subs_format import (
    convert_microdvd_to_srt,
    convert_mpl2_to_srt,
    convert_tmplayer_to_srt,
    convert_to_srt,
    convert_vtt_to_srt,
    decode_subtitle_bytes,
    detect_subtitle_format,
    extract_srt_from_zip,
    normalize_subtitle_to_utf8_srt,
)


def test_decode_subtitle_bytes_handles_utf8_bom_and_cp1250() -> None:
    sample_pl = "Zażółć gęślą jaźń"
    assert decode_subtitle_bytes(sample_pl.encode("utf-8-sig"), "pl") == sample_pl
    assert decode_subtitle_bytes(sample_pl.encode("utf-8"), "pl") == sample_pl
    assert decode_subtitle_bytes(sample_pl.encode("cp1250"), "pl") == sample_pl


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1\n00:00:01,000 --> 00:00:02,000\nHello", "srt"),
        ("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello", "vtt"),
        ("[10][30]Cześć|/świecie", "mpl2"),
        ("{25}{75}Hello|world", "microdvd"),
        ("00:01:02:First line", "tmplayer"),
        ("random plain text", "unknown"),
    ],
)
def test_detect_subtitle_format(text: str, expected: str) -> None:
    assert detect_subtitle_format(text) == expected


def test_convert_mpl2_to_srt() -> None:
    raw = "[10][35]Pierwsza linia|/Druga linia\n[50][80]Koniec"
    srt = convert_mpl2_to_srt(raw)
    assert "1\n00:00:01,000 --> 00:00:03,500\nPierwsza linia\n<i>Druga linia</i>" in srt
    assert "2\n00:00:05,000 --> 00:00:08,000\nKoniec" in srt


def test_convert_microdvd_to_srt_uses_header_fps() -> None:
    raw = "{1}{1}25.000\n{25}{75}{y:i}Hello|World"
    srt = convert_microdvd_to_srt(raw, fps=23.976)
    assert "1\n00:00:01,000 --> 00:00:03,000\nHello\nWorld" in srt


def test_convert_tmplayer_to_srt() -> None:
    raw = "00:00:10:Line one\n00:00:12:Line two\n00:00:30:Line three"
    srt = convert_tmplayer_to_srt(raw)
    assert "1\n00:00:10,000 --> 00:00:12,000\nLine one" in srt
    assert "2\n00:00:12,000 --> 00:00:16,000\nLine two" in srt
    assert "3\n00:00:30,000 --> 00:00:34,000\nLine three" in srt


def test_convert_vtt_to_srt() -> None:
    raw = "WEBVTT\n\n00:01.500 --> 00:04.250 align:center\nHello"
    srt = convert_vtt_to_srt(raw)
    assert "1\n00:00:01,500 --> 00:00:04,250\nHello" in srt


def test_normalize_subtitle_to_utf8_srt_from_cp1250_mpl2() -> None:
    raw = "[10][25]Cześć, żółw!".encode("cp1250")
    srt = normalize_subtitle_to_utf8_srt(raw, language="pl")
    assert "00:00:01,000 --> 00:00:02,500" in srt
    assert "Cześć, żółw!" in srt
    assert convert_to_srt("1\n00:00:01,000 --> 00:00:02,000\nOk\r\n").endswith("\n")


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_extract_srt_from_zip_season_pack_and_movie() -> None:
    ep_zip = _make_zip(
        {
            "__MACOSX/._Show.S01E01.srt": b"junk",
            "Show.S01E01.WEB-DL.srt": b"1\n00:00:01,000 --> 00:00:02,000\nEp1\n",
            "Show.S01E02.WEB-DL.srt": b"1\n00:00:01,000 --> 00:00:02,000\nEp2\n",
        }
    )
    ep2 = VideoMediaInfo(
        path="/media/Show.S01E02.mkv", title="Show", season=1, episode=2
    )
    ep5 = VideoMediaInfo(
        path="/media/Show.S01E05.mkv", title="Show", season=1, episode=5
    )
    assert b"Ep2" in (extract_srt_from_zip(ep_zip, ep2) or b"")
    assert extract_srt_from_zip(ep_zip, ep5) is None

    raw_srt = b"1\n00:00:01,000 --> 00:00:02,000\nDirect\n"
    assert extract_srt_from_zip(raw_srt, ep2) == raw_srt
    assert extract_srt_from_zip(b"not a subtitle", ep2) is None
