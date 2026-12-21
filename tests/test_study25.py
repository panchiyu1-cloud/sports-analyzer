"""Regression checks for historical screening and pregame fits, with synthetic inputs only."""

from importlib import import_module
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sports_analyzer.models import away25 as model


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("study_v25")


def raw(**changes):
    row = dict(fair=0.65, g=-0.1, mu_for=4, mu_against=4.4, home_flag=0, fip=0.1, pen=2, ops=-0.05)
    return {**row, **changes}


def fit(**changes):
    k = len(model.CORE)
    base = dict(
        year=2025,
        through=2024,
        n=125,
        version=model.VERSION,
        role="away",
        features=list(model.CORE),
        last="2024-09-30",
        mean=[0.0] * k,
        sd=[1.0] * k,
        beta=[0.0] * (k + 1),
    )
    return {**base, **changes}


def test_outcomes_cannot_change_features_or_forecast():
    original = raw()
    after = raw(hit=1, roi=0.8, y_early=1, y_closer_used=1, home_score=3, away_score=10)
    assert model.inputs(original) == model.inputs(after)
    assert model.predict(after, fit(), 2025) == pytest.approx(original["fair"])
    assert model.predict(raw(fair=0.69), fit(), 2025) == pytest.approx(0.69)


def test_strict_low_total_and_both_arms_required():
    low = model.inputs(raw())
    assert low["low"] == low["c"] == low["c_low"] == 1
    assert low["favorite"] == pytest.approx(0.55)
    assert low["loss_share"] == pytest.approx(0.2 / 0.55)
    equal = model.inputs(raw(mu_against=4.5))
    assert equal["low"] == equal["c_low"] == 0 and equal["c"] == 1
    for change in (dict(fip=0), dict(pen=0), dict(pen=-1)):
        other = model.inputs(raw(**change))
        assert other["low"] == 1 and other["c_low"] == other["c"] == 0


@pytest.mark.parametrize(
    "change",
    [
        dict(home_flag=1),
        dict(home_flag=2),
        dict(fair=None),
        dict(g=-0.0599),
        dict(fip=float("nan")),
        dict(ops=np.inf),
        dict(mu_for=0),
        dict(pen=True),
    ],
)
def test_away_predictions_reject_other_side_or_invalid_features(change):
    with pytest.raises(ValueError):
        model.predict(raw(**change), fit(), 2025)


@pytest.mark.parametrize(
    "change",
    [
        dict(year=2024),
        dict(through=2025),
        dict(last="2025-01-01"),
        dict(n=99),
        dict(features=list(reversed(model.CORE))),
        dict(role="full"),
        dict(version="2.4"),
        dict(beta=[0]),
        dict(sd=[0.0] * len(model.CORE)),
    ],
)
def test_wrong_fit_cannot_be_applied(change):
    with pytest.raises(ValueError):
        model.predict(raw(), fit(**change), 2025)


def test_probability_caps_extremes_after_standardizing():
    minimal = dict(features=["x"], mean=[2], sd=[2], beta=[0, 1])
    assert model.probability({"x": 20}, minimal) == pytest.approx(1 / (1 + np.exp(-4)))
    assert model.probability({"x": -50}, minimal) == pytest.approx(1 / (1 + np.exp(4)))
    for q in (0, 1, np.nan):
        with pytest.raises(ValueError):
            model.probability({"x": 0}, minimal, q)


def files(folder):
    rows, prior = [], []
    for year in (2022, 2024, 2025, 2026):
        away = year != 2026
        base = dict(
            game_id=f"BOS{year}04100",
            date=f"{year}-04-10",
            home="BOS",
            away="NYA",
            side="away" if away else "home",
            hit=int(away),
            C=1,
            price=1.75,
            roi=0.75 if away else -1,
        )
        rows.append(
            dict(
                **base,
                **raw(),
                start_utc=base["date"] + "T22:00:00Z",
                repeat=False,
                home_score=4 if away else 1,
                away_score=3,
            )
        )
        if year >= 2024:
            prior.append(
                dict(
                    **base,
                    year=year,
                    low22=1,
                    market_loss1=0.2,
                    loss1=0.21,
                    both_loss1=0.22 if away else 0.2,
                    signal20=True,
                    C20=True,
                )
            )
    rows.append(dict(rows[-1], game_id="BOS202607280", date="2026-07-28", repeat=True))
    rows.append(dict(rows[-1], game_id="BOS202607200", date="2026-07-20", repeat=False, fip=None))
    pd.DataFrame(rows).to_csv(folder / "prices.csv", index=False)
    pd.DataFrame(prior).to_csv(folder / "legacy.csv", index=False)
    pd.DataFrame(prior[:0:-1]).to_csv(folder / "joint.csv", index=False)


