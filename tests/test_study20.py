"""Regression controls for the one-run replay, independent of private game records."""

import json
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sports_analyzer.config import DATA_DIR
from sports_analyzer.models import margin20

RAW = dict(home_flag=1, fair=0.64, g=-0.09, mu_for=4.0, mu_against=4.5, fip=0.6, pen=6, ops=-0.03)


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("study_v20")


def production_fit():
    return json.loads((DATA_DIR / "mlb20_model.json").read_text())


def test_feature_orientation_and_market_offsets():
    # The favourite wins 55%, of which 19 percentage points are by one run.
    assert margin20.features(RAW) == pytest.approx([1, 8.5, -0.5, 0.6, 6, -0.03, 0.55, 0.19 / 0.55])
    fit = production_fit()
    fit["beta"] = {k: [0.0] * 9 for k in margin20.HEADS}
    p = margin20.predict(RAW, fit)
    assert [p[k] for k in margin20.OUTCOMES] == pytest.approx([0.225, 0.225, 0.19, 0.36])
    assert p["win"] == pytest.approx(p["market_win"])
    assert p["loss1"] == pytest.approx(p["market_loss1"])
    assert p["cover"] == pytest.approx(p["market_cover"])
    # Only the loss-conditional head changes, leaving the ablation intact.
    fit["beta"]["loss1"][0] = 0.3
    changed = margin20.predict(RAW, fit)
    assert changed["win"] == p["win"]
    assert changed["loss1"] > p["loss1"]
    assert changed["cover"] > p["cover"]
    assert changed["anchor_cover"] == pytest.approx(p["cover"])


def test_frozen_model_partitions_and_ignores_results():
    model = production_fit()
    p = margin20.predict(RAW, model)
    assert p == margin20.predict(dict(RAW, home_score=0, away_score=6, hit=0, roi=-1), model)
    assert all(0 < v < 1 for v in p.values())
    assert sum(p[k] for k in margin20.OUTCOMES) == pytest.approx(1)
    assert p["one"] == pytest.approx(p["win1"] + p["loss1"])
    assert p["win"] == pytest.approx(p["win2"] + p["win1"])
    assert p["cover"] == pytest.approx(1 - p["loss2"])
    assert p["cover"] == pytest.approx(p["win"] + p["loss1"])


@pytest.mark.parametrize(
    "update",
    [
        {"fair": 0.59},
        {"g": -0.059},
        {"home_flag": 2},
        {"mu_for": 0},
        {"mu_against": 13},
        {"ops": np.nan},
        {"fip": True},
        {"pen": None},
    ],
)
def test_invalid_pregame_fields(update):
    with pytest.raises(ValueError):
        margin20.predict(RAW | update, production_fit())


@pytest.mark.parametrize(
    "update",
    [
        {"through": 2027},
        {"features": list(reversed(margin20.FEATURES))},
        {"sd": [0.0] * 8},
        {"mean": [0.0] * 7},
        {"year": 2028, "through": 2027},
    ],
)
def test_invalid_fit(update):
    with pytest.raises(ValueError):
        margin20.predict(RAW, production_fit() | update)


def synthetic_games():
    rng = np.random.default_rng(20)
    games = []
    for year in range(2021, 2027):
        for i in range(40):
            side = "away" if i % 2 else "home"
            other = "home" if i % 2 else "away"
            diff = (2, 1, -1, -2)[i % 4]
            fip, pen, ops = rng.normal(size=3)
            day = f"{year}-05-{1 + i // 2:02d}"
            games.append(
                dict(
                    game_id=f"{year}-{i:02d}",
                    date=day,
                    start_utc=day + "T20:00:00Z",
                    repeat=False,
                    side=side,
                    price=1.5,
                    hit=int(diff >= -1),
                    roi=0.5 if diff >= -1 else -1,
                    fair=rng.uniform(0.62, 0.68),
                    g=-0.08,
                    fip=fip,
                    pen=pen,
                    ops=ops / 100,
                    C=int(fip > 0 and pen > 0),
                    mu_for=rng.uniform(3, 5),
                    mu_against=rng.uniform(4, 6),
                    mc_win1=0.12,
                    mc_loss1=0.16,
                    mc_win=0.45,
                    mc_prob=0.61,
                    **{side + "_score": 4 + diff, other + "_score": 4},
                )
            )
    return pd.DataFrame(games)


