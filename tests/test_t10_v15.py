"""Exercise the actual capture, pricing, simulation and settlement chain offline."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sports_analyzer import pipeline
from sports_analyzer.analysis import t10_v14 as prices
from sports_analyzer.analysis import t10_v15 as v
from sports_analyzer.config import DATA_DIR
from sports_analyzer.models import baseball15 as bb
from sports_analyzer.render.site import Site, render_page
from tests.test_t10_v14 import END, SCORE, START, A, B, game

COEFF = json.loads((DATA_DIR / "mlb15_model.json").read_text(encoding="utf8"))


def raw(at):
    def club(i):
        return dict(
            starter=dict(id=100 + i, name="Pitcher " + str(i), outs=111, er=10 + i),
            lineup=[
                dict(
                    id=10 * i + n,
                    name="Batter " + str(n),
                    pa=81,
                    ab=70,
                    h=22 - i,
                    b2=4,
                    b3=1,
                    hr=2,
                    bb=9,
                    hbp=1,
                    sf=1,
                )
                for n in range(1, 10)
            ],
            pen_outs=[5 + i, 10, 12],
        )

    return dict(
        status="ready",
        source="MLB Stats API",
        game_pk=800,
        kickoff_utc=START.isoformat(),
        feed_at=at.isoformat(),
        observed_at=at.isoformat(),
        as_of="2026-07-17",
        official_date="2026-07-18",
        game_type="R",
        home=club(1),
        away=club(2),
    )


class Model(unittest.TestCase):
    def test_mc_score_histogram_and_sides(self):
        t = raw(A)
        h, a = bb.team(t["home"]), bb.team(t["away"])
        self.assertAlmostEqual(h["pen"], 16.7)
        self.assertAlmostEqual(h["era"], (11 * 27 + 4.25 * 120) / 231)
        sim = bb.simulate(h, a, COEFF)
        self.assertEqual(sim, bb.simulate(h, a, COEFF))
        self.assertEqual(sim["draws"], 100000)
        self.assertAlmostEqual(sim["home_win"] + sim["away_win"], 1)
        self.assertAlmostEqual(sim["home_cover"] + sim["away_cover"] + sim["one_run"], 1)
        self.assertGreater(sim["home_win"], sim["home_cover"])
        self.assertLess(sim["away_win"], 1 - sim["home_cover"])
        self.assertLess(sim["extra_rate"], 0.2)
        s = bb.signals(sim, "away", "DOG", 0.59)
        self.assertAlmostEqual(s["prob"], 1 - sim["home_cover"])
        self.assertFalse(s["sp"] or s["pen"] or s["bat"])
        self.assertTrue(bb.signals(sim, "home", "FAV", sim["home_win"] - 0.02)["mc"])

    def test_missing_players_and_invalid_counts_fail_closed(self):
        for field, val in (
            ("pen_outs", [0, None, 3]),
            ("lineup", []),
            ("starter", {"id": 1, "outs": 8, "er": 0}),
        ):
            with self.assertRaises(ValueError):
                bb.team(dict(raw(A)["home"], **{field: val}))
        t = raw(A)["home"]
        t["lineup"][0]["h"] = 80
        with self.assertRaises(ValueError):
            bb.team(t)

    def test_identity_window_and_training_time(self):
        q = prices.observe(game(A), A)
        for k, val in (
            ("game_pk", 23),
            ("game_type", "P"),
            ("observed_at", B.isoformat()),
            ("as_of", "2026-07-18"),
            ("feed_at", START.isoformat()),
        ):
            self.assertNotIn("model", v.assess(q, dict(raw(A), **{k: val}), COEFF, A))
        self.assertNotIn("model", v.assess(q, raw(A), dict(COEFF, through=2026), A))
        self.assertNotIn("model", v.assess(q, raw(A), COEFF, START))

    def test_changed_starter_or_late_input_not_treated_as_losing_pick(self):
        qs = [prices.observe(game(t), t) for t in (A, B)]
        base = prices.dashboard(qs, [SCORE], END)["rows"][0]
        a = v.assess(qs[0], raw(A), COEFF, A)
        b = v.assess(qs[1], raw(B), COEFF, B)
        b["inputs"]["home"]["starter"]["id"] = 1333
        for snapshots in ([a], [a, b], [b]):
            merged = v.combine(base, snapshots)
            self.assertFalse(merged["locked"])
            self.assertNotIn("net", merged)
            self.assertNotIn("hit", merged)

    def test_after_first_capture_repeat_does_not_refetch_or_reset(self):
        with TemporaryDirectory() as d, patch.object(v.players15, "fetch_players") as fetch:
            folder = Path(d) / "2026-07-18"
            for t in (A, A, B, B):
                c = game(t)
                prices.append(folder, [c], t)
                fetch.return_value = {"800": raw(t)}
                with patch.object(v, "_now", return_value=t):
                    v.capture(folder, [c], t)
            self.assertEqual(fetch.call_count, 2)
            events = prices.read(Path(d))
            result = v.dashboard(Path(d), prices.dashboard(events, [SCORE], END), END)
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["net"], 0.48)
            self.assertTrue(result[0]["locked"] and result[0]["hit"])
            self.assertNotIn("inputs", result[0])
            pre = v.dashboard(Path(d), prices.dashboard(events, [SCORE], B), B)[0]
            self.assertNotIn("hit", pre)
            self.assertTrue(pre["locked"])
            page = render_page(Site(END, None, None, [], t15_games=result), "t10")
            self.assertIn("Pitcher 1", page)
            self.assertIn("100,000", page)
            self.assertIn("Batter 9", page)

    def test_player_timeout_does_not_erase_odds(self):
        with (
            TemporaryDirectory() as d,
            patch.object(pipeline, "SNAPSHOT_DIR", Path(d)),
            patch.object(pipeline, "datetime") as clock,
            patch.object(v.players15, "fetch_players", side_effect=TimeoutError),
            self.assertLogs("sports_analyzer", level="ERROR"),
        ):
            clock.now.return_value = A
            path = pipeline._write_snapshot(A.date(), "mlb", {"games": [game(A)]})
            self.assertTrue(path.is_file())
            self.assertTrue(prices.read(Path(d))[0]["intl"])

    def test_forecast_with_no_tw_is_scored_but_not_priced(self):
        qs = [prices.observe(dict(game(t), tw=None), t) for t in (A, B)]
        inputs = [v.assess(q, raw(t), COEFF, t) for t, q in zip((A, B), qs, strict=True)]
        base = prices.dashboard(qs, [SCORE], END)["rows"][0]
        r = v.combine(base, inputs)
        self.assertTrue(r["locked"] and r["hit"])
        self.assertFalse(r["eligible"])
        self.assertNotIn("net", r)

    def test_dashboard_study_distinguishes_no_sample(self):
        study = json.loads((DATA_DIR / "mlb15.json").read_text(encoding="utf8"))
        self.assertEqual(len(study["rows"]), 32)
        self.assertEqual(study["n"] + study["dev_n"], study["meta"]["eligible_n"])
        for r in study["rows"]:
            if not r["n"]:
                self.assertIsNone(r["roi"])
                self.assertIsNone(r["hit"])
                self.assertFalse(r["confirmed_profit"])
