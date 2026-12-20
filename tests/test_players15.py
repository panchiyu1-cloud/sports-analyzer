"""Test T-10 player collection without calling MLB or using today's box statistics."""

import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from sports_analyzer.fetch import players15 as live

START = datetime(2026, 6, 3, 0, 5, tzinfo=UTC)
ASOF = START - timedelta(minutes=10)
CARD = dict(game_pk=55, home="Home", away="Away", kickoff_utc=START.isoformat())


def side(team):
    pitcher = team * 10
    hitters = list(range(pitcher + 1, pitcher + 10))
    return dict(
        team=dict(id=team),
        pitchers=[pitcher],
        battingOrder=hitters,
        players={
            f"ID{player}": dict(
                person=dict(id=player, fullName=f"P{player}"),
                battingOrder=str((player - pitcher) * 100),
                gameStatus=dict(isOnBench=False, isSubstitute=False),
                seasonStats=dict(pitching=dict(outs=999), batting=dict(homeRuns=999)),
            )
            for player in [pitcher, *hitters]
        },
    )


def feed():
    return dict(
        gamePk=55,
        metaData=dict(timeStamp="20260602_232700"),
        gameData=dict(
            game=dict(pk=55, type="R", season="2026"),
            datetime=dict(dateTime=START.isoformat(), officialDate="2026-06-02"),
            status=dict(detailedState="Warmup"),
            teams=dict(home=dict(id=1, name="Home"), away=dict(id=2, name="Away")),
            probablePitchers=dict(home=dict(id=10), away=dict(id=20)),
        ),
        liveData=dict(
            plays=dict(allPlays=[dict(pitchIndex=[], about=dict(isComplete=False))]),
            linescore=dict(scheduledInnings=9),
            boxscore=dict(teams=dict(home=side(1), away=side(2))),
        ),
    )


def stat(team, player, **line):
    return dict(player=dict(id=player), season="2026", team=dict(id=team), numTeams=1, stat=line)


def stats(rows, group="pitching"):
    return dict(
        stats=[
            dict(
                type=dict(displayName="byDateRange"),
                group=dict(displayName=group),
                totalSplits=len(rows),
                splits=rows,
            )
        ]
    )


def tables():
    game = dict(
        gamePk=54,
        officialDate="2026-06-01",
        gameType="R",
        status=dict(abstractGameState="Final", detailedState="Final"),
        teams=dict(home=dict(team=dict(id=1)), away=dict(team=dict(id=2))),
    )
    hitters = [
        stat(t, t * 10 + i, **dict.fromkeys(live.BAT.values(), 1))
        for t in (1, 2)
        for i in range(1, 10)
    ]
    starters = [stat(t, t * 10, inningsPitched="31.2", outs=95, earnedRuns=11) for t in (1, 2)]
    yesterday = [
        stat(t, t * 10, gamesStarted=1, gamesPitched=1, inningsPitched="5.1", outs=16)
        for t in (1, 2)
    ]
    yesterday.append(stat(1, 90, gamesStarted=0, gamesPitched=1, inningsPitched="3.2", outs=11))
    return {
        "feed": feed(),
        "schedule": dict(totalGames=1, dates=[dict(date="2026-06-01", games=[game])]),
        "hitting": stats(hitters, "hitting"),
        "pitching": stats(starters),
        "2026-06-01": stats(yesterday),
        "2026-05-31": dict(stats=[]),
        "2026-05-30": dict(stats=[]),
    }