def test_prepare_no_backfilling_and_reconcile_prior_by_game(study, tmp_path):
    files(tmp_path)
    d = study.prepare(tmp_path)
    assert list(d.year) == [2022, 2024, 2025, 2026]
    assert list(d.margin_final) == [-1, -1, -1, -2]
    assert d.s20.isna().tolist() == [True, False, False, False]
    assert d.s24.isna().tolist() == [True, True, False, False]
    assert d.s24.dropna().tolist() == [True, False]
    assert d.y_loss1.sum() == 3 and not d.y_win.any()
    all_rows = study.arm(d)
    assert all_rows["hit"] == 3 and all_rows["net"] == pytest.approx(1.25)
    assert all_rows["roi"] == pytest.approx(1.25 / 4)


@pytest.mark.parametrize(
    "filename,key,value",
    [
        ("prices", "price", 1),
        ("prices", "roi", 0.5),
        ("prices", "hit", 0),
        ("prices", "C", 0),
        ("legacy", "signal20", False),
        ("legacy", "price", 1.3),
        ("joint", "market_loss1", 0.21),
        ("joint", "side", "away"),
        ("joint", "C20", False),
        ("joint", "low22", 0),
        ("joint", "both_loss1", 1.5),
        ("joint", "game_id", "other"),
    ],
)
def test_reject_corrupt_odds_settlement_or_prior_archive(study, tmp_path, filename, key, value):
    files(tmp_path)
    p = tmp_path / (filename + ".csv")
    data = pd.read_csv(p)
    data.loc[0, key] = value
    data.to_csv(p, index=False)
    with pytest.raises(ValueError):
        study.prepare(tmp_path)


def joint_cohort():
    rows = []
    for away, low, s20, s24 in product((0, 1), repeat=4):
        rows.append(
            dict(
                date="2025-04-03",
                year=2025,
                side="away" if away else "home",
                C=1,
                low=low,
                s20=bool(s20),
                s24=bool(s24),
                fair=0.65,
                price=1.75,
                roi=0.75 if s20 else -1.0,
                hit=s20,
                y_win=s20,
                y_loss1=0,
            )
        )
    return pd.DataFrame(rows).astype({"s20": "boolean", "s24": "boolean"})


def test_cube_lists_all_conjunctions_with_overlaps(study):
    d = joint_cohort()
    d.loc[len(d)] = dict(d.iloc[-1], C=0)
    history, cube = study.history(d)
    assert history["joint"]["A"]["away"]["n"] == 9
    assert history["joint"]["C"]["away"]["n"] == 8
    for i in range(16):
        assert cube["joint"][str(i)]["n"] == 2 ** (4 - i.bit_count())
    assert cube["joint"]["15"]["n"] == cube["joint"]["15"]["hit"] == 1
    assert cube["2026"]["0"]["roi"] is None


def test_nested_contrasts_use_disjoint_complements(study):
    rows = {r["rule"]: r for r in study.contrasts(joint_cohort()) if r["period"] == "joint"}
    for key, n in {"venue": 8, "low": 4, "one": 4, "extra": 2, "last": 1}.items():
        assert rows[key]["yes"]["n"] == rows[key]["no"]["n"] == n
        assert rows[key]["hit"]["ci"] is None
    assert rows["one"]["roi"]["value"] == pytest.approx(1.75)
    assert rows["one"]["hit"]["value"] == 1


def test_missing_in_joint_window_never_becomes_failed_signal(study):
    d = joint_cohort()
    d.loc[15, "s24"] = pd.NA
    with pytest.raises(ValueError):
        study.history(d)
    with pytest.raises(ValueError):
        study.contrasts(d)


