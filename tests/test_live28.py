"""Rebuild the two matching market and player locks without fetching data."""

import json
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

import pytest

from sports_analyzer.analysis import t10_v15, t10_v16, t10_v20, t10_v21
from sports_analyzer.analysis import t10_v28 as live
from sports_analyzer.config import DATA_DIR
from sports_analyzer.models import attack28, baseball15
from tests import test_live20 as snapshots
from tests import test_live21 as prices

BATS = dict(
    snapshots.BATS,
    home_sp_hand="L",
    away_sp_hand="R",
    split_first_year=2025,
    home_pa_by_slot=[30] * 9,
    away_pa_by_slot=[30] * 8 + [5],
    home_split_pa=270,
    away_split_pa=245,
)
FORECAST = dict(win=0.53, loss1=0.15, cover=0.68, loss2=0.32)
DECISION = dict(choice="ml", evML=0.1289, evRL=0.0336)
KICK, END = prices.KICK, prices.END


def sample(folder, side="away"):
    with patch.object(snapshots, "BATS", BATS):
        r, base, v = prices.sample(folder, side)
    [signal] = t10_v21.dashboard([r], [base], [v], {})
    return signal, base, v


@pytest.fixture(scope="module")
def records(tmp_path_factory):
    return sample(tmp_path_factory.mktemp("journals28"))


@pytest.fixture
def stub():
    with (
        patch.object(attack28, "predict", return_value=FORECAST) as predict,
        patch.object(attack28, "choose", return_value=DECISION) as choose,
    ):
        yield predict, choose


def replay(r, base, v, now=END):
    result = live.dashboard([r], dict(rows=[base]), [v], {}, now)
    assert result["version"] == "2.8.0"
    [row] = result["rows"]
    return row


@pytest.mark.parametrize("side,sign,group", [("home", 1, "C"), ("away", -1, "A")])
def test_player_to_settlement(tmp_path, side, sign, group, stub):
    r, base, v = sample(tmp_path, side)
    before = deepcopy((r, base, v))
    row = replay(r, base, v)
    predict, choose = stub
    assert (r, base, v) == before
    assert row["group"] == group and row["side"] == side
    assert row["decision"] == DECISION and row["status"] == "ml" and not row["reason"]
    raw, model, year = predict.call_args.args
    assert year == 2027 and model == {}
    assert raw == {
        **t10_v20._inputs(r, v, KICK),
        "obp": pytest.approx(sign / 181),
        "slg": pytest.approx(sign / 160),
        "split": pytest.approx(sign * 0.04),
        "long": pytest.approx(sign * 0.01),
        "opp_left": int(side == "away"),
    }
    choose.assert_called_once_with(FORECAST, 2.13, 1.52)
    assert row["book"] == "test" and row["win"] is (side == "home") and row["hit"]
    assert row["ml_net"] == pytest.approx(1.13 if side == "home" else -1)
    assert row["rl_net"] == pytest.approx(0.52)
    for score, hit in [(None, None), ("1–1", True), ("3–1", False), ("5–0", True)]:
        changed = replay(dict(r, score=score, hit=hit, tw_price=3.5), base, v)
        assert not {"ml_net", "rl_net", "score", "win", "hit"} & changed.keys()
        assert changed["decision"] == row["decision"]
        predict.assert_called_with(raw, model, year)
    earlier = replay(r, base, v, KICK - timedelta(minutes=6))
    assert previous(earlier) == previous(row) and "win" not in earlier


def previous(row):
    return {k: row[k] for k in ("group", "decision", "forecast", "price", "ml_price")}


def test_frozen_model_round_trip_without_previous_predictions(records):
    r, base, v = records
    model = json.loads((DATA_DIR / "t28_model.json").read_text(encoding="utf8"))

    def run(fit):
        [row] = live.dashboard([r], dict(rows=[base]), [v], fit, END)["rows"]
        return row

    assert not r["ready21"]
    row = run(model)
    forecast = row["forecast"]
    assert 0 < forecast["win"] < forecast["cover"] < 1
    assert forecast["win"] + forecast["loss1"] == pytest.approx(forecast["cover"])
    assert row["decision"] == attack28.choose(forecast, 2.13, 1.52)
    for fit in ({}, dict(model, through=2027), dict(model, last="2027-07-18")):
        bad = run(fit)
        assert bad["forecast"] is bad["decision"] is None and bad["status"] == "unknown"
        assert bad["ml_net"] == -1 and bad["rl_net"] == pytest.approx(0.52)


def test_cohort_boundary_and_missing_inputs(records, stub):
    r, base, v = deepcopy(records)
    r.update(C=True, fip=1, pen=2)
    v["model"]["home"]["runs"] = 4.5
    v["model"]["away"]["runs"] = 4.0
    assert replay(r, base, v)["group"] == "C"
    v["model"]["away"]["runs"] = 3.9999
    assert replay(r, base, v)["group"] == "low"
    no_bats = replay(dict(r, platoon28={}), base, v)
    assert no_bats["group"] == "low" and no_bats["forecast"] is None
    assert no_bats["status"] == "unknown" and no_bats["ml_net"] == -1


