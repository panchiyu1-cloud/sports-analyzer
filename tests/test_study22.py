"""No private archive or live network access needed for the low-score checks."""

import json
from copy import deepcopy
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.stats import poisson, t

from sports_analyzer.analysis import t10_v21, t10_v22
from sports_analyzer.config import DATA_DIR
from sports_analyzer.models import lowscore22 as model
from tests import test_study21 as previous
from tests.test_live21 import sample
from tests.test_study20 import RAW

# Reuse the paired-moneyline synthetic archive and its v2.1 fixture dependency.
archive = previous.archive
replay = previous.replay


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("study_v22")


def read(name):
    return json.loads((DATA_DIR / f"{name}.json").read_text(encoding="utf8"))


@pytest.fixture
def fit():
    return read("mlb22_model")


@pytest.mark.parametrize("total", [2, 7.5, 8.4999, 8.5, 8.5001, 9.5, 24])
def test_fixed_cutoff_is_on_expected_total_not_forecast_probability(fit, total):
    raw = dict(RAW, mu_for=total / 2, mu_against=total / 2)
    estimate = model.predict(raw, dict(fit, beta=[0] * 5))
    assert estimate["low"] == (total < 8.5)
    assert estimate["base"] == pytest.approx(poisson.cdf(8, total))
    assert estimate["prob"] == pytest.approx(estimate["base"])
    assert model.predict(raw, dict(fit, beta=[-5, 0, 0, 0, 0]))["low"] == estimate["low"]


@pytest.mark.parametrize("value", [1.99, 24.1, True, None, np.nan, np.inf, "8"])
def test_invalid_poisson_mean(value):
    with pytest.raises(ValueError):
        model.poisson(value)


def test_features_version_scale_and_no_outcomes(fit):
    assert model.features(RAW) == [8.5, 0, 0, 0.5]
    assert model.features(dict(RAW, home_flag=0)) == [8.5, 1, 8.5, 0.5]
    assert model.predict(RAW, fit) == model.predict(
        dict(RAW, home_score=30, away_score=0, hit=False, y_low=0), fit
    )
    for patch in (
        dict(version="2.1.0"),
        dict(through=2027),
        dict(year=2028, through=2027),
        dict(features=list(reversed(fit["features"]))),
        dict(sd=[0, 1, 1, 1]),
        dict(beta=[0, 0, 0, 0]),
        dict(beta=[0, 0, 0, np.nan, 0]),
    ):
        with pytest.raises(ValueError):
            model.predict(RAW, fit | patch)


def test_low_walk_uses_only_prior_years(study, archive):
    games, fits = study.walk(archive)
    assert [f["n"] for f in fits] == [240, 319, 399, 479]
    assert all(f["year"] - 1 == int(f["last"][:4]) == f["through"] for f in fits)
    cols = ["total22", "prob22", "base22", "low22"]
    mask = games.ready20
    assert games.loc[~mask, cols].isna().all().all()
    assert games.loc[mask, cols].notna().all().all()
    assert games.y_low.eq((games.home_score + games.away_score) <= 8).all()
    assert games.loc[mask, "low22"].eq((games.mu_for + games.mu_against)[mask] < 8.5).all()
    with pytest.raises(ValueError, match="training window"):
        study.fit(games[games.year < 2025], 2026)
    for year in range(2024, 2027):
        # Add runs to both sides. This changes low-total truth but no betting outcome.
        changed = archive.copy()
        changed.loc[archive.date.str.startswith(str(year)), ["home_score", "away_score"]] += 8
        alt, models = study.walk(changed)
        seen = games.year <= year
        pd.testing.assert_frame_equal(games.loc[seen, cols], alt.loc[seen, cols], check_exact=True)
        pos = year - 2023
        assert fits[:pos] == models[:pos] and fits[pos]["beta"] != models[pos]["beta"]


def league_games():
    def game(day, house, road, **overrides):
        return (
            dict(
                league="NPB",
                game_id=f"g{day:02}",
                date=f"2024-04-{day:02}",
                home="H",
                away="A",
                home_score=house,
                away_score=road,
                home_ml=2.1,
                away_ml=1.8,
            )
            | overrides
        )

    rows = [game(i, 5, 3 if i <= 10 else 4) for i in range(1, 21)]
    rows.extend(
        [
            game(10, 7, 5, game_id="other", home="B", away="C"),
            game(21, 0, 1, home_ml=np.nan, away_ml=np.nan),
            game(21, 7, 7, game_id="g21b"),
            game(22, 4, 3, home_ml=1.9, away_ml=1.9),
            game(23, 5, 2, league="KBO"),
            game(24, 3, 9, date="2025-04-24"),
        ]
    )
    return pd.DataFrame(rows[::-1])