def clubs():
    p, b = [], []
    for i, team in enumerate(("BOS", "NYA")):
        ids = dict(team=team, date="2025-04-10", game_id="BOS202504100")
        p.append(
            dict(
                **ids,
                starts=4,
                early_rate=0.5 - 0.25 * i,
                third_rate=0.5 + 0.25 * i,
                third_bf=50 * i,
                early_kbb=0.1,
                third_kbb=0.3 if i else np.nan,
                y_early=1 - i,
                y_third=i,
                last_start="2025-04-04",
                rest_days=5,
            )
        )
        b.append(
            dict(
                **ids,
                closer_load=15 - 5 * i,
                setup_load=20 - 4 * i,
                core_tired=2 - i,
                closer_b2b=1 - i,
                pen_ok=1,
                y_closer_used=i,
            )
        )
    return pd.DataFrame(p), pd.DataFrame(b)


def test_pitch_features_change_sign_with_venue_and_ignore_targets(study):
    p, b = clubs()
    d = pd.DataFrame(
        [dict(game_id="BOS202504100", date="2025-04-10", home="BOS", away="NYA", side="away")]
    )
    cols = list(model.SP + model.PEN)
    a = study.enhance(d, p, b).iloc[0]
    assert a.complete
    assert a[cols].tolist() == pytest.approx([0.25, 0.25, 0.10, 5, 4, 1, 1])
    rev = study.enhance(d.assign(side="home"), p, b).iloc[0]
    assert rev[cols].tolist() == pytest.approx([-a[c] for c in cols])
    alt = study.enhance(d, p.assign(y_early=0, y_third=0), b.assign(y_closer_used=0))
    assert alt[cols].iloc[0].tolist() == a[cols].tolist()
    assert not study.enhance(d, p.assign(starts=0), b).complete.any()
    assert not study.enhance(d, p, b.iloc[:1]).complete.any()


def test_player_join_rejects_same_day_history_and_nonunique_teams(study, tmp_path):
    p, b = clubs()
    for name in ("sp", "pen"):
        (tmp_path / name).mkdir()
    b.assign(pen_ok=[1, 0]).to_csv(tmp_path / "pen/pen.csv", index=False)
    path = tmp_path / "sp/sp.csv"
    p.assign(rest_days=90).to_csv(path, index=False)
    starters, pen = study.pitches(tmp_path)
    assert len(starters) == 2 and len(pen) == 1 and starters.rest_days.max() == 14
    for frame in (
        p.assign(last_start=p.date),
        p.assign(team="BOS"),
        p.assign(y_early=2),
        p.iloc[:1],
    ):
        frame.to_csv(path, index=False)
        with pytest.raises(ValueError):
            study.pitches(tmp_path)


def test_train_and_test_time_separation(study):
    data = pd.DataFrame(
        dict(year=2024, date="2024-05-08", fip=np.arange(110), hit=np.arange(110) % 2)
    )
    for invalid in (
        data.iloc[:99],
        data.assign(year=2025),
        data.assign(date="2025-04-10"),
        data.assign(fip=np.nan),
        data.assign(hit=2),
    ):
        with pytest.raises(ValueError):
            study.estimate(invalid, 2025, "away", ["fip"], "hit")
    f = study.estimate(data, 2025, "away", ["fip"], "hit")
    for invalid in (
        data,
        data.assign(year=2025),
        data.assign(year=2025, date="2025-04-10", fip=np.nan),
    ):
        with pytest.raises(ValueError):
            study.forecast(invalid, f)


def test_offset_must_be_an_interior_probability_and_date_must_match_year(study):
    train = pd.DataFrame(
        dict(year=2024, date="2024-05-08", fip=np.arange(110), fair=0.65, hit=np.arange(110) % 2)
    )
    fit = study.estimate(train, 2025, "away", ["fip"], "hit", True)
    test = train.iloc[:4].assign(year=2025, date="2025-04-01")
    for q in (0, 1, np.nan):
        with pytest.raises(ValueError):
            study.estimate(train.assign(fair=q), 2025, "away", ["fip"], "hit", True)
        with pytest.raises(ValueError):
            study.forecast(test.assign(fair=q), fit, True)
    for wrong in ("2024-12-30", "2026-01-01"):
        with pytest.raises(ValueError):
            study.forecast(test.assign(date=wrong), fit, True)


