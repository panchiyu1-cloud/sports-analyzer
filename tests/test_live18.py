"""Replay v1.4 prices and v1.5 lineups through the observational v1.8 journal."""

from datetime import timedelta
from unittest.mock import patch

import pytest

from sports_analyzer.analysis import t10_v14 as market
from sports_analyzer.analysis import t10_v15 as players
from sports_analyzer.analysis import t10_v16 as control
from sports_analyzer.analysis import t10_v18 as live
from tests.test_t10_v14 import END, SCORE, START, A, B, game
from tests.test_t10_v15 import raw

DATE = "2026-07-17"
SP = dict(
    as_of=DATE, home=dict(id=101, n=5, bad=2, risk=True), away=dict(id=102, n=5, bad=1, risk=False)
)
HOLD = dict(as_of=DATE, home=dict(n=5, kept=3, rate=0.6), away=dict(n=10, kept=7, rate=0.7))


def observe(root, t, *, sp=SP, hold=HOLD, delay=0, home=False, team_id=2, wrong_time=False):
    folder = root / "2026-07-19"
    card = game(t)
    card.pop("tw")
    dog, fav = ("home", "away") if home else ("away", "home")
    card["market"].update(
        h2h={dog: {"fair": 0.48}, fav: {"fair": 0.52}},
        spread={
            dog: {"fair": 0.64, "best": 1.52, "book": "test"},
            fav: {"fair": 0.36},
            "line": 1.5 if home else -1.5,
        },
    )
    data = raw(t)
    data["home"]["team_id"], data["away"]["team_id"] = 1, team_id
    market.append(folder, [card], t)
    with (
        patch.object(players, "_now", return_value=t),
        patch.object(players.players15, "fetch_players", return_value={"800": data}),
        patch.object(
            live, "_now", side_effect=[START if wrong_time else t, t + timedelta(seconds=delay)]
        ),
        patch.object(live.starter18, "starters", return_value=sp) as arms,
        patch.object(live.hold18, "hold", return_value=hold) as late,
    ):
        batch = players.capture(folder, [card], t)
        if isinstance(sp, Exception):
            arms.side_effect = sp
        live.capture(folder, batch + batch)
        if wrong_time:
            arms.assert_not_called()
            late.assert_not_called()
        else:
            arms.assert_called_once_with("2026-07-18", 101, 102)
            late.assert_called_once_with("2026-07-18", 1, team_id)


def result(root, now=END):
    prices = market.dashboard(market.read(root), [SCORE], now)
    tracked = control.dashboard(root, prices, players.dashboard(root, prices, now), now)
    assert "P" not in tracked[0]
    (row,) = live.dashboard(root, tracked + [dict(tracked[0], zone="FAV")], now)
    assert "P" not in tracked[0]
    return row


@pytest.mark.parametrize("home", [False, True])
def test_independent_of_other_model_and_no_backfill(tmp_path, home):
    observe(tmp_path, A, home=home)
    observe(tmp_path, B, home=home)
    r = result(tmp_path, B)
    assert "hit" not in r and r["C"] is None
    assert r["P"] is r["H"] is r["PH"] is (not home)
    assert r["sp_n"] == 5 and r["sp_bad"] == (2 if home else 1)
    assert (r["n"], r["opp_n"]) == ((5, 10) if home else (10, 5))
    observe(tmp_path, B + timedelta(seconds=5), home=home, sp={})
    r = result(tmp_path)
    assert r["hit"] and r["intl_price"] == 1.52 and r["as_of18"] == DATE
    assert not r["reasons18"]
    assert len(list(live._load(tmp_path / "2026-07-19" / live.JOURNAL, END))) == 3


@pytest.mark.parametrize(
    "sp",
    [
        {},
        dict(SP, as_of="2026-07-18"),
        TimeoutError(),
        dict(SP, away=dict(id=102, n=4, bad=None, risk=None)),
    ],
)
def test_no_sp_keeps_hold(tmp_path, sp):
    observe(tmp_path, A, sp=sp)
    observe(tmp_path, B)
    x = result(tmp_path)
    assert x["P"] is x["PH"] is None and x["H"] and x["reasons18"]


