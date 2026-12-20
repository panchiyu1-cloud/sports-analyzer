"""Join v1.4 closing lines to Retrosheet regular-season games, then check scores.

python scripts/match_odds_v15.py mlb_odds_2021_2025.csv.gz hist15 --out odds15/markets.csv

The second argument contains Retrosheet's 2021.zip ... 2025.zip CSV archives.
The information used here was obtained free of charge from and is copyrighted by
Retrosheet. Interested parties may contact Retrosheet at 20 Sunset Rd., Newark, DE 19711.
Closing quotes are historical proxies, not timestamped T-10 offers.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__:
    from .backtest_t10_v14 import SHA, select
    from .prepare_players_v15 import SHA256
else:
    from backtest_t10_v14 import SHA, select
    from prepare_players_v15 import SHA256

NAMES = {
    "Los Angeles Angels": "ANA",
    "Arizona Diamondbacks": "ARI",
    "Athletics Athletics": "ATH",
    "Atlanta Braves": "ATL",
    "Baltimore Orioles": "BAL",
    "Boston Red Sox": "BOS",
    "Chicago White Sox": "CHA",
    "Chicago Cubs": "CHN",
    "Cincinnati Reds": "CIN",
    "Cleveland Guardians": "CLE",
    "Colorado Rockies": "COL",
    "Detroit Tigers": "DET",
    "Houston Astros": "HOU",
    "Kansas City Royals": "KCA",
    "Los Angeles Dodgers": "LAN",
    "Miami Marlins": "MIA",
    "Milwaukee Brewers": "MIL",
    "Minnesota Twins": "MIN",
    "New York Yankees": "NYA",
    "New York Mets": "NYN",
    "Oakland Athletics": "OAK",
    "Philadelphia Phillies": "PHI",
    "Pittsburgh Pirates": "PIT",
    "San Diego Padres": "SDN",
    "Seattle Mariners": "SEA",
    "San Francisco Giants": "SFN",
    "St. Louis Cardinals": "SLN",
    "Tampa Bay Rays": "TBA",
    "Texas Rangers": "TEX",
    "Toronto Blue Jays": "TOR",
    "Washington Nationals": "WAS",
}
ET = ZoneInfo("America/New_York")


def retro_index(folder: Path):
    """Do not use pitchers, lineups, runs or inning totals as join keys."""
    index, outs, suspended, hashes = defaultdict(list), {}, set(), {}
    for year in range(2021, 2026):
        archive = folder / f"{year}.zip"
        hashes[year] = hashlib.sha256(archive.read_bytes()).hexdigest()
        if hashes[year] != SHA256[year]:
            raise ValueError(f"{year} archive changed. Revalidate the historical series.")
        with zipfile.ZipFile(archive) as source:
            with source.open(f"{year}gameinfo.csv") as data:
                for row in csv.DictReader(io.TextIOWrapper(data, encoding="utf-8-sig")):
                    home, away = row["hometeam"], row["visteam"]
                    index[row["date"], home, away].append(row)
                    if row["suspend"]:
                        # Some odds feeds move the original game to the resumption day.
                        for d in (row["date"], row["suspend"]):
                            suspended.add((d, home, away))
                            suspended.add((d, away, home))
            with source.open(f"{year}teamstats.csv") as data:
                for row in csv.DictReader(io.TextIOWrapper(data, encoding="utf-8-sig")):
                    k = (row["gid"], row["vishome"])
                    if k in outs:
                        raise ValueError(f"Repeated team statistics {k}")
                    outs[k] = int(row["p_ipouts"])
    return index, outs, suspended, hashes


def market_row(r, q, tests, game):
    """Target is fixed by the close G zone alone. Neutral games have no wager."""
    fav = "home" if q["home"] else "away"
    dog = "away" if q["home"] else "home"
    hs, vs = int(game["hruns"]), int(game["vruns"])
    margin = (hs - vs) * (1 if q["home"] else -1)
    zone = q["zone"]
    target = side = price = fair = hit = roi = None
    if zone == "FAV":
        target, side, price, fair, hit = "ml", fav, q["ml"], q["p"], int(margin > 0)
    elif zone == "DOG":
        target, side, price, fair, hit = "rl", dog, q["rl"], 1 - q["c"], int(margin <= 1)
    if hit is not None:
        roi = hit * price - 1
    return dict(
        game_id=game["gid"],
        date=r["date"],
        start_utc=r["start_utc"],
        home=game["hometeam"],
        away=game["visteam"],
        home_score=hs,
        away_score=vs,
        book=r["book"],
        g=q["g"],
        p=q["p"],
        c=q["c"],
        fav=fav,
        zone=zone,
        target=target,
        side=side,
        price=price,
        fair=fair,
        hit=hit,
        roi=roi,
        strong=int(tests["strong"]),
        dual=None if tests["dual"] is None else int(tests["dual"]),
        stable=None if tests["stable"] is None else int(tests["stable"]),
    )


def match(archive: Path, folder: Path):
    lines = []
    baseline = select(archive, selected_rows=lines)
    index, outs, suspended, hashes = retro_index(folder)
    counts = Counter((r["date"], r["home"], r["away"]) for r, _, _ in lines)
    skipped, markets, seen = Counter(), [], set()
    for (r, q, tests), (_, _, _, outcomes) in zip(lines, baseline, strict=True):
        if r["game_type"] != "R":
            skipped["postseason"] += 1
            continue
        start = datetime.fromisoformat(r["start_utc"])
        if not start.tzinfo or start.astimezone(ET).date().isoformat() != r["date"]:
            skipped["date_mismatch"] += 1
            continue
        d = r["date"].replace("-", "")
        home, away = NAMES[r["home"]], NAMES[r["away"]]
        key = (d, home, away)
        games = index.get(key, [])
        if key in suspended:
            skipped["suspension_or_resumption_day"] += 1
            continue
        if (
            counts[r["date"], r["home"], r["away"]] != 1
            or len(games) > 1
            or any(g["number"] != "0" for g in games)
            or index.get((d, away, home))
        ):
            skipped["doubleheader_or_ambiguous"] += 1
            continue
        if not games:
            skipped["no_matching_game"] += 1
            continue
        game = games[0]
        gid = game["gid"]
        if game["gametype"] != "regular" or game["forfeit"] or game["htbf"]:
            skipped["nonstandard_game"] += 1
            continue
        # Outcome audit follows the unique schedule match. Never search by final score.
        hs, vs = int(game["hruns"]), int(game["vruns"])
        if (hs, vs) != (int(r["home_score"]), int(r["away_score"])) or hs == vs:
            skipped["score_mismatch_or_tie"] += 1
            continue
        if (
            game["innings"] != "9"
            or outs[gid, "h"] < 27
            or outs[gid, "v"] < (24 if hs > vs else 27)
        ):
            skipped["short_game"] += 1
            continue
        if gid in seen:
            raise ValueError(f"Non-unique game {gid}")
        seen.add(gid)
        m = market_row(r, q, tests, game)
        if m["target"] and outcomes[m["target"]][:3] != (m["hit"], m["fair"], m["roi"]):
            raise ValueError(f"v1.4 price, settlement or fair probability mismatch for {gid}")
        markets.append(m)
    if sum(skipped.values()) + len(markets) != len(baseline) or not markets:
        raise ValueError("Record accounting failed")
    audit = dict(
        odds_sha256=SHA,
        retrosheet_sha256=hashes,
        selected_v14=len(baseline),
        excluded=skipped,
        matched=len(markets),
        by_zone=Counter(r["zone"] for r in markets),
        by_year=Counter(r["date"][:4] for r in markets),
        by_book=Counter(r["book"] for r in markets),
    )
    return markets, audit


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("retrosheet", type=Path)
    p.add_argument("--out", type=Path, default=Path("markets.csv"))
    args = p.parse_args()
    markets, audit = match(args.archive, args.retrosheet)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(markets[0]))
        writer.writeheader()
        writer.writerows(markets)
    report = json.dumps(audit, indent=2)
    args.out.with_suffix(".audit.json").write_text(report + "\n", encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
