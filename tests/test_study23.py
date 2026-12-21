"""Fixed streams and synthetic records only. No private box scores or network."""

import json
from copy import deepcopy
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sports_analyzer.analysis import t10_v21, t10_v22, t10_v23
from sports_analyzer.config import DATA_DIR
from sports_analyzer.models import innings23 as mc
from tests.test_live21 import sample


def read(key):
    return json.loads((DATA_DIR / f"{key}.json").read_text(encoding="utf8"))


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("study_v23")


@pytest.mark.parametrize("league", mc.LEAGUES)
def test_certified_simulator(league):
    fit = read("t23_models")[league]
    base = fit["base"]
    v = mc.forecast(fit, *base, "a", n=20000)
    assert v == mc.forecast(fit, *base, "a", n=20000)
    assert sum(v[k] for k in ("home", "away", "draw")) == pytest.approx(1)
    assert v["home"] == pytest.approx(v["skip"] + v["walk"])
    assert v["one"] == pytest.approx(v["home1"] + v["away1"])
    assert (v["draw"] == 0) == (league == "MLB")
    for side in ("home", "away"):
        p = mc.view(v, side)
        assert p["cover"] == pytest.approx(p["win"] + v["draw"] + p["loss1"])
        assert 0 < p["loss1"] < p["cover"] < 1
    assert 0 < v["extras"] < 0.3
    cdfs, _ = mc.numerics(fit, *base)
    for j in range(2):
        assert sum(sum(1 - c) for c in cdfs[j][:9]) == pytest.approx(base[j])


def deterministic(one_away, one_home, extra=(0, 0)):
    # Inverse CDF returning exactly k runs. Last nine regulation halves are explicit.
    return [
        [np.zeros(k) for k in row] + [np.zeros(e)]
        for row, e in zip((one_away, one_home), extra, strict=True)
    ]


def test_skip_bottom_nine_and_terminal_plays():
    zero = [0] * 9
    # 5-0 going to the ninth, no opportunity to score the fictional 4 more.
    c = deterministic(zero, [5] + [0] * 7 + [4])
    a, h, skip, wo, tied = mc.play(np.random.default_rng(1), 8, c, np.ones(3), 12)
    assert (skip, wo, tied) == (8, 0, 0) and (h == 5).all()
    c = deterministic(zero, [0] * 8 + [7])
    for dist, margin in ((np.ones(3), 1), (np.zeros(3), 4)):
        a, h, skip, wo, tied = mc.play(np.random.default_rng(1), 8, c, dist, 12)
        assert (skip, wo, tied) == (0, 8, 0) and (h - a == margin).all()


def test_capped_draw_and_unlimited_extras():
    z = [0] * 9
    tied = deterministic(z, z, (1, 1))
    for cap in (9, 11, 12):
        a, h, _, wo, eq = mc.play(np.random.default_rng(2), 9, tied, np.ones(3), cap)
        assert (a == h).all() and (h == cap - 9).all() and wo == 0 and eq == 9
    with pytest.raises(ArithmeticError):
        mc.play(np.random.default_rng(2), 9, tied, np.ones(3), 0)
    for extra in ((0, 1), (2, 0)):
        a, h, _, _, _ = mc.play(
            np.random.default_rng(2), 9, deterministic(z, z, extra), np.ones(3), 0
        )
        assert (a == extra[0]).all() and (h == extra[1]).all()


@pytest.mark.parametrize(
    "year,gid,cap",
    [
        (2024, "", 12),
        (2026, "", 11),
        (2025, "20250510NCOB0", 9),
        (2024, "20240421KTLT1", 9),
        (2024, "20240421KTLT2", 9),
    ],
)
def test_kbo(year, gid, cap):
    assert mc.limit("KBO", year, gid) == cap


def test_bad_dates_and_models():
    f = read("t23_models")["MLB"]
    for bad in [
        dict(through=2027),
        dict(positive=[0.9]),
        dict(walk=[1]),
        dict(cap=12),
        dict(league="ZZZ"),
    ]:
        with pytest.raises(ValueError):
            mc.forecast(dict(f, **bad), 4.0, 4.0, "test", n=10)
    for bad in [True, 0, -1, float("nan"), float("inf"), 15]:
        with pytest.raises(ValueError):
            mc.forecast(f, bad, 4, "test", n=10)


