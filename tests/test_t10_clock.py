"""Clock tests run entirely against a fixture schedule and simulated API calls."""

from __future__ import annotations

import json
import os
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sports_analyzer import budget, moves, pipeline
from sports_analyzer import t10_clock as clock
from sports_analyzer.config import MLB_ODDS_KEY, Settings
from sports_analyzer.fetch.mlb import MlbGame
from sports_analyzer.fetch.odds import BookOdds, OddsEvent, SpreadLine

START = datetime(2026, 7, 19, 0, 8, tzinfo=UTC)
EARLY = START - timedelta(minutes=11)
LATE = START - timedelta(minutes=8)


class ClockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.players = self.enterContext(patch("sports_analyzer.fetch.players15.fetch_players", return_value={}))
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.budget = self.folder / "budget.json"
        self.today = EARLY.date()
        self.settings = Settings(None, "fixture")
        self.game = MlbGame(1, START, "Scheduled", "Reds", "Pirates", None, None, None)
        self.event = OddsEvent(
            "g1",
            MLB_ODDS_KEY,
            START,
            "Reds",
            "Pirates",
            (BookOdds("b1", {"home": 1.65, "away": 2.25}, (SpreadLine(-1.5, 2.15, 1.75),)),),
            EARLY,
        )
        self.card = pipeline.build_mlb_cards([self.game], [], clock.MODEL)[0]
        self.card["tw"] = {
            "captured_at": "2026-07-19T07:57+08:00",
            "h2h": {"home": {"price": 1.57}, "away": {"price": 2.00}},
            "spread": {"line": -1.5, "home": {"price": 1.93}, "away": {"price": 1.66}},
        }
        self.slate = {"date": "2026-07-18", "games": [self.card]}
        self.snaps = [self.slate]
        for module in (pipeline, clock):
            self.enterContext(patch.object(module, "ODDS_BUDGET_PATH", self.budget))
            self.enterContext(patch.object(module, "SNAPSHOT_DIR", self.folder))
        self.enterContext(patch.object(pipeline, "MOVES_DIR", self.folder / "moves"))
        self.enterContext(patch.object(pipeline, "TW_DIR", self.folder / "tw"))
        self.enterContext(patch.object(pipeline, "_latest_snapshots", return_value=self.snaps))
        self.schedule = self.enterContext(patch.object(pipeline.MlbClient, "schedule"))
        self.schedule.return_value = [self.game]
        self.odds = self.enterContext(patch.object(pipeline, "OddsClient")).return_value
        self.odds.credits_remaining.return_value = 498
        self.odds.credits_used.return_value = 2
        self.odds.odds.return_value = [self.event]
        self.now = self.enterContext(patch.object(clock, "_now", return_value=EARLY))
        self.sleep = self.enterContext(patch.object(clock.time, "sleep"))

    def test_real_refresh_maps_each_window_once_and_retains_phone_time(self) -> None:
        self.assertEqual(clock.collect(START, 11, self.settings), 1)
        self.assertEqual(self.odds.odds.call_args.kwargs["markets"], ("h2h", "spreads"))
        self.assertEqual(clock.collect(START, 11, self.settings), 0)
        self.assertEqual(clock._next(self.snaps, EARLY), (START, 8))
        self.now.return_value = LATE
        self.odds.odds.return_value = [replace(self.event, fetched_at=LATE)]
        self.assertEqual(clock.collect(START, 8, self.settings), 1)
        self.assertEqual(self.card["t10v"]["tw_at"], "2026-07-19T07:57+08:00")
        self.assertEqual(self.card["market"]["v14"]["observed"], LATE.isoformat())
        self.assertIsNotNone(self.card["t10"])
        self.assertIsNone(clock._next(self.snaps, LATE))
        self.assertEqual(self.odds.odds.call_count, 2)
        self.assertEqual(len(moves.read(self.folder / "moves")), 8)
        self.assertTrue((self.folder / "2026-07-18" / "mlb.json").exists())

    def test_phone_queued_two_windows_through_real_journal_and_settlement(self) -> None:
        # The phone files reach the checkout before the normal comparison jobs.
        path = pipeline.TW_DIR / "baseball"
        path.mkdir(parents=True)
        self.card.pop("tw")
        for minute, slot, at in (("0756", 11, EARLY), ("0759", 8, LATE)):
            self.now.return_value = at
            update = (at - timedelta(minutes=2)).isoformat()
            game = {
                "id": "phone1",
                "hn": "Reds",
                "an": "Pirates",
                "si": "34731.1",
                "kt": START.isoformat(),
                "ms": [
                    {
                        "name": label,
                        "m": "1",
                        "ss": update,
                        "mv": line,
                        "cs": [{"v": "H", "pd": 100, "pu": h}, {"v": "A", "pd": 100, "pu": a}],
                    }
                    for label, line, h, a in (
                        ("不讓分", None, 47, 170),
                        ("讓分 -1.5", -1.5, 88, 95),
                    )
                ],
            }
            (path / f"2026-07-19-{minute}.json").write_text(json.dumps([game]))
            book = BookOdds(
                "b1",
                {"home": 1.25, "away": 4.1},
                (SpreadLine(-1.5, 1.55, 2.5),),
                updated={"h2h": update, "spreads": update},
            )
            self.odds.odds.return_value = [replace(self.event, fetched_at=at, books=(book,))]
            with patch.object(pipeline, "datetime") as stamp:
                stamp.now.return_value = at
                self.assertEqual(clock.collect(START, slot, self.settings), 1)
        events = pipeline.t10_v14.read(self.folder)
        self.assertEqual([r["phase"] for r in events], ["A", "B"])
        self.assertTrue(all(r["synced"] for r in events), events)
        score = {
            "game_pk": "1",
            "home": "Reds",
            "away": "Pirates",
            "kickoff_utc": START.isoformat(),
            "final_h": "3",
            "final_a": "2",
        }
        results = pipeline.t10_v14.dashboard(events, [score], START + timedelta(hours=4))
        self.assertEqual(results["settled"], 1)
        self.assertAlmostEqual(results["roi"], 0.47)
        self.assertFalse(results["rows"][0]["shape_hit"])
        self.assertTrue(results["rows"][0]["hit"])

    def test_schedule_changes_or_postponement_cost_no_credits(self) -> None:
        for changed in (
            replace(self.game, home="Other"),
            replace(self.game, game_date=START + timedelta(minutes=5)),
            replace(self.game, status="Postponed"),
            replace(self.game, game_pk=2),
        ):
            self.schedule.return_value = [changed]
            self.assertEqual(clock.collect(START, 11, self.settings), 0)
        self.odds.odds.assert_not_called()
        self.snaps.append({"games": [{**self.card, "status": "Cancelled"}]})
        self.assertIsNone(clock._next(self.snaps, EARLY))

    def test_wrong_event_or_late_response_not_recorded(self) -> None:
        for changed in (
            replace(self.event, commence_time=START + timedelta(minutes=20)),
            replace(self.event, fetched_at=EARLY + timedelta(seconds=61)),
        ):
            self.odds.odds.return_value = [changed]
            self.assertEqual(clock.collect(START, 11, self.settings), 0)
            self.assertIsNone(self.card["market"])
        self.assertTrue(self.budget.exists())
        self.assertEqual(moves.read(self.folder / "moves"), [])

    def test_skip_if_late_over_budget_or_multiple_regions(self) -> None:
        self.now.return_value = EARLY + timedelta(seconds=61)
        self.assertEqual(clock.collect(START, 11, self.settings), 0)
        self.now.return_value = EARLY
        self.assertEqual(clock.collect(START, 11, replace(self.settings, odds_regions="eu,us")), 0)
        budget.save(self.budget, budget.BudgetState(self.today.isoformat(), 474, 26))
        self.assertEqual(clock.collect(START, 11, self.settings), 0)
        self.schedule.assert_not_called()
        self.odds.odds.assert_not_called()

    def test_scout_no_api_or_secret_begins_with_earliest_unfilled_slot(self) -> None:
        path = self.folder / "2026-07-18"
        path.mkdir()
        (path / "mlb.json").write_text(json.dumps(self.slate))
        output = self.folder / "output"
        self.now.return_value = EARLY - timedelta(minutes=10)
        with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
            clock.scout()
        self.assertEqual(output.read_text(), f"start={int(START.timestamp())}\nslot=11\n")
        self.sleep.assert_called_once_with(600 - clock.MAX_WAIT)
        self.schedule.assert_not_called()
        self.odds.odds.assert_not_called()