def test_roles_use_past_only_fills_and_never_read_current_labels(study):
    rows = []
    for year, n in [(2023, 110), (2024, 4), (2025, 4), (2026, 4)]:
        for i in range(n):
            row = {k: i % 5 for k in study.SP_COLS + study.PEN_COLS}
            row.update(
                game_id=f"BOS{year}0401{i}",
                team="BOS",
                year=year,
                date=f"{year}-04-01",
                y_early=i % 2,
                y_third=int(i % 3 == 0),
                y_closer_used=int(i % 4 == 0),
                avg_pitches=75 if year == 2023 else np.nan if i == 0 else 105,
            )
            rows.append(row)
    df = pd.DataFrame(rows)
    p = df[study.KEY + ["year", "y_early", "y_third", *study.SP_COLS]]
    b = df[study.KEY + ["year", "y_closer_used", *study.PEN_COLS]]
    first, fits = study.roles(p, b)
    assert len(fits) == 12 and len(first) == 12
    for f in fits:
        assert f["through"] == f["year"] - 1 and f["last"] < str(f["year"])
        assert all(not k.startswith("y_") for k in f["features"])
        if f["role"] != "closer_used" and f["year"] == 2024:
            assert f["fill"]["avg_pitches"] == 75
    p, b = p.copy(), b.copy()
    p.loc[p.year == 2024, ["y_early", "y_third"]] = 1
    b.loc[b.year == 2024, "y_closer_used"] = 0
    second, _ = study.roles(p, b)
    cols = ["p_early", "p_third", "p_closer_used"]
    np.testing.assert_allclose(
        first.loc[first.year == 2024, cols], second.loc[second.year == 2024, cols]
    )
    assert first.loc[first.year == 2024, "b_early"].eq(0.5).all()


def test_ninth_inning_counts_require_observable_close_opportunity(study):
    d = pd.DataFrame(
        dict(
            date=["2026-04-01"] * 4,
            y_close9=[1, 1, 1, 0],
            y_closer_ninth=[0, 1, np.nan, 1],
            closer_b2b=[0, 1, 0, 0],
        )
    )
    for name in ("early", "third", "closer_used"):
        d["y_" + name] = [0, 1, 0, 1]
        d["p_" + name] = [0.1, 0.9, 0.1, 0.9]
        d["b_" + name] = 0.5
    stats = study.role_stats(d)
    assert stats["ninth"] == [dict(n=1, used=0), dict(n=1, used=1)]
    assert stats["early"]["old"] == pytest.approx(0.25)
    assert stats["early"]["new"] == pytest.approx(0.01)


def test_score_applies_fixed_price_gate_only_to_selection(study):
    d = joint_cohort()
    d["price"] = 2.0
    d["roi"] = 2 * d.hit - 1
    for name in study.SPECS:
        d["prob_" + name] = 0.514
    d.loc[d.index[0], "prob_away"] = 0.515
    scores = study.score(d)
    assert scores["models"]["away"]["selected"]["n"] == 1
    assert scores["models"]["full"]["selected"]["n"] == 0
    assert scores["models"]["full"]["selected"]["roi"] is None
    assert scores["models"]["away"]["brier"] == pytest.approx(((d.prob_away - d.hit) ** 2).mean())
    assert scores["base"]["n"] == 16 and len(scores["tests"]) == 5


def test_away_replay_compares_all_variants_on_identical_games(study):
    examples = []
    for year, n in [(2023, 160), (2024, 10), (2025, 10), (2026, 10)]:
        for i in range(n):
            row = raw(home_flag=int(i % 4 == 3))
            row.update(model.inputs(row))
            row.update({k: i % 3 for k in model.SP + model.PEN})
            row.update(
                year=year,
                date=f"{year}-05-10",
                hit=i % 2,
                side="home" if i % 4 == 3 else "away",
                complete=i > 0,
                game_id=f"{year}-{i}",
            )
            examples.append(row)
    panel = pd.DataFrame(examples)
    games, fits = study.replay(panel)
    assert len(games) == 21 and games.side.eq("away").all() and games.complete.all()
    assert len(fits) == 20 and all(f["last"] < str(f["year"]) for f in fits)
    assert games[[f"prob_{key}" for key in study.SPECS]].notna().all().all()
    for f in fits:
        earlier = panel[(panel.year < f["year"]) & panel.complete]
        assert f["n"] == (len(earlier) if f["role"] == "pool" else earlier.side.eq("away").sum())
        assert f["features"] == list(study.SPECS[f["role"]])
