"""Reproducible walk-forward training and historical odds replay.

PYTHONPATH=src python scripts/backtest_v15.py players.jsonl markets.csv --out data/raw/v15 --publish data
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from sports_analyzer.models.baseball15 import DRAWS, VERSION, design, signals, simulate, team

if __package__:
    from .study_v15 import evaluate
else:
    from study_v15 import evaluate


def fit(games: list[dict], through: int) -> dict:
    x, y, extra = [], [], np.zeros(4)
    for game in games:
        if game["year"] > through:
            continue
        h, a = game["home"], game["away"]
        x.extend([design(h, a, True), design(a, h, False)])
        y.extend([game["home_9"], game["away_9"]])
        if game["extra"]:
            d = game["home_score"] - game["away_score"]
            if d:
                extra[0 if d > 1 else 1 if d == 1 else 2 if d == -1 else 3] += 1
    if len(x) < 100 or min(extra) < 1:
        raise ValueError("Insufficient training history")
    xx, yy = np.array(x), np.array(y, dtype=float)

    # Poisson mean model with a log link, followed by NB2 method-of-moments
    # dispersion. Only pre-cutoff seasons enter either calculation.
    def loss(b):
        eta = xx @ b
        m = np.exp(eta)
        return float((m - yy * eta).mean()), xx.T @ (m - yy) / len(m)

    result = minimize(loss, np.zeros(xx.shape[1]), jac=True, method="BFGS", tol=1e-7)
    if not result.success:
        raise RuntimeError(result.message)
    mu = np.exp(xx @ result.x)
    alpha = np.sum((yy - mu) ** 2 - mu) / np.sum(mu**2)
    return dict(
        version=VERSION,
        through=through,
        n=len(x) // 2,
        beta=result.x.round(10).tolist(),
        size=round(float(1 / max(0.01, alpha)), 10),
        extra=(extra / extra.sum()).tolist(),
        extra_n=int(extra.sum()),
    )


def build(players: Path, markets: Path) -> tuple[dict, pd.DataFrame, list[dict], dict]:
    complete, rejected, by_id = [], {}, {}
    with players.open(encoding="utf8") as src:
        for line in src:
            g = json.loads(line)
            gid = g["game_id"]
            if gid in by_id or gid in rejected:
                raise ValueError("Duplicate game " + gid)
            try:
                if g["innings"] != 9:
                    raise ValueError("非九局")
                g["home"], g["away"] = team(g["home"]), team(g["away"])
            except ValueError as exc:
                rejected[gid] = str(exc)
                continue
            g["year"] = int(g["date"][:4])
            complete.append(g)
            by_id[gid] = g
    models = {yr: fit(complete, yr) for yr in (2020, 2021, 2022, 2023)}
    audit = json.loads(markets.with_suffix(".audit.json").read_text(encoding="utf8"))
    rows, losses = [], []
    with markets.open(encoding="utf-8-sig", newline="") as src:
        quotes = list(csv.DictReader(src))
    if len(quotes) != audit["matched"]:
        raise ValueError("Market audit mismatch")
    for m in quotes:
        if m["zone"] not in ("FAV", "DOG"):
            continue
        gid = m["game_id"]
        if gid in rejected:
            losses.append(dict(game_id=gid, date=m["date"], reason=rejected[gid]))
            continue
        g = by_id[gid]
        if m["date"] != g["date"] or any(int(m[k]) != g[k] for k in ("home_score", "away_score")):
            raise ValueError("Wrong matchup " + gid)
        params = models[min(2023, g["year"] - 1)]
        result = simulate(g["home"], g["away"], params)
        flags = signals(result, m["side"], m["zone"], float(m["fair"]))
        row = {**m, "hit": int(m["hit"]), **flags, "trained_through": params["through"]}
        for key in ("home", "away"):
            for stat in ("era", "outs", "ops", "pen", "runs", "starter"):
                row[key + "_" + stat] = result[key][stat]
        rows.append(row)
    df = pd.DataFrame(rows)
    result = evaluate(df)
    result["meta"] = dict(
        raw_n=audit["selected_v14"],
        matched_n=len(quotes),
        eligible_n=len(rows),
        missing_n=len(losses),
        direction_n=len(rows) + len(losses),
        market_exclusions=audit["excluded"],
        skip=dict(Counter(r["reason"] for r in losses)),
        draws=DRAWS,
        version=VERSION,
        through=2023,
        input_hash=hashlib.sha256(players.read_bytes()).hexdigest(),
        markets_hash=hashlib.sha256(markets.read_bytes()).hexdigest(),
        numpy=np.__version__,
    )
    return result, df, losses, models


def save(path: Path, obj):
    path.write_text(
        json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=1) + "\n", encoding="utf8"
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("players", type=Path)
    cli.add_argument("markets", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--publish", type=Path)
    a = cli.parse_args()
    study, df, skipped, models = build(a.players, a.markets)
    a.out.mkdir(exist_ok=True, parents=True)
    save(a.out / "models.json", models)
    save(a.out / "study.json", study)
    df.to_csv(a.out / "scored.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(skipped).to_csv(a.out / "excluded.csv", index=False, encoding="utf-8-sig")
    pd.json_normalize(study["rows"]).to_csv(
        a.out / "comparisons.csv", index=False, encoding="utf-8-sig"
    )
    if a.publish:
        save(a.publish / "mlb15.json", study)
        save(a.publish / "mlb15_model.json", models[2023])
    print(study["meta"], study["calibration"])


if __name__ == "__main__":
    main()