def test_quotes_and_forecast_independent(records, stub):
    r, base, v = records
    predict, choose = stub
    q = base["paired21"]
    for signal, lock in (
        (dict(r, ml_price=2.22), base),
        (dict(r, ml_fresh=1), base),
        (dict(r, intl_book="other"), base),
        (dict(r, ml_event_id="other"), base),
        (dict(r, intl_price=1.62), base),
        (r, dict(base, paired21={})),
        (r, dict(base, paired21=dict(q, seen=END.isoformat()))),
        (r, dict(base, paired21=dict(q, offer=dict(q["offer"], h2h={})))),
    ):
        row = replay(signal, lock, v)
        assert row["forecast"] == FORECAST and row["status"] == "unknown" and row["reason"]
        assert row["decision"] is row["ml_price"] is row["price"] is None
        assert row["hit"] and "ml_net" not in row and "rl_net" not in row
    choose.assert_not_called()
    for forecast in (None, dict(FORECAST, cover=0.90), dict(FORECAST, win=float("nan"))):
        predict.return_value = forecast
        row = replay(r, base, v)
        assert row["forecast"] is row["decision"] is None and row["status"] == "unknown"
        assert row["ml_price"] == 2.13 and row["price"] == 1.52 and row["ml_net"] == -1
    choose.assert_not_called()


def test_standing_offer_is_not_a_new_quote(records, stub):
    r, base, v = deepcopy(records)
    earlier = (prices.B - timedelta(seconds=65)).isoformat()
    base["paired21"]["offer"].update(ml_updated=earlier, rl_updated=earlier)
    r.update(ml_updated=earlier, rl_updated=earlier, ml_fresh=False)
    row = replay(r, base, v)
    assert row["fresh"] is False and row["ml_price"] == 2.13 and row["price"] == 1.52
    assert replay(dict(r, ml_fresh=True), base, v)["status"] == "unknown"


def test_invalid_inputs_do_not_reach_predict(records, stub):
    r, base, v = records
    predict, choose = stub
    for signal, lock, player in (
        (dict(r, observed_b=KICK.isoformat()), base, v),
        (dict(r, split=True), base, v),
        (dict(r, C=True), base, v),
        (dict(r, team=r["home"]), base, v),
        (dict(r, g_first=0.08), base, v),
        (r, dict(base, c=0.30), v),
        (r, dict(base, first_at=base["intl_at"]), v),
        (r, dict(base, seen=END.isoformat()), v),
        (r, base, dict(v, game_pk="999")),
        (r, base, dict(v, seen=END.isoformat())),
        (r, base, dict(v, as_of="2027-07-19")),
        (r, base, dict(v, season28=dict(v["season28"], away=dict(obp=0.3, slg=0.42)))),
    ):
        row = replay(signal, lock, player)
        assert row["forecast"] is row["decision"] is None and row["reason"]
    for rows, locks, players in (
        ([r, r], [base], [v]),
        ([r], [base, base], [v]),
        ([r], [base], [v, v]),
    ):
        result = live.dashboard(rows, dict(rows=locks), players, {}, END)
        for row in result["rows"]:
            assert row["group"] == "missing" and row["forecast"] is None
    assert replay(r, base, v, prices.B)["forecast"] is None
    skip = [
        dict(r, A=False),
        dict(r, zone="FAV"),
        dict(r, kickoff_utc=KICK.replace(year=2026).isoformat()),
    ]
    assert not live.dashboard(skip, dict(rows=[base]), [v], {}, END)["rows"]
    predict.assert_not_called()
    choose.assert_not_called()


def test_two_window_batting_audit_does_not_change_earlier_tags(tmp_path):
    _, base, v = sample(tmp_path)
    [a, b] = list(t10_v16._load(tmp_path, END))
    for phase in (a, b):
        for updates in (
            dict(split_through="2027-07-18"),
            dict(split_first_year=2024),
            dict(home_sp_hand="R"),
            dict(away_sp_hand=None),
            dict(away_split_n=6),
            dict(home_pa_by_slot=[30] * 6 + [29] * 3),
            dict(away_split_pa=310),
            dict(home_long_ops=float("inf")),
            dict(away_split_ops=False),
        ):
            changed = dict(phase, inputs=dict(phase["inputs"], **updates))
            events = [changed if e is phase else e for e in (a, b)]
            with patch.object(t10_v16, "_load", return_value=events):
                [row] = t10_v16.dashboard(tmp_path, dict(rows=[base]), [v], END)
            assert row["A"] and row["C"] is False and not row["platoon28"]
    with patch.object(t10_v16, "_load", return_value=[a, b, b]):
        [row] = t10_v16.dashboard(tmp_path, dict(rows=[base]), [v], END)
        assert "platoon28" not in row and row["A"] and row["C"] is False
    events = t10_v15._read(next(tmp_path.glob("*/" + t10_v15.JOURNAL)))
    for bad in (events + [events[0]], deepcopy(events)):
        if len(bad) == 2:
            bad[1]["inputs"]["away"]["lineup"][0]["h"] += 1
        player = t10_v15.combine(base, bad)
        assert player["locked"] and not player["season28"]


def test_second_window_order_weights_and_hands(tmp_path):
    _, base, _ = sample(tmp_path)
    a, b = t10_v15._read(next(tmp_path.glob("*/" + t10_v15.JOURNAL)))
    club = b["inputs"]["away"]
    # One additional double from the first hitter is present only in B.
    club["lineup"][0].update(h=21, b2=5)
    b["model"]["away"].update(baseball15.team(club))
    v = t10_v15.combine(base, [a, b])
    rates = v["season28"]["away"]
    assert rates["obp"] == pytest.approx((62 + 1.12 / 9) / 181)
    assert rates["slg"] == pytest.approx((68.9 + 2 * 1.12 / 9) / 160)
    first, last = list(t10_v16._load(tmp_path, END))
    first["inputs"].update(away_split_ops=0.90)
    assert t10_v16._platoon28(first, last, v)["away"]["split_ops"] == 0.73
    # Even a consistent hand and sample count cannot repair different hitter IDs.
    for record in (first, last):
        record["identities"][1][1] = 3001
    assert not t10_v16._platoon28(first, last, v)
