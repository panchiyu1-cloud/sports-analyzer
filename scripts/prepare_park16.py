"""Build prior-three-season MLB run environments for T-10 v1.6.

python scripts/prepare_park16.py PATH_TO_RETROSHEET_ZIPS --out data/mlb16_parks.json
https://www.retrosheet.org/downloads/csvdownloads.html
The information used here was obtained free of charge from and is copyrighted by
Retrosheet. Interested parties may contact Retrosheet at 20 Sunset Rd., Newark, DE 19711.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

if __package__:
    from .prepare_players_v15 import SHA256, records
else:
    from prepare_players_v15 import SHA256, records

# MLB team ID and venue ID from https://statsapi.mlb.com/api/v1/teams?sportId=1
# paired with the Retrosheet home team and site. Match both IDs at capture time.
# As in the frozen replay, the move from OAK to ATH begins a new team history.
PARKS = """
108 1 ANA ANA01
109 15 ARI PHO01
110 2 BAL BAL12
111 3 BOS BOS07
112 17 CHN CHI11
113 2602 CIN CIN09
114 5 CLE CLE08
115 19 COL DEN02
116 2394 DET DET05
117 2392 HOU HOU03
118 7 KCA KAN06
119 22 LAN LOS03
120 3309 WAS WAS11
121 3289 NYN NYC20
133 2529 ATH SAC01
134 31 PIT PIT08
135 2680 SDN SAN02
136 680 SEA SEA03
137 2395 SFN SFO03
138 2889 SLN STL10
139 12 TBA STP01
139 2523 TBA TAM02
140 5325 TEX ARL03
141 14 TOR TOR02
142 3312 MIN MIN04
143 2681 PHI PHI13
144 4705 ATL ATL03
145 4 CHA CHI12
146 4169 MIA MIA02
147 3313 NYA NYC21
158 32 MIL MIL06
""".strip()
ARCHIVES = {
    **{y: SHA256[y] for y in range(2022, 2026)},
    2026: "6d63c69145d9bb09c61299c18c2db3b14d8bb9cf8ff57350c81729ff24d68ed5",
}


def season(folder: Path, year: int):
    path = folder / f"{year}.zip"
    if hashlib.sha256(path.read_bytes()).hexdigest() != ARCHIVES[year]:
        raise ValueError(f"Revalidate changed Retrosheet archive for {year}")
    games = []
    with ZipFile(path) as archive:
        outs = defaultdict(list)
        for row in records(archive, year, "teamstats"):
            outs[row["gid"]].append(int(row["p_ipouts"]))
        for row in records(archive, year, "gameinfo"):
            if row["suspend"] or row["forfeit"] or row["htbf"] or int(row["innings"] or 9) != 9:
                continue
            a, b = outs[row["gid"]]
            if max(a, b) < 27 or min(a, b) < 24:
                continue
            runs = int(row["hruns"]) + int(row["vruns"])
            games.append((row["hometeam"], row["visteam"], row["site"], runs, (a + b) / 54))
    rate = sum(g[3] for g in games) / sum(g[4] for g in games)
    return [(h, a, park, r / rate, exposure) for h, a, park, r, exposure in games]


def build(folder: Path) -> dict:
    history = {year: season(folder, year) for year in ARCHIVES}
    output = {"source": "Retrosheet", "sha256": ARCHIVES, "seasons": {}}

    def strength(sample):
        return (81 + sum(g[3] for g in sample)) / (81 + sum(g[4] for g in sample))

    for year in range(min(history) + 3, max(history) + 2):
        games = [g for y in range(year - 3, year) for g in history[y]]
        parks = output["seasons"][year] = {}
        for line in PARKS.splitlines():
            team, venue, code, site = line.split()
            home = [g for g in games if g[0] == code and g[2] == site]
            road = [g for g in games if g[1] == code and g[2] != site]
            if min(len(home), len(road)) >= 60:
                parks[f"{team}/{venue}"] = {
                    "site": site,
                    "home_n": len(home),
                    "road_n": len(road),
                    "factor": strength(home) / strength(road),
                }
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.write_text(json.dumps(build(args.folder), indent=2) + "\n", encoding="utf8")
