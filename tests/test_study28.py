"""Check sealed replay counts, offsets, boundaries and future isolation without game logs."""

from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sports_analyzer.models import attack28 as model
from tests.test_study23 import read


def test_aggregate_matches_prior_archives_and_thresholds():
    study, fit, prior = map(read, ("t28_study", "t28_model", "t26_study"))
    x = study["model"]
    assert study["version"] == fit["version"] == model.VERSION
    assert x["raw"] == study["pairs"]["all"]["A"]["n"] == 3554
    assert x["eligible"] == fit["win"]["n"] == 3491
    assert x["test"] == 1965
    for key, group in study["pairs"].items():
        if key in prior["late"]:
            for k in ("n", "win", "hit", "loss1"):
                assert group["low"][k] == prior["late"][key]["low"][k]
        for b in group.values():
            assert b["hit"] == b["win"] + b["loss1"]
            assert b["ml"] - b["rl"] == pytest.approx(b["gap"])
    p = x["periods"]["recent"]
    assert (p["groups"]["ml"]["n"], p["groups"]["rl"]["n"], p["groups"]["pass"]["n"]) == (
        197,
        76,
        1692,
    )
    assert p["policies"]["A"]["roi"] == pytest.approx(-0.091678132)
    assert p["groups"]["ml"]["holm"] > 0.05 and p["groups"]["rl"]["holm"] > 0.05
    assert p["extended"]["n"] == 1516
    for key, r in x["periods"].items():
        q, b = r["policies"]["A"], r["groups"]
        assert q["n"] == b["ml"]["n"] + b["rl"]["n"]
        assert q["n"] + q["skipped"] == b["A"]["n"]
        assert q["wins"] == b["ml"]["win"] + b["rl"]["hit"]
        assert q["net"] == pytest.approx(b["ml"]["mlNet"] + b["rl"]["rlNet"])
        for name in ("mlNet", "rlNet", "hit", "win", "n"):
            assert q["same"][name] == pytest.approx(b["ml"][name] + b["rl"][name])
            if key != "joint":
                assert x["matrix"][key]["cStrong"][name] == pytest.approx(b["cStrong"][name])
    for m in x["matrix"].values():
        for s in ["Strong", "Rest"]:
            for f in ("n", "win", "loss1", "hit", "mlNet", "rlNet"):
                assert sum(m[k + s].get(f, 0) for k in ("low", "high", "home")) == pytest.approx(
                    m["c" + s].get(f, 0)
                )


def test_actions_are_paired_and_have_a_no_action_zone():
    p = dict(win=0.5, cover=0.625)
    assert model.choose(p, 2.06, 1.5)["choice"] == "ml"
    assert model.choose(p, 2.059, 1.5)["choice"] == "pass"
    assert model.choose(p, 2.5, 2)["choice"] == "rl"
    assert model.choose(dict(win=0.5, cover=0.7), 2.2, 1.65)["choice"] == "rl"
    for q, m, r in [(p, 1, 1.5), (p, 2.2, float("nan")), (dict(win=0.5, cover=0.4), 2.3, 1.6)]:
        with pytest.raises(ValueError):
            model.choose(q, m, r)


def test_probabilities_are_exhaustive_and_price_free():
    fit = read("t28_model")
    raw = dict(
        g=-0.1,
        fair=0.65,
        home_flag=0,
        mu_for=4,
        mu_against=4.4,
        fip=0.1,
        pen=2,
        obp=0.01,
        slg=0.06,
        ops=0.07,
        opp_left=1,
        split=0.03,
        long=0.04,
    )
    pred = model.predict(raw, fit, 2027)
    assert pred["win"] + pred["loss1"] == pred["cover"]
    assert pred["cover"] + pred["loss2"] == pytest.approx(1)
    assert pred == model.predict(dict(raw, ml_price=99, home_score=8, hit=0), fit, 2027)
    with pytest.raises(ValueError):
        model.predict(raw, fit, 2026)
    for bad in (dict(ops=0.09), dict(slg=float("nan")), dict(g=-0.01), dict(opp_left=True)):
        with pytest.raises(ValueError):
            model.predict(dict(raw, **bad), fit, 2027)


def test_no_current_season_leakage_or_backfilled_splits(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    study = import_module("study_v28")
    rng = np.random.default_rng(427)
    n = 510

    def noise():
        return rng.uniform(-0.04, 0.04, n)

    obp, slg = noise(), noise()
    d = pd.DataFrame(
        dict(
            game_id=np.arange(n),
            date=np.where(np.arange(n) < 500, "2023-08-01", "2024-08-01"),
            home="H",
            away="A",
            side=rng.choice(["home", "away"], n),
            price=1.6,
            ml_price=2.1,
            home_score=4,
            away_score=rng.choice([2, 3, 5, 6], n),
            home_split_n=7,
            away_split_n=7,
            obp28=noise(),
            slg28=noise(),
            duel=noise(),
            s20=False,
            s24=False,
            fair=0.65,
            g=-0.1,
            mu_for=4 + noise(),
            mu_against=4.7 + noise(),
            fip=noise(),
            pen=noise(),
            obp=obp,
            slg=slg,
            ops=obp + slg,
            split=noise(),
            long=noise(),
            opp_left=rng.integers(0, 2, n),
        )
    )
    d.loc[0, "home_split_n"] = 6
    x = study.prepare(d)
    assert len(x) == n - 1
    assert not x.core.any()
    fit = study.fit(x, 2024, model.ATTACK)
    d.loc[500:, "away_score"] = 10
    d.loc[500:, "split"] = 0.9
    assert fit == study.fit(study.prepare(d), 2024, model.ATTACK)
    assert fit["win"]["n"] == 499
    with pytest.raises(ValueError):
        study.prepare(pd.concat([d, d]))
