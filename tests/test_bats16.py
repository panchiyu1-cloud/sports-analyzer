"""Offline tests for the live MLB split and venue component."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from unittest.mock import patch

import pytest

from sports_analyzer.models import bats16 as b


def board(year):
    lines = []
    for pid in range(1, 19):
        for code, hits in (("vl", 5), ("vr", 2)):
            lines.append(
                dict(
                    season=str(year),
                    player={"id": pid},
                    split={"code": code},
                    stat=dict(
                        plateAppearances=12,
                        atBats=10,
                        hits=hits,
                        baseOnBalls=1,
                        hitByPitch=0,
                        sacFlies=1,
                        totalBases=hits + 1,
                    ),
                )
            )
    return dict(
        stats=[
            dict(
                group={"displayName": "hitting"},
                type={"displayName": "byDateRange"},
                totalSplits=len(lines),
                splits=lines,
            )
        ]
    )


HOME, AWAY = list(range(1, 10)), list(range(10, 19))
DAY = "2025-07-31"


def run(home=HOME, away=AWAY, venue=5325, day=DAY, pitcher=900):
    return b.bats(day, 140, 136, pitcher, 901, home, away, venue)


@pytest.fixture
def offline():
    def batch(pool, queries, deadline):
        if "hands" in queries:
            ids = queries["hands"][1]["personIds"].split(",")
            return {
                "hands": {
                    "people": [
                        {"id": int(i), "pitchHand": {"code": code}}
                        for i, code in zip(ids, ("R", "L"), strict=True)
                    ]
                }
            }
        return {y: board(y) for y in queries}

    b._HISTORY.clear()
    b._hands.cache_clear()
    with patch.object(b, "_batch", side_effect=batch) as mock:
        yield mock
    b._HISTORY.clear()
    b._hands.cache_clear()


def test_opposite_arm_shrinkage_and_dates(offline):
    out = run()
    assert not out["reasons"]
    assert out["home_split_n"] == 9 and out["home_split_pa"] == 9 * 3 * 12
    assert out["home_sp_hand"] == "R" and out["away_sp_hand"] == "L"
    ob = (3 * (6 + 3) + 32) / (3 * 24 + 100)
    slg = (3 * (6 + 3) + 36.9) / (3 * 20 + 90)
    assert out["home_long_ops"] == pytest.approx(ob + slg)
    assert out["home_split_ops"] == pytest.approx(
        (18 + 200 * ob) / (36 + 200) + (18 + 180 * slg) / (30 + 180)
    )
    assert out["home_split_ops"] > out["away_split_ops"]
    assert out["park_last_year"] == 2024 and out["park_site"] == "ARL03"
    history = next(c.args[1] for c in offline.call_args_list if len(c.args[1]) == 3)
    assert list(history) == ["2023", "2024", "2025"]
    for y, (_, params) in history.items():
        assert params["stats"] == "byDateRange" and params["sitCodes"] == "vl,vr"
        assert params["gameType"] == "R"
        assert params["startDate"] == f"{y}-03-01"
        assert params["endDate"] == ("2025-07-30" if y == "2025" else f"{y}-11-30")


def test_singleflight_and_next_day(offline):
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda pid: run(pitcher=pid), [900, 902, 903]))
    assert all(not x["reasons"] for x in results)
    assert offline.call_count == 4
    assert run() == results[0]
    assert offline.call_count == 4
    assert run(day="2025-08-01")["split_through"] == DAY
    assert offline.call_count == 6


def test_preserve_split_if_venue_missing_and_reverse(offline):
    out = run(venue=None)
    assert out["park_factor"] is None and out["home_split_ops"] and out["reasons"]
    out = run(venue=1)  # other team's park
    assert out["park_factor"] is None
    bad = run(home=HOME[:-1] + [HOME[0]])
    assert bad["park_factor"] and bad["home_split_ops"] is None and bad["reasons"]
    bad = run(away=AWAY[:-1] + [HOME[0]])
    assert bad["away_split_ops"] is None
    assert offline.call_count == 2
    assert run(day="2999-07-01")["home_split_ops"] is None
    assert offline.call_count == 2


def test_low_counts_no_filling_missing_hand(offline):
    run()
    stats = b._HISTORY[date.fromisoformat(DAY)]
    for i in (1, 2):
        stats[i, "L"] = (29, 6, 29, 9, 25)
    assert run()["home_split_n"] == 7 and run()["home_split_ops"]
    stats[3, "L"] = (29, 6, 29, 9, 25)
    out = run()
    assert out["home_split_n"] == 6 and out["home_split_ops"] is None
    assert out["away_split_ops"]
    del stats[10, "R"]
    out = run()
    assert out["away_split_ops"] is None and len(out["reasons"]) == 2


def test_invalid_board_and_timeout(offline):
    for name, val in (("totalSplits", 1234), ("type", {"displayName": "statSplits"})):
        data = board(2024)
        data["stats"][0][name] = val
        with pytest.raises(ValueError):
            b._board(data, 2024)
    data = board(2024)
    lines = data["stats"][0]["splits"]
    lines[1] = lines[0]
    with pytest.raises(ValueError):
        b._board(data, 2024)
    with pytest.raises(ValueError):
        b._board(board(2025), 2024)
    offline.side_effect = TimeoutError
    out = run()
    assert out["park_factor"] and out["home_split_ops"] is None and out["reasons"]
    assert not b._HISTORY


def test_park_annual_rollover_and_order_weights(offline):
    out = {"reasons": []}
    b._park(out, 2027, 140, 5325)
    assert out["park_last_year"] == 2026 and out["park_home_n"] >= 60
    # A new venue cannot borrow the old stadium's field history.
    out = {"reasons": []}
    b._park(out, 2025, 133, 2529)
    assert out["reasons"] and not out.get("park_factor")
    run()
    stats = b._HISTORY[date.fromisoformat(DAY)]
    stats[1, "L"] = (36, 25, 36, 50, 30)
    assert run()["home_split_ops"] > run(home=HOME[::-1])["home_split_ops"]
