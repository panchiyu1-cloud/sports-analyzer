"""Secondary venue analysis, with artificial samples independent of private replays."""

import json
from datetime import date, timedelta
from importlib import import_module
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def cross(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return import_module("cross_v25")


def frame():
    return pd.DataFrame(
        [
            dict(
                league="NPB",
                game_id=f"n{i}",
                date="2025-05-26",
                year=2025,
                side=side,
                mu_home=4.0,
                mu_away=4.49 if i < 5 else 4.50,
                margin=margin,
                both_cover=0.62,
            )
            for i, (side, margin) in enumerate(
                [
                    ("away", 1),
                    ("away", 0),
                    ("away", -1),
                    ("away", -2),
                    ("home", 2),
                    ("home", 0),
                    ("home", -2),
                    ("away", -1),
                ]
            )
        ]
    )


def test_form_coverage_and_strict_total_boundary(cross):
    raw = frame()
    copy = raw.copy()
    result = cross.report(raw)
    pd.testing.assert_frame_equal(copy, raw)
    panel = result["NPB"]["all"]
    assert panel == result["NPB"]["2025"]
    assert panel["low"]["away"] == dict(n=4, hit=3, win=1, draw=1, loss1=1, pred=0.62, one=2)
    assert panel["high"]["away"]["n"] == 1
    assert panel["high"]["home"]["n"] == 2
    assert panel["high"]["home"]["hit"] == 1
    assert panel["all"]["delta"]["value"] == pytest.approx(4 / 5 - 2 / 3)
    assert panel["all"]["delta"]["ci"] is None
    assert result["NPB"]["2026"]["all"]["home"]["pred"] is None
    assert result["NPB"]["2026"]["all"]["delta"]["value"] is None
    assert result == cross.report(raw.assign(home_ml=100.0, away_ml=1.02))


def test_cluster_rule_and_adjustment(cross):
    rows = []
    for i in range(48):
        for league in ("MLB", "NPB", "CPBL", "KBO"):
            for side in ("away", "home"):
                hit = i % 3 != 0 if side == "away" else i % 2 == 0
                rows.append(
                    dict(
                        league=league,
                        game_id=f"{side}{i}",
                        date=(date(2025, 5, 1) + timedelta(days=i)).isoformat(),
                        year=2025,
                        side=side,
                        mu_home=3.9,
                        mu_away=4.2,
                        margin=1 if hit else -2,
                        both_cover=0.6,
                    )
                )
    d = pd.DataFrame(rows)
    data = cross.report(d)
    for item in data.values():
        test = item["all"]["all"]["delta"]
        assert test["value"] == pytest.approx(1 / 6)
        assert test["ci"][0] < test["value"] < test["ci"][1]
        assert test["holm"] == pytest.approx(min(test["p"] * 4, 1))
        assert item["2025"]["all"]["delta"]["holm"] is None
        assert item["all"]["low"]["delta"]["holm"] is None
    same_day = cross.report(d.assign(date="2025-06-01"))
    assert same_day["MLB"]["all"]["all"]["delta"]["ci"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("league", "NL"),
        ("league", "MLB"),
        ("year", 2026),
        ("game_id", "same"),
        ("side", "visitor"),
        ("margin", 1.5),
        ("mu_home", None),
        ("both_cover", 1.1),
        ("both_cover", float("inf")),
        ("y_win", 1),
        ("y_one", 0),
        ("y_loss1", 1),
        ("y_cover", 1),
    ],
)
def test_reject_invalid_rows(cross, field, value):
    with pytest.raises(ValueError):
        cross.report(frame().assign(**{field: value}))


def test_no_invalid_numbers_in_exports(cross, tmp_path):
    output = cross.report(frame())
    cross.export(output, tmp_path)
    assert json.loads((tmp_path / "cross.json").read_text(encoding="utf-8")) == output
    rows = pd.read_csv(tmp_path / "四聯盟主客場涵蓋.csv")
    assert len(rows) == 4 * 3 * 3 * 2
    assert rows.loc[rows["場數"] == 0, "涵蓋率"].isna().all()