def test_both_games_on_a_date_use_identical_history(study):
    games = league_games()
    a = study.prepare_leagues(games).set_index("game_id")
    assert a.loc[["g20", "g23", "g24"], "total40"].isna().all()
    assert a.loc[["g23", "g24"], "season_n"].eq(0).all()
    for k in ("g21", "g21b"):
        r = a.loc[k]
        assert (r.season_n, r.season_sum, r.total40) == (21, 182, 340)
        assert not r.fixed and r.relative and r.form == "away"
    assert pd.isna(a.loc["g21", "market"]) and a.loc["g21b", "market"] == "home"
    assert pd.isna(a.loc["g22", "market"])
    assert a.loc["g22", "total40"] == 338 and a.loc["g22", "fixed"]
    # Changing the first game cannot affect the second game on the same date.
    games.loc[games.game_id.eq("g21"), "away_score"] = 50
    b = study.prepare_leagues(games).set_index("game_id")
    cols = ["total40", "season_n", "season_sum", "fixed", "relative", "form", "market"]
    for k in ("g21", "g21b"):
        pd.testing.assert_series_equal(a.loc[k, cols], b.loc[k, cols])
    assert b.loc["g22", "total40"] == 436 and b.loc["g22", "form"] == "home"


@pytest.mark.parametrize(
    ("col", "bad"),
    [
        ("date", "2024-4-1"),
        ("date", "2023-04-01"),
        ("home", "A"),
        ("away", "  "),
        ("game_id", "g02"),
        ("league", "AAA"),
        ("away_score", -1),
        ("home_score", 4.1),
        ("home_ml", np.nan),
        ("away_ml", 1),
        ("home_ml", np.inf),
    ],
)
def test_reject_invalid_league_data(study, col, bad):
    x = league_games()
    if col == "home_score":
        x[col] = x[col].astype(float)
    x.loc[x.game_id.eq("g01"), col] = bad
    with pytest.raises(ValueError):
        study.prepare_leagues(x)


def test_draw_counts_as_cover_only_and_missing_market_is_not_imputed(study):
    x = study.prepare_leagues(league_games())
    form = study.league_panel(x, "form", True)["all"]
    market = study.league_panel(x, "market", True)["all"]
    assert (form["n"], form["wins"], form["ml_wins"], form["loss1"], form["draw"]) == (
        3,
        3,
        1,
        1,
        1,
    )
    assert (market["n"], market["wins"], market["ml_wins"], market["draw"]) == (1, 1, 0, 1)
    assert "roi" not in market
    tie = league_games()
    tie.loc[tie.game_id.isin([f"g{i:02}" for i in range(1, 21)]), "home_score"] = tie.away_score
    changed = study.prepare_leagues(tie).set_index("game_id")
    assert pd.isna(changed.loc["g21b", "form"]) and changed.loc["g21b", "market"] == "home"


def test_contrasts_cluster_shared_days_before_inference(study):
    a = np.array([1, 1, 0, 0, 1, 1])
    b = np.array([0, 1, 0, 1, 0, 0])

    def sample_days(values):
        return pd.DataFrame({"date": np.repeat(np.arange(6), 2), "hit": np.repeat(values, 2)})

    left, right = sample_days(a), sample_days(b)
    gap = study.gap(left, right, "hit")
    mean = (a - b).mean()
    error = (a - b).std(ddof=1) / np.sqrt(6)
    half = t.ppf(0.975, 5) * error
    assert gap["value"] == pytest.approx(mean)
    assert gap["ci"] == pytest.approx([mean - half, mean + half])
    assert gap["p"] == pytest.approx(2 * t.sf(abs(mean / error), 5))
    assert study.gap(left.iloc[:9], right, "hit")["ci"] is None
    assert study.gap(left.iloc[:0], right, "hit")["value"] is None


