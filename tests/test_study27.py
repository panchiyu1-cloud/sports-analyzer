"""Check the public v2.7 figures and replay synthetic, strictly prior-season games."""

import csv
import math
from datetime import date, timedelta
from importlib import import_module
from pathlib import Path
from statistics import mean, stdev

import pytest
from scipy.stats import t

from sports_analyzer.models import risk27 as model
from tests.test_study23 import read


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("study_v27")


def raw(**changes):
    row = dict(g=-0.1, fair=0.65, home_flag=0, mu_for=4, mu_against=4.4, fip=0.1, pen=2, ops=-0.05)
    return dict(row, **changes)


def same_arm(current, previous):
    for k in ("n", "hit", "win", "loss1", "net", "roi", "price"):
        assert current[k] == pytest.approx(previous[k], abs=1e-9)


def test_archive_and_frozen_model_match_original_away_cohorts():
    v25, v26, v27, fit = map(read, ("t25_study", "t26_study", "t27_study", "t27_model"))
    assert v27["version"] == fit["version"] == model.VERSION
    assert fit["fits"]["behind"]["n"] == v25["history"]["all"]["A"]["away"]["n"] == 2192
    assert model.predict(raw(), fit, 2027)["risk"] > 0
    for y, path in v27["paths"].items():
        low = v26["late"][y]["low"]
        for k in ("n", "hit", "win", "loss1"):
            assert path[k] == low[k] == v25["history"][y]["C"]["awayLow"][k]
        assert path["miss"] == path["n"] - path["hit"]
        assert path["loss2"] + path["loss3"] + path["loss4"] == path["miss"]
        for inning, previous in low["innings"].items():
            now = path["innings"][inning]
            for k in ("behind", "recovered", "safe", "kept", "lost"):
                assert now[k] == previous[k]
            assert now["failed"] + now["lost"] == path["miss"]
    for y, group in v27["champ"].items():
        earlier = v25["cube"]["joint" if y == "all" else y]
        assert len(group["arms"]) == len(earlier) == 16
        for mask, item in enumerate(group["arms"]):
            same_arm(item, earlier[str(mask)])


def test_risk_split_and_incremental_comparisons():
    v25, v27 = read("t25_study"), read("t27_study")
    for y, panels in v27["risk"].items():
        prior = v25["history"]["recent" if y == "all" else y]
        same_arm(panels["away"]["base"], prior["A"]["away"])
        same_arm(panels["low"]["base"], prior["C"]["awayLow"])
        same_arm(panels["low"]["base"], v27["arms"][y]["raw"])
        if y in ("joint", "2025", "2026"):
            same_arm(panels["joint"]["base"], v25["cube"][y]["15"])
        else:
            assert "joint" not in panels
        for panel in panels.values():
            a, b, c = panel["base"], panel["keep"], panel["warn"]
            assert b["risk"] < model.LIMIT <= c["risk"]
            assert b["n"] == panel["marketMatched"]["n"] >= panel["overlap"]
            for k in ("n", "hit", "win", "loss1", "miss", "net", "trail"):
                assert a[k] == pytest.approx(b[k] + c[k])
            assert panel["roiGap"]["value"] == pytest.approx(b["roi"] - a["roi"])
            assert panel["brierGap"]["value"] == pytest.approx(
                panel["risk"]["brier"] - panel["market"]["brier"]
            )
    for period, years in (("all", ("2024", "2025", "2026")), ("joint", ("2025", "2026"))):
        for name, panel in v27["risk"][period].items():
            slices = [v27["risk"][year][name] for year in years]
            for k in ("n", "hit", "net"):
                assert panel["marketMatched"][k] == pytest.approx(
                    sum(s["marketMatched"][k] for s in slices)
                )
            assert panel["overlap"] == sum(s["overlap"] for s in slices)


def games():
    for year in range(2021, 2027):
        for i in range(80):
            yield dict(
                **raw(ops=0.01 * (i % 7), mu_for=3.8 + (i % 5) / 10),
                game_id=f"test-{year}-{i}",
                date=(date(year, 4, 1) + timedelta(days=i)).isoformat(),
                margin6=-2 if i % 2 else -1,
                margin_final=(-1, -2, 2, -3, -2, 1, 2, -2)[i % 8],
                price=1.52,
                joint=str(i % 2) if year >= 2025 else "",
            )


def archive(study, path, records):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=records[0])
        writer.writeheader()
        writer.writerows(records)
    return study.read(path)


