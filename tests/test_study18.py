"""The replay is frozen and published as aggregates. Use synthetic dates for boundaries."""

import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from sports_analyzer import pipeline
from sports_analyzer.config import DATA_DIR
from tests.test_t10_v16 import A, B, rows, simulate

spec = importlib.util.spec_from_file_location(
    "s18", Path(__file__).parents[1] / "scripts/study_v18.py"
)
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


def test_aggregate_crosscheck():
    d = json.loads((DATA_DIR / "mlb18_study.json").read_text())
    archive = json.loads((DATA_DIR / "mlb16_study.json").read_text())["periods"]
    assert sum(p["all"]["n"] for k, p in d.items() if k != "2026") == 3627
    for name, p in d.items():
        for new, old in (("all", 0), ("C", 2)):
            prior = archive[name]["DOG"]["rows"][old]
            for k in ("n", "wins", "hit", "roi"):
                assert p[new][k] == pytest.approx(prior[k])
        assert len(p["rows"]) == 8
        for r in p["rows"]:
            full = p["all" if r["group"] == "A" else "C"]
            for k in ("wins", "n"):
                assert r["base"][k] == r["yes"][k] + r["no"][k]
                assert r["base"][k] + r["unknown"][k] == full[k]
            assert sum(
                r[s]["roi"] * r[s]["n"] for s in ("yes", "no", "unknown") if r[s]["n"]
            ) == pytest.approx(full["roi"] * full["n"])
            if name != "2026" or r["group"] == "C":
                assert r["hit_gap"]["holm"] is None
    assert d["2026"]["rows"][3]["return"]["holm"] == pytest.approx(0.02947242586)
    assert d["2026"]["rows"][6]["yes"]["wins"] == 13


def test_missing_never_counts_as_rejection_or_pass():
    x = pd.DataFrame(
        [
            dict(
                side="home",
                home_sp_bad=1,
                home_sp_n=5,
                away_sp_bad=2,
                away_sp_n=5,
                home_late_kept=4,
                home_late_n=5,
                away_late_kept=7,
                away_late_n=10,
                g=-0.06,
                open_g=-0.04,
            )
        ]
        * 5
    )
    x.loc[1, "side"] = "away"
    x.loc[2, ["home_sp_n", "home_sp_bad", "open_g"]] = [4, np.nan, np.nan]
    x.loc[3, ["home_sp_bad", "home_late_n"]] = [2, 4]
    x.loc[4, ["away_late_kept", "open_g"]] = [8, -0.040000000001]
    d = replay.signals(x)
    assert d.loc[0, ["P", "H", "PH", "M"]].all()
    assert not d.loc[1, ["P", "H", "PH"]].any()
    assert d.loc[2, ["P", "PH", "M"]].isna().all()
    assert d.loc[3, ["H", "PH"]].isna().all()
    assert not d.loc[4, ["H", "M"]].any()


def test_holm_reserves_ineligible_and_monotone():
    data = [
        {k: dict(p=x, holm=None) for k in ("hit_gap", "roi_gap", "return")}
        for x in (0.011, 0.01, 0.5, None)
    ]
    replay.correct(data)
    assert [r["return"]["holm"] for r in data] == [0.04, 0.04, 1, None]


def test_failures_do_not_erase_existing_price_or_model(tmp_path):
    with (
        patch.object(pipeline.flow18, "capture", side_effect=OSError("fixture")),
        patch.object(pipeline.t10_v18, "capture", side_effect=TimeoutError),
    ):
        simulate(tmp_path, A)
        simulate(tmp_path, B)
    r = rows(tmp_path)[0]
    assert r["A"] and r["C"] and r["hit"] and r["tw_price"] == 1.48
