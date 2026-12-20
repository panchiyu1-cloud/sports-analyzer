"""Build prior-day player snapshots for the T-10 v1.5 historical replay.

Source: https://www.retrosheet.org/downloads/csvdownloads.html
The information used here was obtained free of charge from and is copyrighted by
Retrosheet.  Interested parties may contact Retrosheet at 20 Sunset Rd., Newark, DE 19711.

The actual starter & batting order proxy a published lineup. Retrosheet does not
establish whether the same names were available at the T-10 observation time.
This script never reads the result of the target game to choose its lineup.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import date
from io import TextIOWrapper
from itertools import groupby
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

URL = "https://www.retrosheet.org/downloads/{year}/{year}csvs.zip"
SHA256 = {
    2018: "4c6d7d298afd47d6c35c1a01d096e2cd213d1eb866e1026a573cef19cc4fcfec",
    2019: "74230225ee71ca1168291e3a0a2dc03261fb1b865b18cdd8e51344be192f7af3",
    2020: "4901aaf1032e8fed9dc0151ea4aedce2ac1883a38f6b1aa56cf0a61e3cfb1b41",
    2021: "d5246212ad5daf7965a29efb6a93dd2407e2be76de5dcb1977026193325d0f2a",
    2022: "1b3e97f88f916b258437209d614ba11ddcd34a17448582b21fd5cf84ffad9484",
    2023: "d343e44aedd1c95688af7d9fe038bd0d445d6569f3e7efc092062fd1d40d3e5c",
    2024: "fd0a2b6bc16a2b8e54d45e854420467702bdefde92ef75a316be9364e2c2e832",
    2025: "8db919905fc3ac8b5c602547107e250b0d593be6d8a2dc6c4a17e62bdb0fad92",
}
BAT = dict(
    ab="b_ab", h="b_h", b2="b_d", b3="b_t", hr="b_hr", bb="b_w", hbp="b_hbp", sf="b_sf", pa="b_pa"
)
PITCH = dict(outs="p_ipouts", er="p_er")


def verify_archives(folder: Path, download: bool = False) -> None:
    """Check the snapshot before replay. Never silently adopt upstream corrections."""
    for year, expected in SHA256.items():
        path = folder / f"{year}.zip"
        if path.exists():
            data = path.read_bytes()
        elif download:
            with urlopen(URL.format(year=year), timeout=120) as response:
                data = response.read()
        else:
            raise FileNotFoundError(f"{path} missing. Use --download to fetch Retrosheet ZIPs.")
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"{year} archive changed. Revalidate the historical series.")
        if not path.exists():
            folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)


def records(archive: ZipFile, year: int, table: str):
    with archive.open(f"{year}{table}.csv") as raw, TextIOWrapper(raw, encoding="utf-8-sig") as src:
        for row in csv.DictReader(src):
            if row["gametype"] == "regular" and row.get("stattype", "value") == "value":
                yield row


def labels(game: dict, home: dict, away: dict) -> dict:
    """Return scoring data only. The numeric string '0' means an inning was played."""
    scheduled = int(game["innings"] or 9)
    played = max(i for i in range(1, 11) if home[f"inn{i}"] or away[f"inn{i}"])
    home_score, away_score = int(game["hruns"]), int(game["vruns"])

    def nine(row):
        return sum(int(row[f"inn{i}"] or 0) for i in range(1, 10))

    return {
        # Keep scheduled seven-inning games out even if they went to extras.
        "innings": min(scheduled, played),
        "extra": played == 10,
        "home_9": nine(home) if played == 10 else home_score,
        "away_9": nine(away) if played == 10 else away_score,
        "home_score": home_score,
        "away_score": away_score,
    }


def season(archive: ZipFile, year: int):
    """Read one year, then reveal every day's results after all its snapshots."""
    games = sorted(records(archive, year, "gameinfo"), key=lambda g: (g["date"], g["gid"]))
    rosters = {(r["gid"], r["team"]): r for r in records(archive, year, "teamstats")}
    hitters = defaultdict(list)
    pitchers = defaultdict(list)
    for row in records(archive, year, "batting"):
        hitters[row["gid"], row["team"]].append(row)
    for row in records(archive, year, "pitching"):
        pitchers[row["gid"], row["team"]].append(row)

    # A trade changes the club's relief workload, never a player's year-to-date stats.
    batting, pitching = defaultdict(Counter), defaultdict(Counter)
    relief = Counter()
    uncertain = set()

    def profile(gid, team, day):
        roster = rosters[gid, team]
        starter = roster["start_f1"]
        order = [roster[f"start_l{i}"] for i in range(1, 10)]
        if not starter or "" in order or len(set(order)) != 9:
            raise ValueError(f"Invalid starter or batting order {gid} {team}")
        prior = [(team, day - lag) for lag in (1, 2, 3)]
        return {
            "starter": {"id": starter, **{k: pitching[starter][k] for k in PITCH}},
            "lineup": [{"id": p, **{k: batting[p][k] for k in BAT}} for p in order],
            "pen_outs": None if uncertain.intersection(prior) else [relief[key] for key in prior],
        }

    for day_string, batch in groupby(games, lambda g: g["date"]):
        dt = date.fromisoformat(day_string)
        if dt.year != year:
            raise ValueError(f"Unexpected season for {day_string}")
        day = dt.toordinal()
        completed = []
        for g in batch:
            gid, home, away = g["gid"], g["hometeam"], g["visteam"]
            if g["suspend"]:
                # The box combines two dates. Do not allocate those stats to either
                # day, or treat either day's incomplete workload as a bullpen rest.
                resumed = date.fromisoformat(g["suspend"]).toordinal()
                for team in (home, away):
                    uncertain.update(((team, day), (team, resumed)))
                continue
            yield {
                "game_id": gid,
                "date": dt.isoformat(),
                **labels(g, rosters[gid, home], rosters[gid, away]),
                "home": profile(gid, home, day),
                "away": profile(gid, away, day),
            }
            completed.extend(((gid, home), (gid, away)))

        for gid, team in completed:
            key = (gid, team)
            if not hitters[key] or not pitchers[key]:
                raise ValueError(f"Incomplete box {gid} {team}")
            for r in hitters[key]:
                batting[r["id"]].update({k: int(r[c]) for k, c in BAT.items()})
            for r in pitchers[key]:
                pitching[r["id"]].update({k: int(r[c]) for k, c in PITCH.items()})
                if r["p_gs"] != "1":
                    relief[team, day] += int(r["p_ipouts"])


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path, help="Folder with 2018.zip through 2025.zip")
    cli.add_argument("--download", action="store_true", help="Fetch missing ZIP files")
    cli.add_argument("--out", type=Path, required=True, help="Player snapshot JSONL output")
    args = cli.parse_args()
    verify_archives(args.folder, args.download)
    args.out.parent.mkdir(exist_ok=True, parents=True)
    tmp = args.out.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as stream:
        for year in SHA256:
            with ZipFile(args.folder / f"{year}.zip") as archive:
                n = 0
                for snapshot in season(archive, year):
                    stream.write(json.dumps(snapshot, separators=(",", ":")) + "\n")
                    n += 1
                print(year, n)
    tmp.replace(args.out)
    print("sha256", hashlib.sha256(args.out.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