@pytest.mark.parametrize("n,kept,flag", [(4, 4, None), (5, 3, False), (5, 4, True)])
def test_tie_and_sample_floor(tmp_path, n, kept, flag):
    for t in A, B:
        observe(
            tmp_path,
            t,
            hold=dict(HOLD, away=dict(n=n, kept=kept, rate=kept / n if n >= 5 else None)),
        )
    x = result(tmp_path)
    assert x["P"] and x["H"] is x["PH"] is flag
    assert x["kept"] == kept and x["n"] == n


@pytest.mark.parametrize("opts", [dict(delay=61), dict(wrong_time=True), dict(team_id=11)])
def test_invalid_pair_keeps_original_score(tmp_path, opts):
    observe(tmp_path, A, **opts)
    observe(tmp_path, B)
    x = result(tmp_path)
    assert x["P"] is x["H"] is x["PH"] is None and x["reasons18"]
    assert x["hit"] and x["A"]


@pytest.mark.parametrize("delay", [30, 30.187])
def test_completion_interval_unrounded(tmp_path, delay):
    observe(tmp_path, A, delay=delay)
    observe(tmp_path, B - timedelta(seconds=30))
    x = result(tmp_path)
    assert x["PH"] is (True if delay == 30 else None)


def path_data(root, home=False):
    from sports_analyzer.analysis import flow18
    from tests.test_flow18 import AWAY, EARLY, HALF, HOME
    from tests.test_flow18 import game as source
    from tests.test_flow18 import raw as offer

    for t in EARLY, HALF, A, B:
        card = source(t, tw=True, flip=home)
        if t == B:
            offer(card)["lines"][0][1 + int(home)] = 2.6
        flow18.capture(root, [card], t)
    base = dict(
        game_pk="901",
        home=HOME,
        away=AWAY,
        team=HOME if home else AWAY,
        kickoff_utc=START.isoformat(),
        first_at=A.isoformat(),
        intl_at=B.isoformat(),
        zone="DOG",
        intl_price=1.99,
        tw_price=1.4,
        P=None,
    )
    return base, flow18.dashboard(root, {}, START)


@pytest.mark.parametrize("home", [False, True])
def test_prospective_four_window_book(tmp_path, home):
    base, paths = path_data(tmp_path, home)
    (r,) = live.attach_paths([base, dict(base, zone="FAV")], paths)
    assert "M18" not in base and r["P"] is None and r["M18"] and not r["why18"]
    assert r["book18"] == "draftkings" and r["price18"] == 1.7
    assert (r["intl_price"], r["tw_price"]) == (1.99, 1.4)
    t = paths[0]["ticks"]
    assert r["move18"] == round(t["B"]["power"]["g"] - t["60"]["power"]["g"], 12)
    for delta, expected in ((-0.02, True), (-0.019999999999, False)):
        t["B"]["power"]["g"] = t["60"]["power"]["g"] + delta
        assert live.attach_paths([base], paths)[0]["M18"] is expected


@pytest.mark.parametrize(
    "slot,change",
    [
        ("30", {"fresh": False}),
        ("A", {"at": (A + timedelta(seconds=1)).isoformat()}),
        ("B", {"rl": [1.1, float("nan")]}),
        ("60", {"book": "elsewhere"}),
        ("A", {"event_id": "new"}),
        ("B", {"fav": "away"}),
        ("30", {"power": {}}),
        ("B", {"ml_updated": None}),
    ],
)
def test_bad_paths_are_unknown(tmp_path, slot, change):
    base, paths = path_data(tmp_path)
    for invalid in (paths[1:], paths + paths, [{}], [dict(paths[0], home="other")]):
        assert live.attach_paths([base], invalid)[0]["M18"] is None
    paths[0]["ticks"][slot].update(change)
    (r,) = live.attach_paths([base], paths)
    assert r["M18"] is r["move18"] is r["price18"] is r["book18"] is None
    assert r["why18"] and r["intl_price"] == 1.99
