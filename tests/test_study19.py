"""Frozen archive controls and pre-match boundaries on small synthetic examples."""

import json
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sports_analyzer.config import DATA_DIR


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("study_v19")


def test_frozen_totals_and_all_joint_subsets():
    s = json.loads((DATA_DIR / "mlb19_study.json").read_text())
    v18 = json.loads((DATA_DIR / "mlb18_study.json").read_text())
    assert s["n"] == 3627 and [f["n"] for f in s["fits"]] == [1570, 2303, 2948, 3579]
    p = s["periods"]
    assert p["2026"]["all"] == {**p["2026"]["all"], **v18["2026"]["all"]}
    assert p["2026"]["rows"][0]["yes"]["wins"] == 39
    assert p["2026"]["rows"][0]["yes"]["n"] == 51
    assert p["prior"]["rows"][0]["yes"]["wins"] == 253
    assert p["pooled"]["calibration"]["n"] == 1927
    assert p["pooled"]["rows"][2]["yes"]["n"] == 37
    assert p["pooled"]["rows"][2]["return"]["holm"] is None
    assert p["pooled"]["rows"][3]["base"]["n"] == 1984
    for key, panel in p.items():
        assert panel["C"]["n"] + panel["c_no"]["n"] + panel["missing_c"] == panel["all"]["n"]
        for r in panel["rows"]:
            for k in ("wins", "n"):
                assert r["yes"][k] + r["no"][k] == r["base"][k]
            if key != "pooled":
                assert r["roi_gap"]["holm"] is None
        if c := panel["calibration"]:
            for method in c["rows"].values():
                for field in ("n", "wins"):
                    assert sum(g[field] for g in method["bins"]) == c[field]


def test_rolling_forecast_never_learns_target_year(replay):
    rng = np.random.default_rng(131)
    frame = pd.DataFrame(
        dict(
            date=[f"{y}-04-30" for y in range(2021, 2027) for _ in range(100)],
            hit=rng.integers(2, size=600),
            mc_prob=rng.uniform(0.35, 0.85, size=600),
        )
    )
    out, fits = replay.calibrated(frame)
    assert out[out.date < "2024"].cal19.isna().all()
    assert all(f["last"][:4] == str(f["year"] - 1) for f in fits)
    for year in (2024, 2025, 2026):
        perturbed = frame.copy()
        target = frame.date.str.startswith(str(year))
        assert target.sum() == 100
        perturbed.loc[target, "hit"] = 0
        changed, other = replay.calibrated(perturbed)
        before_next = frame.date.lt(str(year + 1))
        assert np.allclose(
            out.loc[before_next, "cal19"], changed.loc[before_next, "cal19"], equal_nan=True
        )
        cutoff = year - 2024 + 1
        assert fits[:cutoff] == other[:cutoff]
        assert fits[cutoff] != other[cutoff]


def test_pregame_conditions_and_missing_inputs(replay):
    data = pd.DataFrame(
        dict(
            C=[1, 1, 1, 0, np.nan],
            PH=[True, False, None, False, None],
            fair=[0.61, 0.61, 0.61, 0.61, 0.61],
            open_fair=[0.63, np.nan, 0.629, 0.62, 0.64],
            price=[2.0] * 5,
            cal19=[0.515, 0.5149, None, 0.52, 0.5],
        )
    )
    grouped = replay.classify(data)
    assert bool(grouped.edge.iloc[0]) and not grouped.edge.iloc[1]
    assert bool(grouped["drop"].iloc[0]) and not grouped["drop"].iloc[2]
    assert pd.isna(grouped["drop"].iloc[1]) and pd.isna(grouped.edge.iloc[2])
    assert grouped.reverse.iloc[1] and not grouped.reverse.iloc[0]
    assert grouped.reverse.iloc[2:].isna().all()
    assert not grouped.complete.iloc[2] and grouped.complete.iloc[3:].isna().all()


def test_keep_drawdown_order_and_equal_prob_bin(replay):
    d = pd.DataFrame(
        dict(
            date=["2026-07-02"] * 5,
            price=[2] * 5,
            roi=[-1, -1, 1, -1, -1],
            hit=[0, 0, 1, 0, 0],
            fair=[0.6] * 5,
            open_fair=[np.nan] * 5,
            mc_prob=[0.7] * 5,
            cal19=[0.65] * 5,
            model_e=[0.55, 0.55, 0.55, 0.55, np.nan],
        )
    )
    assert replay.stats(d)["dd"] == 3 and replay.stats(d)["streak"] == 2
    scores = replay.reliability(d)
    assert scores["n"] == 4 and scores["rows"]["mc_prob"]["bins"][0]["lo"] == 0.7
    assert scores["rows"]["cal19"]["brier"] == pytest.approx((3 * 0.65**2 + 0.35**2) / 4)
