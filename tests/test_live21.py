"""A missing raw quote must not change earlier locks, signals or forecasts."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

import pytest

from sports_analyzer.analysis import t10_v14, t10_v20, t10_v21
from sports_analyzer.analysis.football import market_view
from sports_analyzer.fetch.odds import BookOdds, OddsEvent, SpreadLine
from sports_analyzer.models import upset21
from tests import test_live20 as prior
from tests.test_t10_v14 import SCORE, game

KICK = prior.KICK
A, B = (KICK - timedelta(minutes=n) for n in (11, 8))
END = KICK + timedelta(hours=4)
MODEL = dict(version="2.1.0", year=2027, through=2026)
FORECAST = dict(win=0.53, one=0.33, loss1=0.15, cover=0.68, total=8.2)


def card(at, side="away"):
    c = game(at)
    c["tw"] = {}
    c["kickoff_utc"] = KICK.isoformat()
    other = "away" if side == "home" else "home"
    updates = dict(h2h=at.isoformat(), spreads=at.isoformat())

    def book(key, ml, rl):
        line = SpreadLine(1.5, rl, 2.55) if side == "home" else SpreadLine(-1.5, 2.55, rl)
        return BookOdds(key, {side: ml, other: 1.81}, (line,), updated=updates)

    event = OddsEvent(
        "abc",
        "baseball_mlb",
        KICK,
        c["home"],
        c["away"],
        (book("other", 2.22, 1.48), book("test", 2.13, 1.52)),
        fetched_at=at,
    )
    c["market"] = market_view(event, "power")
    return c


def sample(folder, side="away"):
    # Supply v1.8 raw offers. The existing fixture supplies all locked player data.
    with patch.object(prior, "game", side_effect=lambda at: card(at, side)):
        r, v = prior.snapshots(folder, side)
    [row] = t10_v20.dashboard([r], [v], prior.M)
    [lock] = t10_v14.dashboard(
        t10_v14.read(folder), [dict(SCORE, kickoff_utc=KICK.isoformat())], END
    )["rows"]
    return row, lock, v


@pytest.fixture(scope="module")
def records(tmp_path_factory):
    return sample(tmp_path_factory.mktemp("paired"))


@pytest.fixture
def predict():
    with patch.object(upset21, "predict", return_value=FORECAST) as stub:
        yield stub


@pytest.mark.parametrize("side,final", [("home", "win1"), ("away", "loss1")])
def test_replay_both_sides_and_real_decimal(tmp_path, predict, side, final):
    r, lock, v = sample(tmp_path, side)
    before = deepcopy((r, lock, v))
    [row] = t10_v21.dashboard([r], [lock], [v], MODEL)
    assert (r, lock, v) == before and r.items() <= row.items()
    assert row["ready21"] and row["forecast21"] == FORECAST
    assert row["ml_price"] == 2.13 and row["intl_price"] == 1.52
    assert row["intl_book"] == "test" and row["ml_event_id"] == "abc"
    assert row["ml_fresh"] and row["ml_updated"] == row["rl_updated"] == B.isoformat()
    assert row["actual20"] == final and row["signal20"]
    assert row["ml_why"] == row["why21"] == ""
    raw = t10_v20._inputs(r, v, KICK)
    predict.assert_called_once_with(raw, MODEL)
    assert raw["home_flag"] == int(side == "home")
    for score in ("0–3", None):
        changed = dict(r, score=score, hit=False, actual20=None, tw_price=4.3)
        [again] = t10_v21.dashboard([changed], [lock], [v], MODEL)
        predict.assert_called_with(raw, MODEL)
        assert again["forecast21"] == row["forecast21"] and again["ml_price"] == 2.13


def test_append_dedup_and_never_rescue_missing_price(tmp_path):
    folder = tmp_path / "2027-07-19"
    a, b = card(A), card(B)
    assert b["market"]["h2h"]["away"]["best"] == 2.22
    assert b["market"]["spread"]["away"]["best"] == 1.52
    b["market"]["v18"]["offers"].pop()
    t10_v14.append(folder, [a], A)
    t10_v14.append(folder, [b], B)
    # An identical v1.4 observation cannot replace the missing supplementary quote.
    t10_v14.append(folder, [card(B)], B + timedelta(seconds=5))
    t = B + timedelta(seconds=25)
    t10_v14.append(folder, [card(t)], t)
    events = t10_v14.read(tmp_path)
    assert len(events) == 3 and events[-1]["paired21"]["event_id"] == "abc"
    [base] = t10_v14.dashboard(events, [], END)["rows"]
    assert base["both"] and base["zone"] == "DOG" and base["intl_at"] == B.isoformat()
    assert base["intl_price"] == 1.52 and "paired21" not in base


@pytest.mark.parametrize("issue", ["duplicate", "nan", "unknown", "mistimed", "stale", "absent"])
def test_bad_raw_lock_leaves_original_append_intact(tmp_path, issue):
    c = card(B)
    raw = c["market"]["v18"]
    quote = raw["offers"][-1]
    if issue == "duplicate":
        raw["offers"].append(quote)
    elif issue == "nan":
        quote["h2h"]["away"] = float("nan")
    elif issue == "unknown":
        raw["id"] = ""
    elif issue == "mistimed":
        quote["ml_updated"] = A.isoformat()
    elif issue == "stale":
        raw["stale"] = True
    else:
        del c["market"]["v18"]
    t10_v14.append(tmp_path / "2027-07-19", [c], B)
    [r] = t10_v14.read(tmp_path)
    assert r["intl_price"] == 1.52 and r["intl"] and "paired21" not in r


def test_quote_failure_only_blocks_ml(records, predict):
    r, lock, v = records

    def check(*prices):
        [q] = t10_v21.dashboard([r], list(prices), [v], MODEL)
        assert q["ready21"] and q["forecast21"] == FORECAST
        assert q["ml_why"] and q["ml_price"] is None
        assert q["ml_updated"] is q["rl_updated"] is q["ml_fresh"] is None

    check()
    check(lock, lock)
    for key, value in [
        ("first_event21", "changed"),
        ("home", "other"),
        ("kickoff_utc", A.isoformat()),
        ("game_pk", 42),
        ("both", False),
        ("intl_at", A.isoformat()),
        ("team", r["home"]),
        ("zone", "FAV"),
        ("intl_book", "other"),
        ("intl_price", 1.59),
        ("paired21", None),
    ]:
        check(dict(lock, **{key: value}))
    quote = lock["paired21"]
    for change in (
        dict(seen=END.isoformat()),
        dict(intl_at=A.isoformat()),
        dict(away=r["home"]),
        dict(event_id="another"),
        dict(offer={}),
    ):
        check(dict(lock, paired21=dict(quote, **change)))
    for change in (
        dict(h2h=dict(home=1.81, away=1.81)),
        dict(h2h=dict(home=1.81, away=2.1, draw=3.1)),
        dict(h2h=dict(home=1.81, away=1)),
        dict(h2h=dict(home=1.81, away=float("inf"))),
        dict(h2h=dict(home=1.81, away=True)),
        dict(book="other"),
        dict(lines=[[-1.5, 2.55, 1.51]]),
        dict(lines=[[1.5, 2.55, 1.52]]),
        dict(lines=[[-1.5, 2.55, 1.52], [-1.5, 2.55, 1.52]]),
        dict(ml_updated=END.isoformat()),
        dict(ml_updated=A.isoformat()),
        dict(rl_updated=None),
    ):
        check(dict(lock, paired21=dict(quote, offer=dict(quote["offer"], **change))))


def test_model_failure_and_absent_previous_forecast(records, predict):
    r, lock, v = records
    invalid = dict(r, ready20=False, residual20=None, forecast20=None)
    [row] = t10_v21.dashboard([invalid], [lock], [v], MODEL)
    assert row["signal20"] is None and row["ready21"]
    [row] = t10_v21.dashboard([dict(r, residual20=0)], [lock], [v], MODEL)
    assert row["signal20"] is False
    predict.reset_mock()
    for players, model in (
        ([], MODEL),
        ([v, v], MODEL),
        ([dict(v, side="home")], MODEL),
        ([dict(v, locked=False)], MODEL),
        ([dict(v, observed_at=END.isoformat())], MODEL),
        ([v], dict(MODEL, year=2026)),
        ([v], dict(MODEL, through=2027)),
        ([v], dict(MODEL, version="2.0.0")),
    ):
        [row] = t10_v21.dashboard([r], [lock], players, model)
        assert not row["ready21"] and row["forecast21"] is None and row["why21"]
        assert row["ml_price"] == 2.13 and row["signal20"]
    assert not t10_v21.dashboard(
        [dict(r, A=False), dict(r, zone="FAV"), dict(r, kickoff_utc=prior.START.isoformat())],
        [lock],
        [v],
        MODEL,
    )
    predict.assert_not_called()


def test_standing_offer_is_observed_in_b_but_marked_older(predict):
    first = t10_v14.observe(card(A), A)
    c = card(B)
    stamp = (B - timedelta(seconds=65)).isoformat()
    selected = c["market"]["v18"]["offers"][1]
    for k in ("ml", "rl"):
        selected[k + "_updated"] = stamp
        c["market"]["v14"][k + "_updates"][1] = stamp
    second = t10_v14.observe(c, B)
    selected["h2h"]["away"] = 2.88
    [lock] = t10_v14.dashboard([first, second], [], END)["rows"]
    r = dict(lock, A=True, fair=1 - lock["c"], ready20=False)
    [row] = t10_v21.dashboard([r], [lock], [], MODEL)
    assert row["ml_fresh"] is False and row["ml_price"] == 2.13 and row["ml_updated"] == stamp
    assert row["signal20"] is None and not row["ready21"] and row["why21"]
    predict.assert_not_called()

    # A damaged supplement must not break the v1.4 signal or allow an unpaired ML.
    [bad] = t10_v14.dashboard([dict(first, paired21=None), second], [], END)["rows"]
    assert bad["target"] == lock["target"] and bad["intl_price"] == lock["intl_price"]
    [missing] = t10_v21.dashboard([r], [bad], [], MODEL)
    assert missing["ml_price"] is None and missing["ml_why"]
