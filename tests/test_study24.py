"""Pitching transitions, calibration and chronological splits using only synthetic or public data."""

import json
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sports_analyzer.config import DATA_DIR
from sports_analyzer.models import dynamic24 as model
from sports_analyzer.models import innings23 as old


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("study_v24")


def stored(name):
    return json.loads((DATA_DIR / (name + ".json")).read_text(encoding="utf8"))


def mock_fit(status=2, league="MLB"):
    hazard = np.zeros((9, 4, 3, 3))
    hazard[:, :, :, status] = 1.0
    return dict(
        version=model.VERSION,
        league=league,
        year=2027,
        through=2026,
        n=120,
        last="2026-09-21",
        exit=hazard.tolist(),
        lob=[[1.0, 0.0, 0.0, 0.0]] * 4,
        tto=[1.0, 1.0, 1.0],
        pen=[1.0, 1.0],
        norm=[1.0] * 9,
    )


@pytest.mark.parametrize("league", old.LEAGUES)
def test_distributed_models_match_seasons_and_sides(league):
    params = stored("t24_models")[league]
    f = stored("t23_models")[league]
    s = params["sim"]
    assert s["through"] == 2026 and s["last"] < "2027"
    p = model.forecast(s, f, *f["base"], "stable", n=8000)
    assert p == model.forecast(s, f, *f["base"], "stable", n=8000)
    assert p["home"] + p["away"] + p["draw"] == pytest.approx(1)
    assert p["home"] == pytest.approx(p["walk"] + p["skip"])
    assert (p["draw"] == 0) == (league == "MLB")
    assert 0 < p["extras"] < 0.4
    for side in model.ROLES:
        q = model.vector(p, side)
        assert q["cover"] == pytest.approx(q["draw"] + q["win"] + q["loss1"])
        assert 0 < p[side + "_early"] < 1 and 0 < p[side + "_third"] < 1
        after = model.calibrate(q, params["cal"][side])
        assert 0 <= after["win1"] <= after["win"] <= after["cover"] <= 1
        assert after["one"] == pytest.approx(after["win1"] + after["loss1"])
        assert after["cover"] == pytest.approx(after["win"] + after["draw"] + after["loss1"])
        if league == "MLB":
            c = params["price"][side]
            assert (c["league"], c["year"], c["side"], c["source"]) == ("MLB", 2027, side, "mlb")
            assert c["last"] < "2027"
            assert after["draw"] == 0
        else:
            assert not params["price"]


def test_starter_never_returns_after_a_change():
    f = stored("t23_models")["MLB"]

    def run(s):
        return model.forecast(s, f, 4.0, 4.0, "scenario", n=5000)

    keep = mock_fit()
    continued = run(keep)
    assert continued["home_early"] == continued["away_early"] == 0
    assert continued["home_third"] == continued["away_third"] == 1
    # With no bullpen appearance, changing bullpen rates cannot change a result.
    assert continued == run(dict(keep, pen=[1.6, 0.6]))
    assert continued != run(dict(keep, tto=[1.0, 1.0, 1.6]))
    for status in (0, 1):
        change = mock_fit()
        change["exit"][0] = mock_fit(status)["exit"][0]
        first = run(change)
        assert first["home_early"] == first["away_early"] == 1
        assert first["home_third"] == first["away_third"] == 0
        # Even though later hazards say 'keep', only the bullpen can pitch.
        assert first == run(dict(change, tto=[1.0, 1.4, 0.7]))
        assert first != run(dict(change, pen=[1.0, 1.6]))


def test_doubleheader_and_invalid_models():
    f = stored("t23_models")["KBO"]
    s = mock_fit(league="KBO")
    p = model.forecast(s, f, 4.0, 4.0, "dh", "20270409OBLG1", n=4000)
    assert p["extras"] == 0 and p["draw"] > 0
    for changes in (
        dict(version="old"),
        dict(league="MLB"),
        dict(through=2027),
        dict(year=2026),
        dict(n=2),
        dict(exit=[]),
        dict(lob=[[0.4, 0.1, 0.2, 0.4]] * 4),
        dict(norm=[0] * 9),
        dict(pen=[np.nan, 0.7]),
        dict(tto=[1.1, 1.2]),
    ):
        with pytest.raises(ValueError):
            model.forecast(dict(s, **changes), f, 4.0, 4.0, "bad", n=10)
    for n in (False, 0, 1_000_001):
        with pytest.raises(ValueError):
            model.forecast(s, f, 4.0, 4.0, "bad", n=n)


