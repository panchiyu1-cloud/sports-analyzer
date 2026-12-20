"""Regression checks for timestamp gates, first lock, no look-ahead and settlement."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from sports_analyzer.analysis import t10_v14 as v
from sports_analyzer.analysis.football import market_view
from sports_analyzer.fetch.odds import parse_events
from sports_analyzer.teams import canonical

START = datetime(2026, 7, 19, 0, 8, tzinfo=UTC)
A, B = START - timedelta(minutes=11), START - timedelta(minutes=8)
END = START + timedelta(hours=5)


def game(at: datetime, price: float = 1.48) -> dict:
    stamp = at.isoformat()
    common = dict(
        scheduled=START.isoformat(),
        home=canonical("Reds"),
        away=canonical("Pirates"),
        observed=stamp,
    )
    return dict(
        game_pk=800,
        kickoff_utc=START.isoformat(),
        home="Reds",
        away="Pirates",
        status="Scheduled",
        market=dict(
            v14=dict(**common, method="power", ml_updates=[stamp], rl_updates=[stamp]),
            h2h=dict(home={"fair": 0.72}, away={"fair": 0.28}),
            spread=dict(line=-1.5, home={"fair": 0.55}, away={"fair": 0.45}),
        ),
        tw=dict(
            v14=dict(**common, ml_updated=stamp, rl_updated=stamp),
            h2h=dict(home={"price": price}, away={"price": 2.6}),
            spread=dict(line=-1.5, home={"price": 1.8}, away={"price": 2.0}),
            legs=dict(h2h=1, spread=1),
        ),
    )


SCORE = dict(
    game_pk="800", kickoff_utc=START.isoformat(), home="Reds", away="Pirates", final_h=3, final_a=2
)


class T14(unittest.TestCase):
    def test_window_edges(self) -> None:
        self.assertEqual(
            [v.window(t) for t in [419, 420, 540, 541, 599, 600, 720, 721]],
            ["", "B", "B", "", "", "A", "A", ""],
        )
        self.assertEqual([v.zone(t) for t in [-0.06, 0, 0.06]], ["DOG", "MID", "FAV"])
        self.assertIsNone(v.instant("2026-07-17T13:00"))
        self.assertIsNone(v.observe(game(B), START))

    def test_later_price_and_replay(self) -> None:
        with TemporaryDirectory() as d:
            folder = Path(d) / "2026-07-19"
            for at, c in (
                (A, game(A)),
                (A, game(A)),
                (B, game(B)),
                (B + timedelta(seconds=15), game(B, 1.58)),
            ):
                v.append(folder, [c], at)
            data = v.read(Path(d))
        self.assertEqual(len(data), 3)
        report = v.dashboard(data, [SCORE], END)
        r = report["rows"][0]
        self.assertEqual(
            (r["price"], r["hit"], r["shape_hit"], r["one_run"]), (1.48, True, False, True)
        )
        self.assertEqual(report["roi"], 0.48)
        self.assertEqual(v.dashboard(data, [SCORE], B)["settled"], 0)
        self.assertFalse(v.dashboard(data, [SCORE], A)["both"])

    def test_unpriced_direction_and_split_windows(self) -> None:
        a, b = game(A), game(B)
        b.pop("tw")
        rows = [v.observe(a, A), v.observe(b, B)]
        answer = v.dashboard(rows, [SCORE], END)
        self.assertEqual(answer["cohorts"][0]["wins"], 1)
        self.assertIsNone(answer["roi"])
        self.assertFalse(answer["rows"][0]["synced"])
        self.assertFalse(v.observe(game(A), B)["intl"])
        self.assertFalse(v.observe(game(B), B - timedelta(seconds=30))["intl"])

    def test_source_guards(self) -> None:
        for key, value in (
            ("scheduled", A.isoformat()),
            ("home", "x"),
            ("rl_updates", []),
            ("ml_updates", [None]),
            ("ml_updates", [END.isoformat()]),
        ):
            c = game(A)
            c["market"]["v14"][key] = value
            self.assertFalse(v.observe(c, A)["intl"])
        for key, value in (("line", 1.5), ("away", {"price": 1.0})):
            c = game(A)
            c["tw"]["spread"][key] = value
            self.assertFalse(v.observe(c, A)["synced"])
        c = game(B)
        c["tw"]["v14"]["observed"] = A.isoformat()
        self.assertFalse(v.observe(c, B)["synced"])
        c = game(A)
        c["market"]["h2h"]["stale"] = True
        self.assertFalse(v.observe(c, A)["intl"])

    def test_independent_international_and_price_gates(self) -> None:
        a, b = game(A), game(B)
        first = v.observe(a, A)
        b["tw"]["legs"]["h2h"] = 2
        self.assertFalse(v.decide([first, v.observe(b, B)], END)["eligible"])
        self.assertFalse(v.decide([first, v.observe(game(B, 1.39), B)], END)["eligible"])
        b["market"]["spread"].update(home={"fair": 0.23}, away={"fair": 0.77})
        self.assertFalse(v.decide([first, v.observe(b, B)], END)["eligible"])
        t1, t2 = START - timedelta(minutes=10), START - timedelta(minutes=9)
        self.assertFalse(v.decide([v.observe(game(t), t) for t in (t1, t2)], END)["both"])

    def test_dog_wins_by_nine_and_cancellation(self) -> None:
        rows = []
        for now in (A, B):
            c = game(now)
            c["market"]["h2h"].update(home={"fair": 0.55}, away={"fair": 0.45})
            c["market"]["spread"].update(home={"fair": 0.33}, away={"fair": 0.67})
            rows.append(v.observe(c, now))
        r = v.dashboard(rows, [dict(SCORE, final_h=1, final_a=10)], END)["rows"][0]
        self.assertEqual(
            (r["hit"], r["shape_hit"], r["one_run"], r["team"]), (True, True, False, "Pirates")
        )
        rows.append(v.observe(dict(game(B), status="Postponed"), START))
        self.assertFalse(v.dashboard(rows, [SCORE], END)["rows"][0]["eligible"])

    def test_legacy_or_rescheduled_never_counted(self) -> None:
        legacy = dict(SCORE, t10_fav="home", t10_g=0.12)
        r = v.dashboard([], [legacy], END)
        self.assertEqual(r["tracked"], 0)
        self.assertEqual(r["settled"], 0)
        rows = [v.observe(game(t), t) for t in (A, B)]
        self.assertEqual(v.dashboard(rows, [dict(SCORE, home="Other")], END)["settled"], 0)
        later = dict(
            rows[-1],
            kickoff_utc=(START + timedelta(days=1)).isoformat(),
            seen=END.isoformat(),
            intl=False,
            synced=False,
        )
        self.assertEqual(v.dashboard(rows + [later], [], END)["eligible"], 0)

    def test_provider_clock_survives_parser(self) -> None:
        book = dict(
            key="b",
            last_update=A.isoformat(),
            markets=[
                dict(
                    key="h2h",
                    outcomes=[dict(name="Reds", price=1.6), dict(name="Pirates", price=2.5)],
                )
            ],
        )
        event = parse_events(
            [
                dict(
                    id="k",
                    home_team="Reds",
                    away_team="Pirates",
                    sport_key="baseball_mlb",
                    commence_time=START.isoformat(),
                    bookmakers=[book],
                )
            ],
            fetched_at=B,
        )[0]
        meta = market_view(event, "power")["v14"]
        self.assertEqual(meta["ml_updates"], [A.isoformat()])
        self.assertEqual(meta["observed"], B.isoformat())

    def test_review_can_recover_after_daily_overwrite(self) -> None:
        from unittest.mock import patch

        from sports_analyzer import pipeline, review_store
        from sports_analyzer.fetch.mlb import MlbGame

        with TemporaryDirectory() as d:
            root = Path(d)
            scratch = root / "snapshots"
            for at in (A, B):
                v.append(scratch / "2026-07-18", [game(at)], at)
            official = MlbGame(800, START, "Final", "Reds", "Pirates", None, None, None, 3, 2)
            with (
                patch.multiple(
                    pipeline,
                    SNAPSHOT_DIR=scratch,
                    MLB_REVIEWS_PATH=root / "scores.csv",
                    TW_LEDGER_PATH=root / "tw.csv",
                    FOOTBALL_REVIEWS_PATH=root / "fb.csv",
                    NBA_REVIEWS_PATH=root / "nba.csv",
                ),
                patch.object(pipeline, "MlbClient") as mock,
            ):
                mock.return_value.schedule.return_value = [official]
                mock.return_value.box.return_value = None
                pipeline.run_review(None, now=END)
                pipeline.run_review(None, now=END)
                scores = review_store.read(root / "scores.csv")
                self.assertEqual(len(scores), 1)
                report = v.dashboard(v.read(scratch), scores, END)
                self.assertEqual((report["settled"], report["roi"]), (1, 0.48))
                self.assertEqual(mock.return_value.box.call_count, 1)
