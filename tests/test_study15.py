"""Regression tests for the T-10 v1.5 time-split filter comparisons."""

import importlib.util
import json
import unittest
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

_spec = importlib.util.spec_from_file_location(
    "study_v15", Path(__file__).resolve().parents[1] / "scripts" / "study_v15.py"
)
study = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(study)


def game(idx, **kw):
    return {
        "game_id": f"game{idx}",
        "zone": "FAV",
        "g": 0.06,
        "price": 1.5,
        "date": "2024-04-01",
        "fair": 0.65,
        "prob": 0.7,
        "hit": 1,
        "sp": True,
        "pen": True,
        "bat": False,
        "mc": False,
        **kw,
    }


def sample(report, key, zone="FAV"):
    return next(r for r in report["rows"] if r["key"] == key and r["zone"] == zone)


class Study15(unittest.TestCase):
    def test_intersections_disjoint_controls_and_annual_returns(self):
        result = study.evaluate(
            pd.DataFrame(
                [
                    game(1, date="2023-10-01", price=1.6),
                    game(2, price=1.8),
                    game(3, date="2025-03-01", hit=False, price=2),
                    game(4, date="2025-04-01", sp=False, hit=False),
                    game(5, zone="DOG", g=-0.06, price=1.6, bat=True, mc=True),
                ]
            )
        )
        json.dumps(result, allow_nan=False)
        self.assertEqual((result["dev_n"], result["n"], len(result["rows"])), (1, 4, 32))
        self.assertEqual((result["start"], result["end"]), ("2024-04-01", "2025-04-01"))
        self.assertEqual(result["dev_end"], "2023-10-01")
        r = sample(result, "sp_pen")
        self.assertEqual((r["n"], r["n_other"], r["wins"], r["dev_n"]), (2, 1, 1, 1))
        self.assertAlmostEqual(r["dev_roi"], 0.6)
        self.assertAlmostEqual(r["roi"], -0.1)
        self.assertAlmostEqual(r["coverage"], 2 / 3)
        self.assertAlmostEqual(r["base_roi"], -0.4)
        self.assertAlmostEqual(r["lift_roi"], 0.3)
        self.assertAlmostEqual(r["delta_roi"], 0.9)
        self.assertAlmostEqual(r["lift_hit"], 1 / 6)
        self.assertAlmostEqual(r["delta_hit"], 0.5)
        self.assertAlmostEqual(r["year2024"]["roi"], 0.8)
        self.assertEqual(r["year2025"]["base_n"], 2)
        self.assertEqual(r["year2025"]["roi"], -1)
        self.assertEqual(sample(result, "sp_pen_bat_mc", "DOG")["n"], 1)
        self.assertIsNone(sample(result, "sp_pen_bat_mc")["hit"])
        self.assertIsNone(sample(result, "base")["delta_roi"])
        self.assertFalse(r["valid"])
        self.assertIsNone(r["p_roi"])
        self.assertIsNone(r["roi_lo"])
        b = next(x for x in result["calibration"] if x["zone"] == "ALL")
        self.assertAlmostEqual(b["brier_mc"], (0.3**2 + 0.7**2) / 2)
        self.assertAlmostEqual(b["brier_market"], (0.35**2 + 0.65**2) / 2)

    def test_no_retrospective_confirmations_when_early_effect_reversed(self):
        games = []
        for year in (2023, 2024):
            for i in range(160):
                day = date(year, 4, 1) + timedelta(days=i)
                for sp in (False, True):
                    high = sp if year == 2024 else not sp
                    games.append(
                        game(len(games), date=str(day), sp=sp, hit=i % 8 < (7 if high else 2))
                    )
        report = study.evaluate(pd.DataFrame(games))
        r = sample(report, "sp")
        self.assertTrue(r["valid"])
        self.assertLess(r["p_profit"], 0.05)
        self.assertLess(r["p_roi"], 0.05)
        self.assertLess(r["p_hit"], 0.05)
        self.assertLess(r["dev_delta_hit"], 0)
        self.assertFalse(r["confirmed_hit"] or r["confirmed_roi"] or r["confirmed_profit"])
        self.assertIsNone(sample(report, "pen")["p_hit"])
        self.assertIsNone(sample(report, "pen")["p_profit"])
        # Both positive, with a valid, independent-day contrast.
        df = pd.DataFrame(games)
        mask = df.date < "2024"
        df.loc[mask, "sp"] = ~df.loc[mask, "sp"]
        r = sample(study.evaluate(df), "sp")
        self.assertTrue(r["confirmed_hit"] and r["confirmed_roi"] and r["confirmed_profit"])

    def test_day_clusters_and_holm_preserve_missing_tests(self):
        rows = [{"p": p} for p in (None, 0.012, 0.01, 0.03)]
        study._holm(rows, "p")
        self.assertEqual([r["p"] for r in rows], [None, 0.04, 0.04, 0.06])
        frame = pd.DataFrame([game(1), game(2, hit=0), game(3, date="2024-04-02")])
        scores = study._scores(frame, "hit", 2 / 3)
        self.assertTrue(np.allclose(scores.to_numpy(), [-1 / 9, 1 / 9]))
        self.assertFalse(study._ok(100, 50, 29))
        self.assertFalse(study._ok(100, 91, 80))
        self.assertFalse(study._ok(49, 15, 40))
        self.assertTrue(study._ok(50, 10, 30))

    def test_invalid_rows_are_not_silently_assigned_to_controls(self):
        for row in (
            game(1),
            game(2, sp=None),
            game(2, mc="False"),
            game(2, price=np.inf),
            game(2, g=0.05999),
            game(2, zone="DOG"),
            game(2, date="2026-01-01"),
            game(2, prob=1.2),
            game(2, hit=2),
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                study.evaluate(pd.DataFrame([game(1), row]))