def test_fit_uses_no_future_bottom_or_old_cpbl_extras(study):
    a = [1] * 9 + [5]
    h = [1] * 9 + [6]
    examples = [("CPBL", "2023-06-05", 2023, a, h)] * 120
    fit = study.fit(examples, "CPBL", 2024)
    assert fit["extras_n"] == 0 and fit["positive"] == [1]
    assert fit == study.fit(examples + [("CPBL", "2024-07-09", 2024, a, h)], "CPBL", 2024)
    second = study.fit([*examples, ("CPBL", "2024-07-09", 2024, a, h)], "CPBL", 2025)
    assert second["extras_n"] == 1 and second["n"] == 121
    with pytest.raises(ValueError):
        study.fit(examples, "CPBL", 2026)


def test_reject_impossible_lines(study):
    row = dict(date="2023-05-09", league="MLB", game_id="ex", away="0 " * 9, home="0 " * 8)
    for bad in (row, dict(row, home="0 " * 8 + "5"), dict(row, away="1 " * 10, home="0 " * 10)):
        with pytest.raises(ValueError):
            study.read_lines(pd.DataFrame([bad]))


def test_cutoff_and_doubleheaders(study):
    x = pd.DataFrame(
        [
            dict(
                league="KBO",
                date=f"2025-05-{min(i + 1, 21):02d}",
                home="H",
                away="A",
                home_score=3,
                away_score=2,
                game_id=f"g{i}",
                home_ml=2.0,
                away_ml=1.9,
            )
            for i in range(22)
        ]
    )
    x.loc[20, "home_score"] = 98
    prev = study.previous.prepare_leagues(x)
    f = {("KBO", 2025): dict(base=[4.0, 5.0])}
    out = study.enrich(prev, f)
    assert len(out) == 2
    assert out.mu_away.nunique() == out.mu_home.nunique() == 1
    assert out.season_n.eq(20).all()


def test_quoted_draw_assumption_and_price_gaps(study):
    p = mc.forecast(read("t23_models")["NPB"], 4, 5, "test", n=50)
    row = {prefix + k: v for prefix in ("mc_", "full_") for k, v in p.items()}
    row.update(home_score=3, away_score=3, home_ml=1.8, away_ml=2.1, form="away")
    d = study.cross_results(pd.DataFrame([row, dict(row, home_ml=None, away_ml=None, form=None)]))
    assert d.y_cover[0] == 1 and pd.isna(d.y_cover[1])
    assert d.mc_ml[0] == d.full_ml[0] == 0 and pd.isna(d.mc_ml[1])


@pytest.mark.parametrize("side", ["away", "home"])
def test_locked_pregame_inputs(tmp_path, side):
    r, lock, v = sample(tmp_path, side)
    base = t10_v21.dashboard([r], [lock], [v], read("mlb21_model"))
    [source] = t10_v22.dashboard(base, [v], read("mlb22_model"))
    saved = deepcopy((source, v))
    model = read("t23_models")["MLB"]

    def run(row, locks, fit=model):
        return t10_v23.dashboard([row], locks, fit)[0]

    ref = run(source, [v])
    assert ref["forecast23"] and ref["forecast23"]["n"] == 100000
    assert ref["forecast23"]["win"] == ref["forecast23"][side]
    pending = run(dict(source, hit=None, score=None, intl_price=None), [v])
    assert pending["forecast23"] == ref["forecast23"] and pending["actual20"] is None
    for row, locks, fit in [
        (source, [], model),
        (source, [v, v], model),
        (source, [v], {}),
        (source, [v], read("t23_models")["NPB"]),
        (dict(source, c20=not source["c20"]), [v], model),
        (dict(source, forecast22=None), [v], model),
        (source, [dict(v, locked=False)], model),
    ]:
        result = run(row, locks, fit)
        assert result["why23"] and result["forecast23"] is None and result["c23"] is None
    assert (source, v) == saved


def test_public_report():
    results = read("t23_study")
    assert results["n"] == 100000 and results["repeat"] == 1000000
    assert sum(v["pooled"]["n"] for v in results["leagues"].values()) == 11295
    for ldata in results["leagues"].values():
        assert ldata["pooled"]["n"] == sum(ldata[str(year)]["n"] for year in (2024, 2025, 2026))
        assert ldata["pooled"]["one"]["delta"]["holm"] is not None
    for m in results["mlb"].values():
        g = m["groups"]
        assert g["both"]["n"] <= min(g["old"]["n"], g["new"]["n"])
        assert all(v["win"] + v["loss1"] == v["hit"] for v in g.values())