def test_conditional_heads_preserve_probability_mass():
    raw = dict(home=0.45, away=0.5, draw=0.05, home1=0.14, away1=0.1)
    identity = {k: [0.0, 1.0] for k in model.HEADS}
    home, away = [model.vector(raw, side) for side in ("home", "away")]
    assert home["win1"] == away["loss1"] and away["win1"] == home["loss1"]
    assert model.calibrate(home, identity) == pytest.approx(home)
    high = model.calibrate(home, dict(identity, loss=[3.0, 1.0]))
    assert high["loss1"] > home["loss1"] and high["win"] == pytest.approx(home["win"])
    assert high["cover"] == pytest.approx(high["draw"] + high["win"] + high["loss1"])
    assert high["one"] == pytest.approx(high["win1"] + high["loss1"])
    for bad in (dict(home1=0.46), dict(draw=0.08), dict(away1=-0.1)):
        with pytest.raises(ValueError):
            model.vector(dict(raw, **bad), "home")
    with pytest.raises(ValueError):
        model.vector(raw, "unknown")
    for bad in (dict(draw=1), dict(loss1=0.8), dict(win1=0.46)):
        with pytest.raises(ValueError):
            model.calibrate(dict(home, **bad), identity)
    for bad in ([np.nan, 1], [1, -1], [0, 5]):
        with pytest.raises(ValueError):
            model.adjusted(0.25, bad)


def synthetic_calibration():
    d = pd.DataFrame(
        dict(
            league="NPB",
            side="home",
            date="2024-04-05",
            year=2024,
            margin=np.tile([1, -1, -2, 3, 0], 36),
        )
    )
    for tag in ("base_", "dyn_"):
        d[tag + "win"] = np.linspace(0.25, 0.6, len(d))
        d[tag + "draw"] = 0.02
        d[tag + "win1"] = 0.08
        d[tag + "loss1"] = 0.1
    return d


def test_calibrator_separates_sides_seasons_and_leagues(study):
    d = synthetic_calibration()

    def train(t):
        return study.training_cal(t, "cross", "NPB", "home", 2025)

    before = train(d)
    other = d.assign(margin=-1)
    augmented = pd.concat(
        [
            d,
            other.assign(side="away"),
            other.assign(league="MLB"),
            other.assign(year=2025, date="2025-05-05"),
        ],
        ignore_index=True,
    )
    assert train(augmented) == before
    assert before["n"] == len(d)
    assert before["base"] == before["dyn"]
    for coef in before["base"].values():
        assert model.adjusted(0.1, coef) <= model.adjusted(0.9, coef)
    for bad in (d.iloc[:80], d.assign(date="2025-05-05"), d.assign(year=2023)):
        with pytest.raises(ValueError):
            train(bad)
    assert study.calibrator([0.2] * 29, [1] * 29) == [0.0, 1.0]
    assert study.calibrator([0] * 50, [0] * 50) == [0.0, 1.0]
    for bad in (np.nan, -0.1, 1.1):
        with pytest.raises(ValueError):
            study.calibrator([bad] * 30, [0] * 30)


def test_scoring_home_tiebreak_and_missing_prices(study):
    v = dict(win=0.45, draw=0.1, loss1=0.1, win1=0.1, cover=0.65, one=0.2)
    row = {p + k: x for p in ("base_", "dyn_") for k, x in v.items()}
    row.update(year=2025, league="KBO", side="home", margin=2, home_ml=1.8, away_ml=2.2)
    d = pd.DataFrame(
        [
            row,
            dict(row, side="away", margin=-1),
            dict(row, margin=0),
            dict(row, home_ml=np.nan, away_ml=np.nan),
            dict(row, year=2024),
        ]
    )
    identity = {k: [0.0, 1.0] for k in model.HEADS}
    coefs = {("KBO", side, 2025): dict(base=identity, dyn=identity) for side in model.ROLES}
    result = study.evaluated(d, coefs, True)
    assert len(result) == 4
    for tag in study.METHODS:
        assert list(result[tag + "_right"]) == [1, 1, 0, 1]
        assert list(result[tag + "_ml"][:3]) == pytest.approx([0.8, 0.8, 0.0])
        assert pd.isna(result[tag + "_ml"][3])


