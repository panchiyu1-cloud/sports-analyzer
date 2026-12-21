"""Venue-split replay, settlement, and frozen summary checks with no private files."""

import json
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sports_analyzer.config import DATA_DIR
from sports_analyzer.models import margin20, upset21
from tests.test_study20 import RAW, synthetic_games


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("study_v21")


@pytest.fixture
def model():
    return json.loads((DATA_DIR / "mlb21_model.json").read_text())


@pytest.fixture
def archive(replay):
    # Two teams in each venue, all four dog outcomes, 40 games/season per venue.
    first = synthetic_games()
    second = first.copy()
    second["game_id"] += "-b"
    second["side"] = first.side.map({"home": "away", "away": "home"})
    second[["home_score", "away_score"]] = first[["away_score", "home_score"]].to_numpy()
    d = pd.concat([first, second], ignore_index=True)
    d["source21"] = "archive"
    d["book"] = "synthetic"
    d["fav_price"] = 1.8
    d["ml_price"] = 2.03 + 0.09 * (np.arange(len(d)) % 3)
    d["fair"] = d["fair"] + 0.04
    d["g"] = [replay.power(f, m) for f, m in zip(d.fav_price, d.ml_price, strict=True)] - d.fair
    d.loc[d.game_id == "2024-05", ["C", "mu_for"]] = np.nan
    return d


@pytest.mark.parametrize("side", ["home", "away"])
def test_split_predictions_are_pregame_only(model, side):
    row = dict(RAW, home_flag=int(side == "home"))
    f = upset21.predict(row, model)
    assert f == margin20.predict(row, model[side]) | {"total": 8.5}
    assert f == upset21.predict(
        dict(row, C=1, hit=1, home_score=6, away_score=0, ml_price=4), model
    )
    assert sum(f[k] for k in margin20.OUTCOMES) == pytest.approx(1)
    assert f["cover"] == pytest.approx(f["win"] + f["loss1"])
    assert f["one"] == pytest.approx(f["win1"] + f["loss1"])


@pytest.mark.parametrize("flag", [None, True, False, -1, 2, 0.5, "1", np.nan])
def test_venue_flag_not_coerced(model, flag):
    with pytest.raises(ValueError):
        upset21.predict(dict(RAW, home_flag=flag), model)


def test_reject_swapped_corrupt_or_incompatible_model(model):
    away = model["away"]
    for bad in (
        model | {"version": "2.0.0"},
        model | {"home": away},
        model | {"home": dict(away, side="home")},
        model | {"through": 2027},
        model | {"home": dict(model["home"], year=2025, through=2024)},
    ):
        with pytest.raises(ValueError):
            upset21.predict(RAW, bad)
    model["home"]["beta"]["win"][1] = 0.001
    with pytest.raises(ValueError):
        upset21.predict(RAW, model)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("ml_price", np.nan),
        ("ml_price", np.inf),
        ("ml_price", 1.7),
        ("ml_price", 1.8),
        ("ml_price", 2.7),  # valid-looking decimal but incompatible with frozen p
        ("fav_price", 1),
        ("book", "   "),
        ("source21", "unverified"),
    ],
)
def test_corrupt_pair_never_backfilled(replay, archive, column, value):
    archive.loc[0, column] = value
    with pytest.raises(ValueError, match="closing moneylines|original market"):
        replay.prepare(archive)


def test_venue_fit_validates_subset_and_clock(replay, archive):
    x = replay.prepare(archive)
    fit = replay.old.fit
    with pytest.raises(ValueError, match="Invalid venue"):
        fit(x, 2024, side="visitor")
    with pytest.raises(ValueError, match="previous-season"):
        fit(x[x.year != 2025], 2026, side="home")
    with pytest.raises(ValueError, match="previous-season"):
        fit(x[x.side == "away"], 2025, side="home")
    x.loc[0, "home_flag"] = 1 - x.loc[0, "home_flag"]
    with pytest.raises(ValueError, match="Incorrect venue"):
        fit(x, 2024, side=x.loc[0, "side"])


