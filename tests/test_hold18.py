"""No-network tests of the close-game retention input."""

from datetime import date, timedelta

import pytest
from requests import Timeout

from sports_analyzer.models import hold18 as h

DAY = date(2025, 7, 25)


def game(age, six=(1, 1), final=(1, 3), top=False, clubs=(10, 20)):
    g = {
        "gamePk": age + 100,
        "gameType": "R",
        "officialDate": (DAY - timedelta(days=age)).isoformat(),
        "status": {"detailedState": "Final", "abstractGameState": "Final"},
        "scheduledInnings": 9,
        "doubleHeader": "N",
        "teams": {},
    }
    innings = [{"num": i} for i in range(1, 10)]
    score = {
        "scheduledInnings": 9,
        "currentInning": 9,
        "innings": innings,
        "teams": {},
        "outs": 3,
        "isTopInning": top,
    }
    for i, side in enumerate(("home", "away")):
        g["teams"][side] = {"team": {"id": clubs[i]}, "score": final[i]}
        score["teams"][side] = {"runs": final[i]}
        for line in innings:
            line[side] = {"runs": 0}
        innings[5][side]["runs"] = six[i]
        innings[8][side]["runs"] = final[i] - six[i]
    if top:
        innings[8]["home"] = {}
    return dict(g, linescore=score)


@pytest.fixture
def mock_api(monkeypatch):
    monkeypatch.setattr(h, "_CACHE", {})
    requests = []
    payload = {"totalGames": 0, "dates": []}

    def get(query, deadline):
        requests.append(query)
        return payload

    monkeypatch.setattr(h.mlb, "_get", get)

    def install(*games):
        by_date = {}
        for g in games:
            by_date.setdefault(g["officialDate"], []).append(g)
        payload.update(
            totalGames=len(games),
            dates=[dict(date=d, games=gs, totalGames=len(gs)) for d, gs in by_date.items()],
        )
        return payload, requests

    return install


def test_prior_window_cutoff_and_shared_cache(mock_api):
    _, calls = mock_api(
        game(60),
        game(4, final=(1, 2)),  # +1.5 holds on either side
        game(3, six=(2, 1), final=(2, 1), top=True),  # no bottom 9
        game(2, six=(0, 1), final=(4, 1)),
        game(1),
        game(7, six=(0, 2)),  # outside the sixth-inning filter
    )
    r = h.hold(DAY.isoformat(), 10, 20)
    assert r["as_of"] == "2025-07-24" and not r["reasons"]
    assert r["home"] == dict(n=5, kept=3, rate=3 / 5, game_ids=[160, 104, 103, 102, 101])
    assert r["away"]["n"] == 5 and r["away"]["rate"] == 4 / 5
    assert h.hold(DAY.isoformat(), 20, 10)["away"] == r["home"]
    assert len(calls) == 1
    _, query = calls[0]
    assert query["startDate"] == "2025-05-26" and query["endDate"] == "2025-07-24"
    assert query["gameType"] == "R"


def test_exclusions_and_sparse_history(mock_api):
    suspended = game(5)
    suspended["status"]["detailedState"] = "Suspended"
    suspended["resumeGameDate"] = game(6)["officialDate"]
    short = game(9)
    short["linescore"]["currentInning"] = 8
    short["linescore"]["innings"].pop()
    mock_api(
        *(game(d) for d in range(1, 5)),
        suspended,
        game(6),
        dict(game(7), resumedFrom="2025-06-01T19:00:00Z"),
        dict(game(8), doubleHeader="S"),
        short,
        game(10, final=(1, 1)),
        game(11),
        dict(game(11), gamePk=1111),
        dict(game(12), scheduledInnings=7),
    )
    r = h.hold(DAY.isoformat(), 10, 20)
    assert r["home"]["n"] == 4 and r["home"]["kept"] == 0
    assert r["away"]["n"] == 4 and r["away"]["kept"] == 4
    assert r["home"]["rate"] is r["away"]["rate"] is None
    assert len(r["reasons"]) == 2


@pytest.mark.parametrize(
    "error", ["missing", "bad_sum", "live", "bad_inning", "rescheduled", "flag"]
)
def test_partial_club_ledger_is_unknown_even_with_five_valid_games(mock_api, error):
    g = game(6, clubs=(10, 30))
    mock_api(*(game(d) for d in range(1, 6)), g)
    if error == "missing":
        del g["linescore"]["innings"][1]["away"]["runs"]
    elif error == "bad_sum":
        g["teams"]["away"]["score"] = 5
    elif error == "live":
        g["status"]["abstractGameState"] = "Live"
    elif error == "bad_inning":
        g["linescore"]["innings"][3]["num"] = 5
    elif error == "rescheduled":
        g["officialDate"] = "2025-07-01"
    elif error == "flag":
        g["doubleHeader"] = None
    r = h.hold(DAY.isoformat(), 10, 20)
    assert r["home"]["n"] is r["home"]["rate"] is None
    assert len(r["reasons"]) == 1 and r["away"]["rate"] == 1.0


@pytest.mark.parametrize(
    "error", ["today", "too_old", "duplicate", "truncated", "bad_slate", "postseason"]
)
def test_invalid_window_or_ledger_is_unknown(mock_api, error):
    g = game({"today": 0, "too_old": 61}.get(error, 6))
    payload, _ = mock_api(*(game(d) for d in range(1, 6)), g)
    if error == "duplicate":
        g["gamePk"] = 101
    elif error == "truncated":
        payload["totalGames"] += 1
    elif error == "bad_slate":
        payload["dates"][0]["totalGames"] += 1
    elif error == "postseason":
        g["gameType"] = "D"
    r = h.hold(DAY.isoformat(), 10, 20)
    assert r["reasons"] and r["home"]["n"] is r["away"]["n"] is None


def test_bad_identity_and_outage_do_not_trigger_request_per_game(monkeypatch, mock_api):
    calls = []

    def fail(*args):
        calls.append(args)
        raise Timeout()

    monkeypatch.setattr(h.mlb, "_get", fail)
    assert h.hold(DAY.isoformat(), 20, 20)["reasons"]
    assert h.hold("2099-07-10", 10, 20)["reasons"]
    assert not calls
    for i in (10, 30):
        r = h.hold(DAY.isoformat(), i, 20)
        assert r["reasons"] and r["home"]["rate"] is r["away"]["rate"] is None
    assert len(calls) == 1
