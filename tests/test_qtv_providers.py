"""Parameterized tests for qtv schedule providers (TVmaze, AniList, unscheduled)."""

from __future__ import annotations

import pytest

from qbit_cli import qtv_providers
from qbit_cli.models import EpisodeSchedule, ShowCandidate


@pytest.mark.parametrize(
    ("airstamp", "airdate", "expected_not_none"),
    [
        ("2025-01-17T02:00:00+00:00", "2025-01-17", True),
        ("2025-01-17T02:00:00Z", None, True),
        (None, "2025-01-17", True),
        ("", "TBA", False),
        (None, "", False),
    ],
)
def test_parse_iso_airstamp(
    airstamp: str | None, airdate: str | None, expected_not_none: bool
) -> None:
    ts = qtv_providers.parse_iso_airstamp(airstamp, airdate)
    assert (ts is not None) is expected_not_none


@pytest.mark.parametrize(
    ("query", "titles", "min_expected"),
    [
        ("Severance", ["Severance"], 1.0),
        ("frieren", ["Frieren: Beyond Journey's End", "Sousou no Frieren"], 0.8),
        ("wśród nocnej ciszy", ["Wsrod Nocnej Ciszy"], 1.0),
        ("completely unrelated", ["Severance"], 0.0),
    ],
)
def test_score_title_similarity(
    query: str, titles: list[str], min_expected: float
) -> None:
    score = qtv_providers.score_title_similarity(query, titles)
    if min_expected == 0.0:
        assert score == 0.0
    else:
        assert score >= min_expected


def test_pick_default_season_prefers_airing_then_upcoming_then_latest() -> None:
    now = 10_000_000.0
    eps_airing = [
        EpisodeSchedule(1, 1, airstamp=now - 5_000_000),
        EpisodeSchedule(2, 1, airstamp=now - 86_400),
        EpisodeSchedule(2, 2, airstamp=now + 86_400),
    ]
    assert qtv_providers.pick_default_season(eps_airing, now) == 2

    eps_upcoming = [
        EpisodeSchedule(1, 1, airstamp=now - 9_000_000),
        EpisodeSchedule(2, 1, airstamp=now + 500_000),
    ]
    assert qtv_providers.pick_default_season(eps_upcoming, now) == 2

    eps_old = [
        EpisodeSchedule(1, 1, airstamp=now - 9_000_000),
        EpisodeSchedule(3, 1, airstamp=now - 5_000_000),
    ]
    assert qtv_providers.pick_default_season(eps_old, now) == 3


@pytest.mark.parametrize(
    ("scores", "expected"),
    [
        ([0.9], True),
        ([1.0, 0.7], True),
        ([1.0, 0.9], False),
        ([0.6, 0.2], False),
        ([], False),
    ],
)
def test_is_confident_top_match(scores: list[float], expected: bool) -> None:
    candidates = [
        ShowCandidate(
            provider="tvmaze",
            provider_id=str(i),
            title=f"Show {i}",
            match_score=sc,
        )
        for i, sc in enumerate(scores)
    ]
    assert qtv_providers.is_confident_top_match(candidates) is expected


def test_tvmaze_provider_search_and_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_get(url: str, timeout: float = 10.0):
        _ = timeout
        if "search/shows" in url:
            return [
                {
                    "show": {
                        "id": 123,
                        "name": "Frieren",
                        "type": "Animation",
                        "genres": ["Anime", "Fantasy"],
                        "status": "Running",
                        "premiered": "2023-09-29",
                        "network": {"name": "NTV", "country": {"code": "JP"}},
                    }
                }
            ]
        return {
            "id": 123,
            "status": "Running",
            "_embedded": {
                "episodes": [
                    {
                        "season": 1,
                        "number": 1,
                        "name": "Ep 1",
                        "airdate": "2023-09-29",
                        "airstamp": "2023-09-29T14:00:00+00:00",
                    },
                    {
                        "season": 2,
                        "number": 1,
                        "name": "S2 Ep 1",
                        "airdate": "2026-01-10",
                        "airstamp": "2026-01-10T14:00:00+00:00",
                    },
                ]
            },
        }

    monkeypatch.setattr(qtv_providers, "_http_get_json", _fake_get)
    provider = qtv_providers.TvMazeProvider()
    hits = provider.search_shows("Frieren")
    assert len(hits) == 1
    assert hits[0].is_anime is True
    assert hits[0].year == 2023

    eps, ended, seasons = provider.fetch_season_schedule("123", 1, now=2_000_000_000.0)
    assert len(eps) == 1
    assert ended is True
    assert seasons == (1, 2)


def test_anilist_provider_search_and_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_post(url: str, payload: dict[str, object], timeout: float = 10.0):
        _ = url, timeout
        if "Page(" in str(payload["query"]):
            return {
                "data": {
                    "Page": {
                        "media": [
                            {
                                "id": 154587,
                                "title": {
                                    "english": "Frieren: Beyond Journey's End Season 2",
                                    "romaji": "Sousou no Frieren 2nd Season",
                                    "native": "葬送のフリーレン",
                                },
                                "synonyms": [],
                                "status": "RELEASING",
                                "seasonYear": 2026,
                                "episodes": 12,
                            }
                        ]
                    }
                }
            }
        return {
            "data": {
                "Media": {
                    "id": 154587,
                    "status": "RELEASING",
                    "episodes": 3,
                    "airingSchedule": {
                        "nodes": [
                            {"episode": 1, "airingAt": 1_700_000_000},
                            {"episode": 2, "airingAt": 1_700_604_800},
                        ]
                    },
                }
            }
        }

    monkeypatch.setattr(qtv_providers, "_http_post_json", _fake_post)
    provider = qtv_providers.AniListProvider()
    hits = provider.search_shows("Frieren")
    assert len(hits) == 1
    assert hits[0].default_season == 2
    assert "Sousou no Frieren 2nd Season" in hits[0].aliases

    eps, ended, _ = provider.fetch_season_schedule("154587", 2)
    assert len(eps) == 3
    assert eps[0].airstamp == 1_700_000_000.0
    assert eps[2].airstamp is None
    assert ended is False


def test_unscheduled_provider_fallback() -> None:
    prov = qtv_providers.UnscheduledProvider()
    cand = prov.create_candidate("My Obscure Show", season=2)
    assert cand.provider == "unscheduled"
    assert cand.default_season == 2
    eps, ended, seasons = prov.fetch_season_schedule(cand.provider_id, 2)
    assert len(eps) == 1
    assert ended is False
    assert seasons == (2,)
