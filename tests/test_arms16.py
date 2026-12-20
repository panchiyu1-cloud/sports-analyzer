"""League-table and schedule fixtures stay offline. No player data from the target day."""

from datetime import date
from unittest.mock import patch

import pytest

from sports_analyzer.models import arms16 as a

DAY = date(2025, 6, 2)
D1, D2, D3 = a.mlb._days(DAY)


def table(rows):
    return dict(
        stats=[
            dict(
                type={"displayName": "byDateRange"},
                group={"displayName": "pitching"},
                totalSplits=len(rows),
                splits=rows,
            )
        ]
    )


def player(team, pid, stat, year=2025, **fields):
    return dict(
        team={"id": team}, player={"id": pid}, numTeams=1, season=str(year), stat=stat, **fields
    )


def stat(outs, er, bf, hr, walks, hit, k, air):
    return dict(zip(a._COUNTS, (outs, er, bf, hr, walks, hit, k, air), strict=True))


def pitches(starts, outs, quantity):
    return dict(gamesStarted=starts, outs=outs, numberOfPitches=quantity)


def game(prior, pk):
    return dict(
        gamePk=pk,
        gameType="R",
        officialDate=prior,
        status={"abstractGameState": "Final", "detailedState": "Final"},
        teams={"home": {"team": {"id": 12}}, "away": {"team": {"id": 14}}},
    )


def slate():
    clubs = [
        dict(team={"id": 12}, stat=pitches(2, 54, 280)),
        dict(team={"id": 14}, stat=pitches(2, 54, 290)),
    ]
    relief = [
        player(
            t,
            t * 100 + i,
            dict(
                gamesStarted=0,
                gamesPitched=10 + i,
                holds=5 - i,
                saveOpportunities=i == 0 and 2 or 0,
            ),
            split={"code": "rp"},
        )
        for t in (12, 14)
        for i in range(5)
    ]
    return {
        "2024": table([player(12, 801, stat(15, 6, 24, 1, 3, 0, 8, 6), 2024)]),
        "2025": table(
            [
                player(12, 801, stat(12, 3, 24, 2, 2, 1, 6, 5)),
                player(14, 802, stat(36, 2, 58, 0, 5, 1, 12, 11)),
            ]
        ),
        "rp": table(relief),
        "clubs": table(clubs),
        "schedule": dict(
            totalGames=2, dates=[dict(date=d, games=[game(d, i)]) for i, d in enumerate((D1, D2))]
        ),
        D1: table(
            [
                player(12, 810, pitches(1, 24, 115)),
                player(12, 1200, pitches(0, 3, 20)),
                player(14, 899, pitches(1, 27, 155)),
            ]
        ),
        D2: table(
            [
                player(12, 811, pitches(1, 21, 100)),
                player(12, 1200, pitches(0, 3, 30)),
                player(12, 1204, pitches(0, 3, 15)),
                player(14, 801, pitches(1, 27, 135)),
            ]
        ),
        D3: table([]),
    }


def run(raw):
    with patch.object(a, "_snapshot", return_value=raw):
        return a.arms(DAY.isoformat(), 12, 14, 801, 802)


def test_fip_and_kbb_cross_calendar_year_and_rank_core():
    r = run(slate())
    assert r["as_of"] == D1 and r["gaps"] == []
    # Home pitcher's 27 outs and 48 batters faced combine two calendar years.
    era = 27 * 11 / 63
    constant = era - 3 * (13 * 3 + 3 * 12 - 2 * 26) / 63

    def fip(hr):
        return constant + (3 * (13 * hr + 3 * 6 - 2 * 14) + 120 * (era - constant)) / (27 + 120)

    assert r["home_fip"] == pytest.approx(fip(3))
    assert r["home_xfip"] == pytest.approx(fip(14 * 3 / 25))
    assert r["home_kbb"] == pytest.approx((14 - 5 + 170 * (26 - 10) / 106) / (48 + 170))
    assert r["home_pen_load"] == (20 + 0.65 * 30 + 15) / 4
    assert r["away_pen_load"] == 0
    evidence = r["evidence"]["home_pen"]
    assert [p["id"] for p in evidence["core"]] == [1200, 1201, 1202, 1203]
    assert evidence["core"][0]["pitches"] == [20, 30, 0]


