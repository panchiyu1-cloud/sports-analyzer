"""Regression tests for the 2027 locked MLB shadow forecasts."""

from copy import deepcopy

import pytest

from sports_analyzer.analysis import t10_v21, t10_v22, t10_v23, t10_v24
from sports_analyzer.models import dynamic24
from tests.test_live21 import sample
from tests.test_study23 import read


@pytest.fixture(scope="module")
def snapshots(tmp_path_factory):
    bases, models = read("t23_models"), read("t24_models")
    rows = {}
    for side in ("home", "away"):
        raw, price, lock = sample(tmp_path_factory.mktemp(side), side)
        prior = t10_v21.dashboard([raw], [price], [lock], read("mlb21_model"))
        low = t10_v22.dashboard(prior, [lock], read("mlb22_model"))
        [row] = t10_v23.dashboard(low, [lock], bases["MLB"])
        assert row["forecast23"] and row["team"] == row[side]
        rows[side] = (row, lock, bases, models)
    return rows


@pytest.mark.parametrize("side", ["home", "away"])
def test_live_uses_side_specific_price_fit_and_opposing_pitcher(snapshots, side, monkeypatch):
    prev, lock, bases, models = snapshots[side]
    before = deepcopy((prev, lock, bases, models))
    forecast = dynamic24.forecast
    calls = []

    def capture(*args, **kwargs):
        estimate = forecast(*args, **kwargs)
        calls.append(estimate)
        return estimate

    monkeypatch.setattr(dynamic24, "forecast", capture)
    [row] = t10_v24.dashboard([prev], [lock], bases, models)
    assert not row["why24"]
    p = row["forecast24"]
    assert len(calls) == 1
    raw = calls[0]
    other = "home" if side == "away" else "away"
    assert p["early"] == raw[other + "_early"]
    assert p["third"] == raw[other + "_third"]
    assert p["base"] == dynamic24.vector(prev["forecast23"], side)
    assert p["dyn"] == dynamic24.vector(raw, side)
    params = models["MLB"]["price"][side]
    assert p["cal"] == dynamic24.calibrate(p["base"], params["base"])
    assert p["both"] == dynamic24.calibrate(p["dyn"], params["dyn"])
    for method in ("base", "dyn", "cal", "both"):
        v = p[method]
        assert v["draw"] == 0
        assert v["cover"] == pytest.approx(v["win"] + v["loss1"])
        assert v["one"] == pytest.approx(v["win1"] + v["loss1"])
        assert 0 <= v["win1"] <= v["win"] <= v["cover"] <= 1
    assert row["c24"] is (prev["C"] and p["both"]["loss1"] > prev["forecast20"]["market_loss1"])
    assert row["agree24"] is (prev["c20"] and row["c24"])
    assert (prev, lock, bases, models) == before


@pytest.mark.parametrize("side", ["home", "away"])
def test_results_and_return_prices_cannot_change_predictions(snapshots, side):
    prev, lock, bases, models = snapshots[side]
    pending = dict(prev, score=None, actual20=None, hit=None, intl_price=None, ml_price=None)
    mismatch = dict(prev, score="0–8", hit=False, intl_price=1.01, ml_price=4.99)
    settled, live, bad = t10_v24.dashboard([prev, pending, mismatch], [lock], bases, models)
    assert settled["actual20"] == prev["actual20"]
    assert live["actual20"] is None and bad["actual20"] is None
    assert settled["forecast24"]
    for field in ("forecast24", "c24", "agree24"):
        assert settled[field] == live[field] == bad[field]


def assert_blocked(row, locks, bases, models):
    [blocked] = t10_v24.dashboard([row], locks, bases, models)
    assert blocked["why24"]
    assert all(blocked[k] is None for k in ("forecast24", "c24", "agree24"))


def test_bad_locks_are_unknown_and_do_not_change_the_original_signal(snapshots):
    prev, lock, bases, models = snapshots["home"]
    before = deepcopy((prev, lock))
    for locks in (
        [],
        [lock, lock],
        [dict(lock, locked=False)],
        [dict(lock, phase="A")],
        [dict(lock, side="away")],
        [dict(lock, as_of="2027-06-01")],
        [dict(lock, seen=prev["kickoff_utc"])],
        [dict(lock, model=dict(lock["model"], trained_through=2027))],
    ):
        assert_blocked(prev, locks, bases, models)
    assert (prev, lock) == before


@pytest.mark.parametrize("field", ["c20", "c23", "signal20", "C"])
def test_contradictory_selections_are_unknown(snapshots, field):
    prev, lock, bases, models = snapshots["home"]
    assert_blocked(dict(prev, **{field: not prev[field]}), [lock], bases, models)


def test_wrong_model_metadata_is_rejected(snapshots):
    row, lock, bases, models = snapshots["away"]
    assert_blocked(row, [lock], {}, models)
    assert_blocked(row, [lock], bases, {})
    assert_blocked(row, [lock], dict(bases, MLB=bases["KBO"]), models)
    for field, bad in (
        ("version", "2.3.0"),
        ("league", "CPBL"),
        ("year", 2026),
        ("through", 2027),
        ("last", "2027-05-01"),
    ):
        bundle = deepcopy(models)
        bundle["MLB"]["sim"][field] = bad
        assert_blocked(row, [lock], bases, bundle)
    for field, bad in (
        ("league", "NPB"),
        ("side", "home"),
        ("source", "cross"),
        ("year", 2026),
        ("last", "2027-04-01"),
    ):
        bundle = deepcopy(models)
        bundle["MLB"]["price"]["away"][field] = bad
        assert_blocked(row, [lock], bases, bundle)


def test_eligible_2027_mlb_dog_records_only(snapshots):
    row, lock, bases, models = snapshots["home"]
    previous = [
        dict(row, A=False),
        dict(row, zone="FAV"),
        dict(row, kickoff_utc=None),
        dict(row, kickoff_utc=row["kickoff_utc"].replace("2027", "2026")),
    ]
    assert not t10_v24.dashboard(previous, [lock], bases, models)


def test_agreement_requires_original_c_group_even_with_a_large_predicted_edge(snapshots):
    # A synthetic calibration with near-certain one-run losses exercises the positive
    # signal branch without choosing thresholds from the backtest.
    for side in ("home", "away"):
        row, lock, bases, original = snapshots[side]
        models = deepcopy(original)
        estimates = models["MLB"]["price"][side]["dyn"]
        estimates.update(win=[-1.0, 0.0], loss=[5.0, 0.0])
        [live] = t10_v24.dashboard([row], [lock], bases, models)
        assert live["forecast24"]["both"]["loss1"] > row["forecast20"]["market_loss1"]
        assert live["c24"] is row["C"]
        assert live["agree24"] is (row["C"] and row["c20"])


def test_missing_or_contradictory_forecasts_never_count_as_losses(snapshots):
    row, lock, bases, models = snapshots["home"]
    for changes in (
        dict(forecast23=None),
        dict(forecast22=dict(row["forecast22"], total=9.99)),
        dict(forecast23=dict(row["forecast23"], cover=0.01)),
        dict(forecast20=dict(row["forecast20"], market_loss1=0.07)),
    ):
        assert_blocked(dict(row, **changes), [lock], bases, models)
