"""Describe +1.5 coverage by pregame form and venue on the frozen v2.4 replay."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from sports_analyzer.models.innings23 import LEAGUES

if __package__:
    from . import study_v23 as prior
else:
    import study_v23 as prior

YEARS = (2025, 2026)
BANDS = {"all": "全體", "low": "低於 8.5", "high": "至少 8.5"}
SIDES = {"away": "客場", "home": "主場"}


def prepare(df):
    """Take only pregame estimates, signed final margins and identifiers, never prices."""
    cols = [
        "league",
        "game_id",
        "date",
        "year",
        "side",
        "mu_home",
        "mu_away",
        "margin",
        "both_cover",
    ]
    if not set(cols).issubset(df.columns) or df.empty:
        raise ValueError("Missing v2.4 replay rows or columns")
    d = df[cols].copy()
    if (
        d.isna().any().any()
        or d.duplicated(["league", "game_id"]).any()
        or not d.side.isin(SIDES).all()
        or not d.league.isin(LEAGUES).all()
        or not d.year.isin(YEARS).all()
        or not pd.to_datetime(d.date, format="%Y-%m-%d").dt.year.eq(d.year).all()
        or not np.isfinite(d[["margin", "mu_home", "mu_away", "both_cover"]]).all().all()
        or not d.margin.mod(1).eq(0).all()
        or (d.league.eq("MLB") & d.margin.eq(0)).any()
        or not d.both_cover.between(0, 1).all()
        or not d[["mu_home", "mu_away"]].gt(0).all().all()
    ):
        raise ValueError("Invalid game, season, margin or pregame estimate")
    d["low"] = d.mu_away + d.mu_home < 8.5
    d["hit"] = (d.margin >= -1).astype(int)
    for k, values in {
        "y_cover": d.hit,
        "y_win": d.margin > 0,
        "y_loss1": d.margin == -1,
        "y_one": d.margin.abs() == 1,
    }.items():
        if k in df and (df[k].isna().any() or not df[k].eq(values).all()):
            raise ValueError("Inconsistent signed final margin")
    return d


def summarize(d):
    return {
        "n": len(d),
        "hit": int(d.hit.sum()),
        "win": int((d.margin > 0).sum()),
        "draw": int((d.margin == 0).sum()),
        "loss1": int((d.margin == -1).sum()),
        "pred": float(d.both_cover.mean()) if len(d) else None,
        "one": int((d.margin.abs() == 1).sum()),
    }


def report(df):
    """Holm adjustment covers four pooled tests. Smaller slices are descriptive only."""
    d = prepare(df)
    out = {}
    for league in LEAGUES:
        games = d[d.league == league]
        out[league] = {}
        for year in ("all", *YEARS):
            sub = games if year == "all" else games[games.year == year]
            panel = {}
            for name, part in (("all", sub), ("low", sub[sub.low]), ("high", sub[~sub.low])):
                away, home = (part[part.side == side] for side in SIDES)
                panel[name] = {
                    "away": summarize(away),
                    "home": summarize(home),
                    "delta": prior.compare(away, "hit", home),
                }
            out[league][str(year)] = panel
    prior.holm([out[league]["all"]["all"]["delta"] for league in LEAGUES])
    return out


def export(data, destination):
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "cross.json").write_text(
        json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    rows = []
    for league, seasons in data.items():
        for year, panel in seasons.items():
            for band, both in panel.items():
                gap = both["delta"]
                lo, hi = gap["ci"] or [None, None]
                for side, place in SIDES.items():
                    d = both[side]
                    rows.append(
                        {
                            "聯盟": league,
                            "球季": "2025–26" if year == "all" else year,
                            "賽前預估總分": BANDS[band],
                            "近況弱方": place,
                            "場數": d["n"],
                            "贏球": d["win"],
                            "和局": d["draw"],
                            "恰輸一分": d["loss1"],
                            "任一方贏一分": d["one"],
                            "受讓涵蓋場數": d["hit"],
                            "涵蓋率": d["hit"] / d["n"] if d["n"] else None,
                            "v2.4 平均預估": d["pred"],
                            "客場減主場涵蓋率": gap["value"],
                            "95% 下限": lo,
                            "95% 上限": hi,
                            "雙尾 p": gap["p"],
                            "四聯盟 Holm 校正 p": gap["holm"],
                        }
                    )
    pd.DataFrame(rows).to_csv(
        destination / "四聯盟主客場涵蓋.csv", encoding="utf-8-sig", index=False, float_format="%.9f"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="v2.4 out/cross.csv")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    df = pd.read_csv(args.source, dtype={"game_id": str}, float_precision="round_trip")
    if df.league.value_counts().to_dict() != {"MLB": 4240, "NPB": 1469, "CPBL": 591, "KBO": 1234}:
        raise ValueError("Expected all 7,534 v2.4 evaluation games")
    export(report(df), args.destination)


if __name__ == "__main__":
    main()