class PregameTest(unittest.TestCase):
    def setUp(self):
        self.data = tables()
        self.now = self.enterContext(patch.object(live, "_now", return_value=ASOF))
        self.request = self.enterContext(patch.object(live, "_get", side_effect=self.get))

    def get(self, query, deadline):
        url, p = query
        if url.endswith("feed/live"):
            return self.data["feed"]
        self.assertEqual(p["gameType"], "R")
        self.assertLess(p["endDate"], "2026-06-02")
        if url.endswith("schedule"):
            return self.data["schedule"]
        return self.data[p["group"] if p["startDate"] != p["endDate"] else p["endDate"]]

    def collect(self):
        return live.fetch_players([CARD])["55"]

    def test_all_data_uses_official_day_instead_of_utc_day(self):
        result = self.collect()
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["home"]["starter"]["outs"], 95)
        self.assertEqual(result["away"]["lineup"][5]["hr"], 1)
        self.assertEqual(result["home"]["pen_outs"], [11, 0, 0])
        self.assertEqual(result["away"]["pen_outs"], [0, 0, 0])
        self.assertEqual(result["as_of"], "2026-06-01")
        self.assertEqual(result["observed_at"], ASOF.isoformat())
        self.assertEqual(self.request.call_count, 7)

    def test_reject_wrong_game_future_feed_and_in_progress(self):
        d = self.data["feed"]
        for obj, key, value in (
            (d, "gamePk", 99),
            (d["metaData"], "timeStamp", "20260602_235800"),
            (d["liveData"]["plays"]["allPlays"][0], "pitchIndex", [0]),
            (d["liveData"]["linescore"], "scheduledInnings", 7),
            (d["gameData"]["teams"]["away"], "name", "Other club"),
            (d["gameData"]["datetime"], "dateTime", ASOF.isoformat()),
            (d["gameData"]["datetime"], "officialDate", "2026-06-06"),
            (d["gameData"]["game"], "type", "S"),
            (d["gameData"]["status"], "detailedState", "In Progress"),
        ):
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                self.assertEqual(self.collect()["status"], "unavailable")
        self.assertEqual(self.request.call_count, 9)

    def test_two_simultaneous_games_share_six_prior_day_calls(self):
        def shared(query, deadline):
            if "/game/56/" in query[0]:
                d = feed()
                d["gamePk"] = d["gameData"]["game"]["pk"] = 56
                return d
            return self.get(query, deadline)

        self.request.side_effect = shared
        data = live.fetch_players([CARD, dict(CARD, game_pk=56)])
        self.assertEqual([d["status"] for d in data.values()], ["ready", "ready"])
        self.assertEqual(self.request.call_count, 8)

    def test_no_prediction_from_probable_only_or_substituted_order(self):
        b = self.data["feed"]["liveData"]["boxscore"]["teams"]["home"]
        b["pitchers"] = [13]
        b["players"]["ID15"]["gameStatus"]["isSubstitute"] = True
        r = self.collect()
        self.assertEqual(r["status"], "incomplete")
        self.assertIsNone(r["home"]["starter"])
        self.assertFalse(r["home"]["lineup"])
        self.assertTrue(r["away"]["starter"])

    def test_missing_player_and_invalid_ip_stay_missing(self):
        self.data["hitting"]["stats"][0]["splits"][0]["player"]["id"] = 777
        self.data["pitching"]["stats"][0]["splits"][0]["stat"]["inningsPitched"] = "31.3"
        r = self.collect()
        self.assertEqual(r["status"], "incomplete")
        self.assertFalse(r["home"]["lineup"])
        self.assertIsNone(r["home"]["starter"])

    def test_never_assume_rest_from_missing_or_unsettled_data(self):
        pending = self.data["schedule"]["dates"][0]["games"][0]["status"]
        with patch.dict(pending, abstractGameState="Live"):
            self.assertIsNone(self.collect()["home"]["pen_outs"])
        self.data["2026-06-01"]["stats"][0]["totalSplits"] += 1
        self.assertIsNone(self.collect()["away"]["pen_outs"])

    def test_no_mixed_day_or_starting_and_relief_appearances(self):
        self.data["2026-06-01"]["stats"][0]["splits"][0]["stat"]["gamesPitched"] = 2
        self.assertIsNone(self.collect()["home"]["pen_outs"])

    def test_clock_checks_before_and_after_http(self):
        self.now.return_value = START
        self.assertEqual(self.collect()["status"], "unavailable")
        self.request.assert_not_called()
        self.now.side_effect = [ASOF, ASOF, START]
        self.assertEqual(self.collect()["status"], "unavailable")

    def test_api_timeout_never_raises_or_triggers_a_false_prediction(self):
        self.request.side_effect = TimeoutError
        self.assertEqual(self.collect()["status"], "unavailable")
