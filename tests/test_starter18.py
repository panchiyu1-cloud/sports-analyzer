"""Strict chronological starter windows, with no network or result dependencies."""

from datetime import date, timedelta
from unittest.mock import patch

import pytest

from sports_analyzer.models import starter18 as s

DAY = date(2025, 7, 10)


def logs(pid):
    lines = []
    for i, (age, gs, runs) in enumerate(
        (
            (365, 1, 7),
            (90, 1, 0),
            (45, 1, 4),
            (24, 1, 3),
            (10, 1, 5 if pid == 19 else 1),
            (4, 1, 0),
            (1, 0, 6),
        )
    ):
        day = DAY - timedelta(days=age)
        lines.append(
            dict(
                season=str(day.year),
                date=day.isoformat(),
                gameType="R",
                player=dict(id=pid),
                sport=dict(id=1),
                game=dict(gamePk=pid * 10 + i),
                stat=dict(gamesStarted=gs, gamesPitched=1, runs=runs, earnedRuns=max(0, runs - 1)),
            )
        )
    total = {k: sum(x["stat"][k] for x in lines) for k in s._COUNTS}
    group = dict(displayName="pitching")
    return dict(
        stats=[
            dict(type=dict(displayName="gameLog"), group=group, splits=lines[::-1]),
            dict(
                type=dict(displayName="byDateRange"),
                group=group,
                splits=[dict(sport=dict(id=1), stat=total), dict(sport=dict(id=0), stat=total)],
            ),
        ]
    )


@pytest.fixture
def sample():
    games = []
    data = {}
    for pid in [19, 20]:
        data[str(pid)] = logs(pid)
        for line in data[str(pid)]["stats"][0]["splits"]:
            game = dict(
                gamePk=line["game"]["gamePk"],
                gameType="R",
                officialDate=line["date"],
                status=dict(abstractGameState="Final", detailedState="Final"),
            )
            games.append(dict(date=line["date"], games=[game]))
    data["schedule"] = dict(totalGames=len(games), dates=games)

    def fetch(query, deadline):
        url, params = query
        result = data["schedule" if url.endswith("/schedule") else url.split("/")[-2]]
        if isinstance(result, Exception):
            raise result
        return result

    s._starts.cache_clear()
    s._calendar.cache_clear()
    with patch.object(s, "_get", side_effect=fetch) as spy:
        yield data, spy
    s._starts.cache_clear()
    s._calendar.cache_clear()


def examine():
    return s.starters(DAY.isoformat(), 19, 20)


def test_full_365_days_and_charged_not_earned(sample):
    data, spy = sample
    r = examine()
    assert r["reasons"] == []
    assert r["as_of"] == "2025-07-09"
    assert r["home"]["n"] == 5 and r["home"]["bad"] == 2 and r["home"]["risk"] is True
    assert r["away"]["n"] == 5 and r["away"]["bad"] == 1 and r["away"]["risk"] is False
    assert [x["runs"] for x in r["home"]["starts"]] == [0, 5, 3, 4, 0]
    for call in spy.call_args_list:
        _, params = call.args[0]
        assert params["startDate"] == "2024-07-10"
        assert params["endDate"] == "2025-07-09"
        assert params["sportId"] == 1 and params["gameType"] == "R"
        assert "season" not in params
    assert examine() == r and spy.call_count == 3
    assert s.starters("2025-07-11", 19, 20)["home"]["risk"] is None
    assert spy.call_count == 6


@pytest.mark.parametrize(
    "issue",
    [
        "wrong_player",
        "double_entry",
        "open",
        "resumed",
        "today",
        "total",
        "role",
        "year",
        "minor",
        "postseason",
        "empty",
        "bad_runs",
        "missing_venue_day",
        "delay",
        "twice_same_day",
        "future",
    ],
)
def test_bad_log_does_not_invalidate_opposing_pitcher(sample, issue):
    data, _ = sample
    block, summary = data["19"]["stats"]
    prior = block["splits"][1]
    status = data["schedule"]["dates"][1]["games"][0]
    if issue == "wrong_player":
        prior["player"]["id"] = 20
    elif issue == "double_entry":
        prior["game"]["gamePk"] = 191
    elif issue == "open":
        status["status"]["abstractGameState"] = "Live"
    elif issue == "resumed":
        status["resumedFrom"] = "2025-07-05"
    elif issue == "today":
        prior["date"] = DAY.isoformat()
    elif issue == "future":
        prior["date"] = "2025-07-14"
    elif issue == "total":
        summary["splits"][0]["stat"]["runs"] += 1
    elif issue == "role":
        prior["stat"]["gamesStarted"] = 2
    elif issue == "year":
        prior["season"] = "2024"
    elif issue == "minor":
        prior["sport"]["id"] = 11
    elif issue == "postseason":
        prior["gameType"] = "D"
    elif issue == "empty":
        block["splits"] = []
    elif issue == "bad_runs":
        prior["stat"]["runs"] = True
    elif issue == "missing_venue_day":
        status["officialDate"] = "2025-07-03"
    elif issue == "delay":
        data["19"] = TimeoutError()
    elif issue == "twice_same_day":
        prior["date"] = block["splits"][2]["date"]
        status["officialDate"] = data["schedule"]["dates"][1]["date"] = prior["date"]
    out = examine()
    assert out["home"]["risk"] is None and out["home"]["bad"] is None
    assert "starts" not in out["home"]
    assert out["reasons"] and out["away"]["risk"] is False


def test_short_window_and_365th_day_included(sample):
    data, _ = sample
    games, total = data["19"]["stats"]
    games["splits"][1]["stat"]["gamesStarted"] = 0
    total["splits"][0]["stat"]["gamesStarted"] -= 1
    assert examine()["home"]["starts"][-1]["date"] == "2024-07-10"
    s._starts.cache_clear()
    games["splits"][2]["stat"]["gamesStarted"] = 0
    total["splits"][0]["stat"]["gamesStarted"] -= 1
    out = examine()["home"]
    assert out["n"] == 4 and out["risk"] is None and out["bad"] is None


def test_mismatched_calendar_is_unavailable(sample):
    data, _ = sample
    data["schedule"]["totalGames"] += 1
    r = examine()
    assert all(r[s]["risk"] is None for s in ("home", "away"))


def test_invalid_dates_or_duplicate_pitcher_do_not_query(sample):
    _, spy = sample
    for args in [
        ("2025-02-29", 1, 2),
        ("2999-07-01", 1, 2),
        ("2025-07-01", 3, 3),
        ("2025-07-01", True, 1),
    ]:
        assert s.starters(*args)["reasons"]
    spy.assert_not_called()
