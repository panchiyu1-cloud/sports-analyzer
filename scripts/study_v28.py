"""Frozen MLB paired-price replay. PYTHONPATH=src python scripts/study_v28.py inputs.csv out"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import logit
from scipy.stats import t

from sports_analyzer.models import attack28 as m

if __package__:
    from . import study_v20 as v20
else:
    import study_v20 as v20

RECENT = ("obp28", "slg28")
CONTEXT = ("park_factor", "wind_in_rate", "opp_meltdown", "opp_early")
MODELS = {
    "base": m.BASE,
    "attack": m.ATTACK,
    "recent": m.ATTACK + RECENT,
    "h2h": m.ATTACK + ("duel",),
    "full": m.ATTACK + RECENT + ("duel",) + CONTEXT,
}
PERIODS = ("recent", "2024", "2025", "2026", "joint")


def prepare(frame):
    x = frame.copy()
    x["year"] = pd.to_datetime(x.date, format="%Y-%m-%d").dt.year
    if (
        x.game_id.isna().any()
        or not x.game_id.is_unique
        or not x.year.between(2021, 2026).all()
        or not x.side.isin(["home", "away"]).all()
        or x.home.eq(x.away).any()
        or not x[["home_split_n", "away_split_n"]].isin(range(10)).all().all()
        or not np.isfinite(x[["price", "ml_price", "home_score", "away_score", *RECENT, "duel"]])
        .all()
        .all()
        or not (x[["price", "ml_price"]] > 1).all().all()
        or not x[["home_score", "away_score"]].isin(range(100)).all().all()
        or x.home_score.eq(x.away_score).any()
        or not x.loc[x.year >= 2025, ["s20", "s24"]].isin([True, False]).all().all()
    ):
        raise ValueError("Invalid archive")
    x = x[(x.home_split_n >= 7) & (x.away_split_n >= 7)].copy()
    x["home_flag"] = (x.side == "home").astype(int)
    for k, v in pd.DataFrame([m.inputs(r) for r in x.to_dict("records")], index=x.index).items():
        x[k] = v
    margin = (x.home_score - x.away_score) * (2 * x.home_flag - 1)
    x["win"] = (margin > 0).astype(int)
    x["loss1"] = (margin == -1).astype(int)
    x["hit"] = x.win + x.loss1
    x["mlNet"] = x.win * x.ml_price - 1
    x["rlNet"] = x.hit * x.price - 1
    x["core"] = (x.c_low == 1) & (x.side == "away")
    x["both"] = (x.c_low == 1) & x.s20.eq(True) & x.s24.eq(True)
    x["strong"] = (x.obp > 0) & (x.slg > 0) & (x.split > 0)
    return x.sort_values(["date", "game_id"]).reset_index(drop=True)


def fit(x, year, keys):
    earlier = x[x.year < year].dropna(subset=list(keys))
    if year not in range(2024, 2028) or earlier.year.max() != year - 1 or v20.RIDGE != 100:
        raise ValueError("Incompatible fit period")
    result = dict(version=m.VERSION, year=year, through=year - 1, last=earlier.date.max())
    for target in ["win", "conditional"]:
        d = earlier if target == "win" else earlier[earlier.win == 0]
        if len(d) < 100:
            raise ValueError("Insufficient prior seasons")
        mat = d[list(keys)].to_numpy(float)
        mu, sd = mat.mean(axis=0), mat.std(axis=0)
        if not np.isfinite(mat).all() or min(sd) <= 0:
            raise ValueError("Missing or constant feature")
        z = np.column_stack([np.ones(len(d)), np.clip((mat - mu) / sd, -4, 4)])
        y, anchor = (d.win, 1 - d.favorite) if target == "win" else (d.loss1, d.loss_share)
        beta = v20.coefficients(z, y.to_numpy(), logit(anchor.to_numpy()))
        result[target] = dict(
            n=len(d), features=list(keys), mean=mu.tolist(), sd=sd.tolist(), beta=beta
        )
    return result


def replay(x):
    fits = {}
    records = []
    for year in range(2024, 2028):
        fits[str(year)] = {k: fit(x, year, v) for k, v in MODELS.items()}
        for r in x.loc[x.year == year].to_dict("records"):
            r.update(marketWin=1 - r["favorite"], marketCover=r["fair"])
            for name, keys in MODELS.items():
                if any(pd.isna(r[k]) for k in keys):
                    continue
                model = fits[str(year)][name]
                pred = m.predict(r, model, year) if name == "attack" else m.heads(r, model)
                r[name + "Win"], r[name + "Cover"] = pred["win"], pred["cover"]
                decision = m.choose(pred, r["ml_price"], r["price"])
                r[name + "Choice"] = decision["choice"]
                if name == "attack":
                    r.update(**decision, one=pred["loss1"], two=pred["loss2"])
            records.append(r)
    return fits, pd.DataFrame(records)


def interval(d, values):
    """Clustered t interval for the game-weighted mean. No independent-bet assumptions within a day."""
    z = pd.Series(values, index=d.index, dtype=float)
    g = (z - z.mean()).groupby(d.date).sum()
    if len(z) < 30 or len(g) < 20:
        return None, None
    se = np.sqrt(g.pow(2).sum() * len(g) / (len(g) - 1)) / len(z)
    if not se > 0:
        return None, None
    delta = t.ppf(0.975, len(g) - 1) * se
    return [float(z.mean() - delta), float(z.mean() + delta)], float(
        2 * t.sf(abs(z.mean()) / se, len(g) - 1)
    )


def pair(d):
    if d.empty:
        return {"n": 0}
    diff = d.mlNet - d.rlNet
    ci, p = interval(d, diff)
    return dict(
        n=len(d),
        days=d.date.nunique(),
        win=int(d.win.sum()),
        hit=int(d.hit.sum()),
        loss1=int(d.loss1.sum()),
        ml=float(d.mlNet.mean()),
        rl=float(d.rlNet.mean()),
        mlNet=float(d.mlNet.sum()),
        rlNet=float(d.rlNet.sum()),
        gap=float(diff.mean()),
        ci=ci,
        p=p,
        mlCI=interval(d, d.mlNet)[0],
        rlCI=interval(d, d.rlNet)[0],
        predWin=float(d.attackWin.mean()) if "attackWin" in d else None,
        predCover=float(d.attackCover.mean()) if "attackCover" in d else None,
    )


def policy(d, name="attack"):
    choices = d[name + "Choice"]
    x = d[choices.isin(["ml", "rl"])]
    a = x[name + "Choice"].eq("ml")
    z = x.mlNet.where(a, x.rlNet)
    return dict(
        n=len(x),
        ml=int(a.sum()),
        rl=int((~a).sum()),
        skipped=len(d) - len(x),
        wins=int(x.win.where(a, x.hit).sum()),
        net=float(z.sum()),
        roi=float(z.mean()) if len(x) else None,
        perGame=float(z.sum() / len(d)) if len(d) else None,
        ci=interval(x, z)[0],
        same=pair(x),
        vsML=interval(x, z - x.mlNet)[0],
        vsRL=interval(x, z - x.rlNet)[0],
    )


def assess(d, models):
    out = {}
    for name in models:
        row = {}
        for key, y in (("Win", d.win), ("Cover", d.hit)):
            z = (d[name + key] - y) ** 2
            diff = z - (d["base" + key] - y) ** 2
            row[key] = float(z.mean())
            row[key + "CI"] = interval(d, diff)[0]
        if name != "market":
            row["policy"] = policy(d, name)
        out[name] = row
    return out


def period(x, key):
    d = x if key == "recent" else x[x.year >= 2025] if key == "joint" else x[x.year == int(key)]
    c = d.c.eq(1)
    other = c & d.side.eq("away") & ~d.core
    groups = {
        "A": d,
        "C": d[c],
        "low": d[d.core],
        "other": d[other],
        "strong": d[d.strong],
        "rest": d[~d.strong],
        "cStrong": d[c & d.strong],
        "cRest": d[c & ~d.strong],
        "lowStrong": d[d.core & d.strong],
        "lowRest": d[d.core & ~d.strong],
    }
    if key not in ("2024", "recent"):
        groups.update(both=d[d.both], awayBoth=d[d.both & d.core])
    for name in ("ml", "rl", "pass"):
        groups[name] = d[d.choice == name]
    small = d.dropna(subset=["fullWin"])
    return dict(
        groups={k: pair(v) for k, v in groups.items()},
        policies={
            k: policy(v) for k, v in groups.items() if k in ("A", "C", "low", "other", "both")
        },
        scores=assess(d, ["market", "base", "attack", "recent", "h2h"]),
        extended=dict(n=len(small), scores=assess(small, ["base", "attack", "full"])),
    )


def matrix(x):
    """Post-hoc cross checks, including warmup years. No fitted predictions here."""
    selectors = {"early": x.year < 2024, "recent": x.year >= 2024, "all": x.year > 2020}
    selectors.update({str(y): x.year.eq(y) for y in range(2021, 2027)})
    out = {}
    for label, mask in selectors.items():
        d = x[mask & x.c.eq(1)]
        buckets = {
            "low": d.core,
            "high": d.side.eq("away") & ~d.core,
            "home": d.side.eq("home"),
            "c": d.c.eq(1),
        }
        out[label] = {
            key + suffix: pair(d[keep & cond])
            for key, keep in buckets.items()
            for suffix, cond in (("Strong", d.strong), ("Rest", ~d.strong))
        }
    return out


def run(path, out):
    df = pd.read_csv(path, float_precision="round_trip")
    x = prepare(df)
    fits, d = replay(x)
    summary = dict(
        raw=len(df),
        eligible=len(x),
        test=len(d),
        matrix=matrix(x),
        periods={k: period(d, k) for k in PERIODS},
    )
    z = summary["periods"]["recent"]["groups"]
    a, b = sorted([z[k] for k in ("ml", "rl")], key=lambda r: r.get("p") or 1)
    a["holm"] = min(1, 2 * a["p"]) if a.get("p") is not None else None
    b["holm"] = max(a["holm"] or 0, b["p"]) if b.get("p") is not None else None
    out.mkdir(parents=True, exist_ok=True)
    for k, v in (("fits", fits), ("t28_model", fits["2027"]["attack"]), ("summary", summary)):
        (out / (k + ".json")).write_text(
            json.dumps(v, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf8"
        )
    cols = "game_id date home away side book source21 ml_price price c core strong attackWin one attackCover two evML evRL choice home_score away_score win loss1 hit mlNet rlNet".split()
    for k in ("market", "base", "recent", "h2h", "full"):
        cols.extend([k + "Win", k + "Cover"])
        if k != "market":
            cols.append(k + "Choice")
    d[cols].to_csv(out / "逐場比較.csv", encoding="utf-8-sig", index=False)
    rows = [
        dict(period=p, group=k, **row)
        for p, scope in summary["periods"].items()
        for k, row in scope["groups"].items()
    ]
    pd.DataFrame(rows).to_csv(out / "分組績效.csv", encoding="utf-8-sig", index=False)
    comparison = [
        dict(period=p, group=k, **row)
        for p, scope in summary["matrix"].items()
        for k, row in scope.items()
    ]
    pd.DataFrame(comparison).drop(columns=["predWin", "predCover"]).to_csv(
        out / "打線跨季.csv", encoding="utf-8-sig", index=False
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    result = run(args.path, args.out)
    print(result["eligible"], result["test"])