def test_windows_and_round_cache():
    queries = a._queries(DAY)
    assert len(queries) == 8
    assert queries["2024"][1]["startDate"] == "2024-06-02"
    assert queries["2024"][1]["endDate"] == "2024-12-31"
    assert queries["2025"][1]["startDate"] == "2025-01-01"
    assert queries["rp"][1]["startDate"] == "2025-05-05"
    assert queries["rp"][1]["sitCodes"] == "rp"
    assert all(q[1]["endDate"] <= D1 for q in queries.values())
    with (
        patch.object(a, "_CACHE", {}),
        patch.object(a.mlb, "_batch", return_value=slate()) as fetch,
    ):
        assert a._snapshot(DAY) is a._snapshot(DAY)
        assert fetch.call_count == 1
        a._CACHE[DAY] = (-60, {})
        assert a._snapshot(DAY)
        assert fetch.call_count == 2


@pytest.mark.parametrize(
    "breakage", ["truncated", "wrong_year", "negative", "zero_outs", "missing", "bad_k"]
)
def test_bad_starter_data_preserves_relief_workload(breakage):
    raw = slate()
    first = raw["2024"]["stats"][0]
    s = first["splits"][0]
    if breakage == "truncated":
        first["totalSplits"] += 1
    elif breakage == "wrong_year":
        s["season"] = "2025"
    elif breakage == "negative":
        s["stat"]["homeRuns"] = -1
    elif breakage == "zero_outs":
        s["stat"]["outs"] = 0
        raw["2025"]["stats"][0]["splits"][0]["stat"]["outs"] = 8
    elif breakage == "missing":
        del raw["2024"]
    else:
        s["stat"]["strikeOuts"] = 45
    r = run(raw)
    assert r["gaps"] and r["home_fip"] is None
    assert r["home_xfip"] is None and r["home_kbb"] is None
    assert r["home_pen_load"] is not None


@pytest.mark.parametrize(
    "breakage",
    [
        "missing_pitcher",
        "unknown_pitch",
        "wrong_total",
        "suspended",
        "missing_date",
        "wrong_split",
        "unsplit",
        "wrong_day",
        "in_progress",
        "duplicate",
    ],
)
def test_missing_is_never_rest(breakage):
    raw = slate()
    first = raw["schedule"]["dates"][0]["games"][0]
    if breakage == "missing_pitcher":
        raw[D1]["stats"][0]["splits"].pop(1)
        raw[D1]["stats"][0]["totalSplits"] -= 1
    elif breakage == "unknown_pitch":
        raw[D1]["stats"][0]["splits"][1]["stat"]["numberOfPitches"] = None
    elif breakage == "wrong_total":
        raw["clubs"]["stats"][0]["splits"][0]["stat"]["outs"] += 1
    elif breakage == "suspended":
        first["resumeDate"] = D1
    elif breakage == "missing_date":
        del raw[D3]
    elif breakage == "wrong_split":
        raw["rp"]["stats"][0]["splits"][0]["split"] = {"code": "lc"}
    elif breakage == "unsplit":
        for r in raw["rp"]["stats"][0]["splits"][:2]:
            r["numTeams"] = 2
    elif breakage == "wrong_day":
        first["officialDate"] = D3
    elif breakage == "in_progress":
        first["status"]["abstractGameState"] = "Live"
    else:
        first["gamePk"] = 1
    r = run(raw)
    assert r["gaps"] and r["home_pen_load"] is None
    assert r["home_fip"] is not None


def test_invalid_day_or_ids_no_fetch():
    with patch.object(a, "_snapshot") as get:
        for day, home in (
            ("bogus", 12),
            ("2099-07-01", 12),
            ("2025-06-02", 14),
            ("2025-06-02", None),
        ):
            r = a.arms(day, home, 14, 801, 802)
            assert r["home_fip"] is None and r["gaps"]
        get.assert_not_called()