def test_walk_forward_excludes_target_season_and_missing(replay):
    data = synthetic_games()
    data.loc[data.game_id == "2024-05", ["C", "mu_for"]] = np.nan
    games, fits = replay.walk(replay.prepare(data))
    assert [m["n"] for m in fits] == [120, 159, 199, 239]
    expected = (games.year >= 2024) & games.mu_for.notna()
    fields = [*margin20.OUTCOMES, "one", "win", "cover", "anchor_cover", "signal20", "priced20"]
    assert games.ready20.equals(expected)
    assert games.loc[~expected, fields].isna().all().all()
    assert games.loc[expected, fields].notna().all().all()
    assert set(games.actual20) == set(margin20.OUTCOMES)
    for year in (2024, 2025, 2026):
        altered = data.copy()
        # Switch every result in the test year to a two-run loss for the underdog.
        target = altered.date.str.startswith(str(year))
        for side, other in (("home", "away"), ("away", "home")):
            altered.loc[
                target & (altered.side == side), [side + "_score", other + "_score", "hit", "roi"]
            ] = [2, 4, 0, -1]
        rerun, refits = replay.walk(replay.prepare(altered))
        mask = games.year <= year
        pd.testing.assert_frame_equal(
            games.loc[mask, fields], rerun.loc[mask, fields], check_exact=True
        )
        next_fit = year - 2023
        assert fits[:next_fit] == refits[:next_fit]
        assert fits[next_fit]["beta"] != refits[next_fit]["beta"]


def test_frozen_cohorts_and_scores_against_v19():
    prior = json.loads((DATA_DIR / "mlb19_study.json").read_text())
    current = json.loads((DATA_DIR / "mlb20_study.json").read_text())
    assert current["n"] == prior["n"] == 3627
    assert current["training"] == 1570 and current["repeat"] == 26
    model = production_fit()
    assert model["version"] == current["version"] == margin20.VERSION
    assert model["year"] == 2027 and model["through"] == 2026
    for fit, old in zip(current["fits"], prior["fits"], strict=True):
        assert fit["wins"] + fit["losses"] == fit["n"]
        assert all(fit[k] == old[k] for k in ("year", "through", "last", "n"))
    assert current["fits"][-1].items() <= model.items()
    periods = current["periods"]
    assert set(periods) == {"pooled", "2024", "2025", "2026", "full"}
    assert periods["pooled"]["eligible"]["n"] == 1984
    for name, panel in periods.items():
        old = prior["periods"][name]
        edge = next(row for row in old["rows"] if row["rule"] == "edge")
        for group, reference in [("all", old["all"]), ("C", old["C"]), ("eligible", edge["base"])]:
            stats = panel[group]
            for field in ("n", "wins", "hit", "roi", "net", "dd", "streak"):
                assert stats[field] == pytest.approx(reference[field])
            assert stats["one"] == stats["win1"] + stats["loss1"]
            assert stats["wins"] == stats["outright"] + stats["loss1"]
        assert panel["all"]["n"] == panel["eligible"]["n"] + panel["excluded"]["n"]
        assert len(panel["rows"]) == 4
        for test in panel["rows"]:
            base = panel["C" if test["group"] == "C" else "eligible"]
            assert test["base"] == base
            for field in ("n", "wins", *margin20.OUTCOMES):
                assert sum(test[k][field] for k in ("yes", "no") if test[k]["n"]) == base[field]
            if name != "pooled" or test["yes"]["n"] < 50:
                assert test["roi_gap"]["holm"] is None
        for key, group in [("metrics", "eligible"), ("metrics_c", "C")]:
            metrics = panel[key]
            for field, outcome in [
                ("loss1", "loss1"),
                ("one", "one"),
                ("cover", "wins"),
                ("win", "outright"),
            ]:
                assert metrics[field]["n"] == panel[group]["n"]
                assert metrics[field]["hits"] == panel[group][outcome]
            for k in ("cover", "anchor_cover"):
                assert (
                    metrics["cover"]["models"][k]["brier"]
                    == metrics["component"]["models"][k]["brier"]
                )