def test_walk_forward_and_paired_settlement(replay, archive):
    games, splits, pooled = replay.walk(replay.prepare(archive))
    assert [m["n"] for m in splits] == [240, 319, 399, 479]
    for m, previous in zip(splits, pooled, strict=True):
        assert m["home"]["n"] + m["away"]["n"] == m["n"] == previous["n"]
        for side in upset21.SIDES:
            s = m[side]
            assert int(s["last"][:4]) == s["through"] == m["year"] - 1
            assert s["mean"][0] == int(side == "home")
            assert s["sd"][0] == 1
            assert all(b[1] == 0 for b in s["beta"].values())
    mask = (games.year >= 2024) & games.mu_for.notna()
    fields = ["win21", "loss121", "one21", "cover21", "edge21", "total21", "low21", *replay.RULES]
    assert games.loc[~mask, fields].isna().all().all()
    assert games.loc[mask, fields].notna().all().all()
    d = games[mask]
    wins = d.actual20.isin(("win1", "win2"))
    assert d.ml_roi.eq(np.where(wins, d.ml_price - 1, -1)).all()
    assert d.paired.eq(d.ml_roi - d.roi).all()
    assert d.loc[d.actual20 == "loss1", "paired"].eq(-1.5).all()
    assert d.upset21.eq(d.win21 >= 0.5).all()
    assert d.priced21.eq((d.win21 * d.ml_price - 1) >= 0.03).all()
    assert d.signal21.eq(d.loss121 > d.market_loss1).all()
    assert d.low21.eq(d.mu_for + d.mu_against < 8.5).all()
    for year in (2024, 2025, 2026):
        # Replace only one side's scores in the evaluation year. It must have
        # no effect before next year's training or on the other side's fit.
        changed = archive.copy()
        affected = changed.date.str.startswith(str(year)) & (changed.side == "away")
        changed.loc[affected, ["home_score", "away_score", "hit", "roi"]] = [4, 2, 0, -1]
        rerun, refits, _ = replay.walk(replay.prepare(changed))
        seen = games.year <= year
        pd.testing.assert_frame_equal(
            games.loc[seen, fields], rerun.loc[seen, fields], check_exact=True
        )
        next_index = year - 2023
        assert splits[:next_index] == refits[:next_index]
        assert splits[next_index]["away"]["beta"] != refits[next_index]["away"]["beta"]
        assert [m["home"] for m in splits] == [m["home"] for m in refits]


def test_holm_keeps_empty_comparison_in_family(replay):
    rows = [{key: dict(p=p, holm=None) for key in replay.TESTS} for p in [0.02, None, 0.009, 0.025]]
    replay.holm(rows)
    for key in replay.TESTS:
        assert rows[1][key]["holm"] is None
        assert [rows[i][key]["holm"] for i in [2, 0, 3]] == pytest.approx([0.036, 0.06, 0.06])


def test_public_split_archive_reconciles_with_frozen_v20(model, replay):
    prior = json.loads((DATA_DIR / "mlb20_study.json").read_text())
    d = json.loads((DATA_DIR / "mlb21_study.json").read_text())
    assert d["version"] == model["version"] == upset21.VERSION
    assert d["n"] == prior["n"] == 3627
    assert d["training"] == 1570 and d["repeat"] == 26 and d["excluded"] == 47
    assert model["year"] == 2027 and model["through"] == 2026
    for fit, prev in zip(d["fits"], prior["fits"], strict=True):
        assert fit["year"] == prev["year"] == fit["through"] + 1
        assert fit["home"] + fit["away"] == prev["n"]
    for side in upset21.SIDES:
        assert d["fits"][-1][side] == model[side]["n"]
    assert d["periods"].keys() == prior["periods"].keys()
    for period, panels in d["periods"].items():
        earlier = prior["periods"][period]
        assert set(panels) == set(replay.SPLITS)
        for group, old in [("A", earlier["eligible"]), ("C", earlier["C"])]:
            base = panels["both"]["base"][group]
            assert base["ml_wins"] == old["outright"]
            assert base["roi"] == pytest.approx(old["roi"])
            assert base["n"] == old["n"]
            for key in ("n", "wins", "ml_wins", "loss1", "one", "ml_net"):
                assert sum(panels[s]["base"][group][key] for s in upset21.SIDES) == pytest.approx(
                    base[key]
                )
        for side, panel in panels.items():
            assert [r["rule"] for r in panel["rows"]] == list(replay.RULES)
            c = panel["base"]["C"]
            for row in panel["rows"]:
                for field in ("n", "wins", "ml_wins", "one", "loss1"):
                    assert row["yes"][field] + row["no"][field] == c[field]
                if period != "pooled" or side != "both":
                    assert all(row[k]["holm"] is None for k in replay.TESTS)
                for s in (row["yes"], row["no"]):
                    assert s["wins"] == s["ml_wins"] + s["loss1"]
                    if s["n"]:
                        assert s["paired"] == pytest.approx(s["ml_roi"] - s["roi"])
            for group, src in [
                ("A", panel["base"]["A"]),
                ("C", c),
                ("C20", panel["rows"][0]["yes"]),
            ]:
                assert sum(s["n"] for s in panel["low"][group].values()) == src["n"]
            for section, group in [("metrics", "A"), ("metrics_c", "C")]:
                for target, metric in panel[section].items():
                    assert metric["n"] == panel["base"][group]["n"]
                    metrics = metric["models"]
                    new, old = metrics[target + "21"], metrics[target]
                    assert new["delta"] == pytest.approx(new["brier"] - old["brier"])
    main = d["periods"]["pooled"]
    example = main["both"]["rows"][0]["yes"]
    assert (example["n"], example["ml_wins"], example["wins"]) == (138, 75, 100)
    assert example["ml_roi"] == pytest.approx(0.12945702918848698)
    assert main["away"]["rows"][0]["yes"]["n"] == 134
