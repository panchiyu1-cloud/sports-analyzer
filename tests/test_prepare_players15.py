"""Offline checks of Retrosheet prior-day chronology. All fixtures are synthetic."""

import csv
import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts import prepare_players_v15 as players


def line(turns=9):
    return {f"inn{i}": "0" if i <= turns else "" for i in range(1, 11)}


def replay(schedule):
    # Team A's starting pitcher and leadoff hitter move to C. Every day
    # includes a preceding relief appearance by tomorrow's starting pitcher.
    rows = {"gameinfo": [], "teamstats": [], "pitching": [], "batting": []}
    for idx, (day, home, suspend) in enumerate(schedule):
        base = {"gid": str(idx), "date": day, "gametype": "regular"}
        rows["gameinfo"].append(
            dict(
                base, visteam="B", hometeam=home, suspend=suspend, innings="9", hruns="2", vruns="1"
            )
        )
        for team in (home, "B"):
            club = "A" if team == "C" else team
            side = dict(base, team=team, stattype="value")
            roster = {f"start_l{i}": club + str(i) for i in range(1, 10)}
            starters = club + ("rp" if team == "C" else "sp")
            rows["teamstats"].append(dict(side, **line(), **roster, start_f1=starters))
            rows["pitching"].extend(
                [
                    dict(side, id=starters, p_ipouts="18", p_er="1", p_gs="1"),
                    dict(
                        side,
                        id=club + "rp2" if team == "C" else club + "rp",
                        p_ipouts="9",
                        p_er="2",
                        p_gs="",
                    ),
                ]
            )
            for player in roster.values():
                stats = dict.fromkeys(players.BAT.values(), "0")
                stats.update(b_pa="4", b_ab="3", b_h="1", b_w="1", b_d="1")
                rows["batting"].append(dict(side, **stats, id=player))

    with ZipFile(io.BytesIO(), "w") as archive:
        for name, data in rows.items():
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
            archive.writestr(f"2024{name}.csv", buf.getvalue())
        return list(players.season(archive, 2024))


class ReplayTests(unittest.TestCase):
    def test_doubleheader_does_not_leak_first_game_to_second(self):
        # Source order scrambled on purpose
        next_day = ("20240502", "A", "")
        first = ("20240501", "A", "")
        x, y, z = replay([next_day, first, first])
        self.assertEqual(x["home"], y["home"])
        self.assertEqual(x["home"]["starter"]["outs"], 0)
        self.assertEqual(y["home"]["lineup"][0]["pa"], 0)
        self.assertEqual(z["home"]["starter"], dict(id="Asp", outs=36, er=2))
        self.assertEqual(z["home"]["lineup"][0]["b2"], 2)
        self.assertEqual(z["home"]["pen_outs"], [18, 0, 0])

    def test_player_totals_follow_trades_but_relief_outs_follow_club(self):
        _, traded = replay([("20240501", "A", ""), ("20240503", "C", "")])
        self.assertEqual(traded["home"]["starter"], dict(id="Arp", outs=9, er=2))
        self.assertEqual(traded["home"]["lineup"][0]["pa"], 4)
        self.assertEqual(traded["home"]["pen_outs"], [0, 0, 0])
        self.assertEqual(traded["away"]["pen_outs"], [0, 9, 0])

    def test_suspension_omitted_and_workload_marked_at_both_dates(self):
        a, b, c = replay(
            [
                ("20240501", "A", "20240601"),
                ("20240502", "A", ""),
                ("20240602", "A", ""),
                ("20240605", "A", ""),
            ]
        )
        self.assertIsNone(a["home"]["pen_outs"])
        self.assertIsNone(b["home"]["pen_outs"])
        self.assertEqual(a["home"]["starter"]["outs"], 0)
        self.assertEqual(b["home"]["starter"]["outs"], 18)
        self.assertEqual(c["home"]["pen_outs"], [0, 0, 9])

    def test_tenth_inning_zero_counts_and_seven_inning_games_stay_separate(self):
        box = dict(innings="", hruns="5", vruns="3")
        h = dict(line(10), inn4="3", inn10="2")
        a = dict(line(10), inn5="3")
        result = players.labels(box, h, a)
        self.assertEqual(
            result, dict(innings=9, extra=True, home_9=3, away_9=3, home_score=5, away_score=3)
        )
        self.assertEqual(players.labels(dict(box, innings="7"), h, a)["innings"], 7)
        self.assertEqual(players.labels(box, line(8), line(9))["innings"], 9)
        self.assertEqual(players.labels(box, line(6), line(6))["innings"], 6)

    def test_wrong_archive_rejected(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "2018.zip").write_bytes(b"wrong snapshot")
            with self.assertRaisesRegex(ValueError, "archive changed"):
                players.verify_archives(Path(tmp))