def test_locked_forecasts_do_not_depend_on_status_or_price(tmp_path, fit):
    r, lock, v = sample(tmp_path, "home")
    [source] = t10_v21.dashboard([r], [lock], [v], read("mlb21_model"))
    saved = deepcopy((source, v))
    [settled] = t10_v22.dashboard([source], [v], fit)
    assert settled["c20"] and settled["actual_low"] is True
    assert 0 < settled["forecast22"]["prob"] < 1
    for changes, actual in [
        (dict(score=None, actual20=None, hit=None, ml_price=None), None),
        (dict(score="3–5", actual20="win2"), True),
        (dict(score="4–5"), False),
        (dict(score="4–5", hit=False), None),
        (dict(score="4–5", actual20="win2"), None),
    ]:
        [row] = t10_v22.dashboard([source | changes], [v], fit)
        assert row["actual_low"] is actual
        assert row["forecast22"] == settled["forecast22"] and row["c20"]
        if actual is None:
            assert row["actual20"] is None
    assert (source, v) == saved


def test_missing_or_contradictory_locks_do_not_become_negatives(tmp_path, fit):
    r, lock, v = sample(tmp_path)
    [source] = t10_v21.dashboard([r], [lock], [v], read("mlb21_model"))
    for record, snapshots, params in (
        (source, [], fit),
        (source, [v, v], fit),
        (source, [dict(v, locked=False)], fit),
        (dict(source, signal20=False), [v], fit),
        (dict(source, signal20=None), [v], fit),
        (source, [v], dict(fit, year=2026, through=2025)),
    ):
        [result] = t10_v22.dashboard([record], snapshots, params)
        assert result["forecast22"] is None and result["c20"] is None and result["why22"]
    for changes in (dict(A=False), dict(zone="FAV"), dict(kickoff_utc="2026-04-10T00:00:00Z")):
        assert t10_v22.dashboard([source | changes], [v], fit) == []


def test_frozen_cohorts_against_previous_and_postgame(fit, study):
    d = read("mlb22_study")
    prev = read("mlb21_study")
    endings = read("mlb22_endings")
    assert d["version"] == fit["version"] == model.VERSION
    assert [(m["year"], m["n"]) for m in d["fits"]] == [
        (f["year"], f["home"] + f["away"]) for f in prev["fits"]
    ]
    assert fit["n"] == 3579 and fit["through"] == 2026 and fit["year"] == 2027
    for period, groups in d["mlb"].items():
        for name, g in groups.items():
            assert sum(b["n"] for b in g["bands"]) == g["scores"]["n"] == g["all"]["n"]
            assert sum(b["n"] for b in g["bands"][:2]) == g["low"]["n"]
            for band, indicator in [("low", "yes"), ("high", "no")]:
                for field in ("n", "wins", "loss1", "one", "ml_wins"):
                    assert (
                        g[band][field]
                        == prev["periods"][period]["both"]["low"][name][indicator][field]
                    )
                    assert g[band][field] == sum(g[band + "_" + s][field] for s in study.SIDES)
                if period == "pooled":
                    for field in ("n", "wins", "loss1", "one", "away"):
                        assert g[band][field] == endings[name][band][field]
    assert d["mlb"]["pooled"]["C20"]["low"]["n"] == 64


def test_four_league_counts_and_family_correction(study):
    cross = read("mlb22_study")["cross"]
    assert set(cross) == set(study.LEAGUES)
    family = []
    for periods in cross.values():
        for method, p in periods["pooled"].items():
            all_games = p["all"]
            assert all_games["n"] <= p["ready"] <= p["raw"]
            assert (
                all_games["wins"] == all_games["ml_wins"] + all_games["draw"] + all_games["loss1"]
            )
            assert "roi" not in all_games
            assert (
                sum(periods[y][method]["all"]["n"] for y in ("2024", "2025", "2026"))
                == all_games["n"]
            )
            for threshold in study.THRESHOLDS:
                assert p[threshold]["low"]["n"] + p[threshold]["high"]["n"] == all_games["n"]
            if method == "form":
                for name in ("fixed", "venue"):
                    family.extend(p["gaps"][name].values())
    assert len(family) == 16
    prior = 0
    for i, item in enumerate(sorted(family, key=lambda a: a["p"] if a["p"] is not None else 1)):
        if item["p"] is not None:
            prior = min(1, max(prior, (len(family) - i) * item["p"]))
            assert item["holm"] == pytest.approx(prior)