def test_walk_forward_outcome_isolation(study, tmp_path):
    records = list(games())
    rows = archive(study, tmp_path / "before.csv", records)
    forecasts, fits = study.replay(rows)
    assert len(forecasts) == 240
    for y, fit in fits.items():
        assert fit["last"] == f"{y - 1}-06-19" and fit["through"] == y - 1
        assert fit["fits"]["behind"]["n"] == (y - 2021) * 80
        for name in ("ifBehind", "ifSafe"):
            assert fit["fits"][name]["n"] == (y - 2021) * 40
    # Reversing every 2026 outcome and sixth-inning state can only affect the 2027 fit.
    for r in records:
        if r["date"].startswith("2026"):
            r.update(
                margin_final=-2 if r["margin_final"] >= -1 else 2,
                margin6=0 if r["margin6"] <= -2 else -3,
                price=4.75,
                joint="0",
            )
    other, fits2 = study.replay(archive(study, tmp_path / "after.csv", records))
    assert fits[2027] != fits2[2027]
    for y in (2024, 2025, 2026):
        assert fits[y] == fits2[y]
    for r, changed in zip(forecasts, other, strict=True):
        assert r["game_id"] == changed["game_id"]
        assert r["main"] == (r["mu_for"] + r["mu_against"] < 8.5)
        for k in study.METRICS:
            assert r[k] == changed[k]
        assert r["alert"] is (r["risk"] >= 1 / 3)
        assert r["risk"] == pytest.approx(
            r["behind"] * r["ifBehind"] + (1 - r["behind"]) * r["ifSafe"]
        )
        if r["year"] == 2026:
            assert r["trail"] != changed["trail"] and r["miss"] != changed["miss"]
    result = study.study(forecasts)
    assert result["all"]["away"]["base"]["n"] == 240
    assert result["joint"]["away"]["base"]["n"] == 160
    assert "joint" not in result["2024"]


def test_missing_season_inconsistent_date_and_small_partitions(study, tmp_path):
    rows = archive(study, tmp_path / "train.csv", list(games()))
    for panel in (
        [r for r in rows if r["year"] != 2021],
        [dict(rows[0], date="2026-01-01"), *rows[1:]],
        [dict(r, trail=int(i < 30)) for i, r in enumerate(rows)],
        [dict(r, miss=0) for r in rows],
    ):
        with pytest.raises(ValueError):
            study.train(panel, 2024)


@pytest.mark.parametrize(
    "change",
    [
        dict(mu_for=0),
        dict(fair=math.nan),
        dict(fair=0.4),
        dict(g=-0.05999),
        dict(fip=math.inf),
        dict(home_flag=1),
        dict(ops=-6),
        dict(pen=True),
    ],
)
def test_reject_bad_features(change):
    with pytest.raises(ValueError):
        model.predict(raw(**change), read("t27_model"), 2027)


@pytest.mark.parametrize(
    "change",
    [
        dict(version="2.6.0"),
        dict(year=2026),
        dict(through=2027),
        dict(last="2027-01-01"),
        dict(side="home"),
        dict(inning=7),
        dict(ridge=0),
    ],
)
def test_wrong_vintage_or_specification(change):
    with pytest.raises(ValueError):
        model.predict(raw(), dict(read("t27_model"), **change), 2027)


@pytest.mark.parametrize(
    "change",
    [
        dict(n=90),
        dict(name="ifSafe"),
        dict(features=list(reversed(model.FEATURES))),
        dict(sd=[0] * 7),
        dict(mean=[math.nan] * 7),
        dict(beta=[1]),
    ],
)
def test_corrupt_conditional_fit(change):
    fit = read("t27_model")
    fit["fits"]["ifBehind"].update(change)
    with pytest.raises(ValueError):
        model.predict(raw(), fit, 2027)


@pytest.mark.parametrize(
    "change",
    [
        dict(margin_final=0),
        dict(price=1),
        dict(price=math.inf),
        dict(joint="1"),
        dict(date="2027-07-01"),
        dict(date="2025-07-01", joint=""),
    ],
)
def test_reject_invalid_archive(study, tmp_path, change):
    row = next(games())
    with pytest.raises(ValueError):
        archive(study, tmp_path / "bad.csv", [dict(row, **change)])


def test_no_duplicate_and_strict_total(study, tmp_path):
    item = next(games())
    with pytest.raises(ValueError):
        archive(study, tmp_path / "dup.csv", [item, item])
    cases = [
        dict(item, game_id=i, **changes)
        for i, changes in enumerate([{}, dict(mu_for=4.1), dict(fip=0), dict(pen=0)])
    ]
    assert [r["main"] for r in archive(study, tmp_path / "edge.csv", cases)] == [
        True,
        False,
        False,
        False,
    ]


def test_match_by_season_only_and_break_market_ties_by_id(study):
    rows = [
        dict(year=y, game_id=game, market=risk, alert=warn)
        for y, game, risk, warn in (
            (2024, "a", 0.1, True),
            (2024, "b", 0.2, True),
            (2024, "c", 0.3, False),
            (2025, "f", 0.6, False),
            (2025, "e", 0.6, False),
            (2025, "d", 0.5, True),
            (2026, "g", 0.05, True),
        )
    ]
    for seq in (rows, list(reversed(rows))):
        assert [r["game_id"] for r in study.market_matched(seq)] == ["a", "d", "e"]


def test_paired_error_and_minimum_days(study):
    rows = [dict(date=str(i), a=i / 100, b=i / 200) for i in range(40)]
    differences = [r["a"] - r["b"] for r in rows]
    half = t.ppf(0.975, len(rows) - 1) * stdev(differences) / math.sqrt(len(rows))
    diff = study.contrast(rows, rows, "a", "b")
    assert diff["value"] == pytest.approx(mean(differences))
    assert diff["ci"] == pytest.approx([mean(differences) - half, mean(differences) + half])
    assert study.contrast(rows, rows, "a", "a")["ci"] is None
    assert study.contrast(rows, rows[:29], "a", "b")["ci"] is None
    assert study.contrast(rows, rows[:19] * 2, "a", "b")["ci"] is None