def test_historical_pitch_transitions_are_strictly_prior(study, tmp_path):
    lines = []
    for league in old.LEAGUES:
        halves = []
        for year in (2023, 2024):
            for i in range(3):
                gid = f"{league}-{year}-{i}"
                home = [0] * 8 + [2]
                away = [1] + [0] * 8
                lines.append(
                    dict(
                        league=league,
                        date=f"{year}-08-01",
                        game_id=gid,
                        home=" ".join(map(str, home)),
                        away=" ".join(map(str, away)),
                    )
                )
                for side, runs in (("away", away), ("home", home)):
                    for inning, r in enumerate(runs, 1):
                        reliever = i == 0 and inning >= 5
                        pa = 3 + r
                        sp = pa if not reliever else 1 if inning == 5 else 0
                        halves.append(
                            dict(
                                game_id=gid,
                                inning=inning,
                                batting=side,
                                runs=r,
                                pa=pa,
                                sp_pa=sp,
                                sp_runs=0 if reliever else r,
                                rp_count=int(reliever),
                            )
                        )
        pd.DataFrame(halves).to_csv(tmp_path / (league + ".csv"), index=False)
    pd.DataFrame(lines).to_csv(tmp_path / "innings.csv", index=False)
    history = study.training(tmp_path)
    row = history.loc[(history.game_id == "MLB-2023-0") & (history.batting == "away")].set_index(
        "inning"
    )
    assert row.loc[5, "active"] and row.loc[5, "replaced"] and not row.loc[6, "active"]
    assert row.loc[5, "bf"] == 13 and row.loc[6, "bf"] == 14
    assert row.loc[1, "before"] == 0 and row.loc[2, "before"] == 1
    fit = study.fit(history, "MLB", 2024)
    # Bottom ninth contributes to coverage totals only, not exposure/hazard rates.
    assert fit["n"] == 3 and fit["halves"] == 54 and sum(fit["runs"]) == 3
    assert np.allclose(np.array(fit["exit"]).sum(axis=-1), 1)
    assert np.allclose(np.array(fit["lob"]).sum(axis=-1), 1)
    altered = history.copy()
    altered.loc[(altered.league != "MLB") | (altered.year >= 2024), "runs"] = 50
    assert study.fit(altered, "MLB", 2024) == fit
    assert study.fit(history, "MLB", 2025)["n"] == 6
    with pytest.raises(ValueError):
        study.fit(history, "MLB", 2026)
    path = tmp_path / "MLB.csv"
    raw = study.read(path)
    returned = raw.copy()
    returned.loc[5, "sp_pa"] = 1
    for corrupt in (
        returned,
        raw.iloc[1:],
        pd.concat([raw, raw.head(1)]),
        raw.assign(sp_pa=99),
        raw.assign(runs=17),
    ):
        corrupt.to_csv(path, index=False)
        with pytest.raises(ValueError):
            study.training(tmp_path)


def test_original_threshold_and_equal_unit_settlement(study):
    rows = pd.DataFrame(
        dict(
            market_loss1=[0.2, 0.2, 0.2],
            hit=[1, 0, 1],
            y_win=[1, 0, 0],
            roi=[0.8, -1.0, 0.5],
            ml_price=[2.0, 2.0, 2.0],
        )
    )
    for tag in study.METHODS:
        rows[tag + "_loss1"] = [0.2, 0.21, 0.22]
    for arm in study.selections(rows).values():
        assert list(arm.index) == [1, 2]
        r = study.arm(arm)
        assert r["n"] == 2 and r["hits"] == 1 and r["wins"] == 0
        assert r["net"] == -0.5 and r["roi"] == -0.25 and r["ml"] == -1.0
    assert study.arm(rows.iloc[:0])["roi"] is None


def test_report_matches_disjoint_years_and_venues(study):
    data = stored("t24_study")
    assert data["version"] == model.VERSION and len(data["fits"]) == 16
    for r in data["calibration"] + data["fits"]:
        assert r["last"].startswith(str(r["year"] - 1) + "-")
    tests = []
    for league in old.LEAGUES:
        by_year = data["leagues"][league]
        joined = by_year["all"]["all"]
        for key in ("dec", "quoted", "refund", "n"):
            assert joined[key] == sum(by_year[y]["all"][key] for y in ("2025", "2026"))
            assert joined[key] == sum(by_year["all"][s][key] for s in model.ROLES)
        for method in study.METHODS:
            r = joined["rows"][method]
            assert 0 <= r["correct"] <= joined["dec"]
            assert (r["ml"] is None) == (league == "MLB")
        tests.extend((joined["hit"], joined["cover"]))
    pooled = data["mlb"]["all"]["all"]
    for tag, r in pooled["rows"].items():
        assert 0 <= r["wins"] <= r["hits"] <= r["n"] <= pooled["rows"]["c"]["n"]
        assert r["n"] == sum(data["mlb"]["all"][s]["rows"][tag]["n"] for s in model.ROLES)
        assert r["net"] == pytest.approx(r["n"] * r["roi"])
    tests.extend((pooled["hit"], pooled["roi"]))
    assert len(tests) == 10
    high = 0.0
    for i, r in enumerate(sorted(tests, key=lambda v: v["p"])):
        high = min(1.0, max(high, (10 - i) * r["p"]))
        assert r["holm"] == pytest.approx(high)
