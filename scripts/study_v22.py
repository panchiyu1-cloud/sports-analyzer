"""Frozen MLB low-total study plus an identically specified four-league comparison."""

import argparse
import json
from collections import defaultdict, deque
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import logit

from sports_analyzer.models import lowscore22 as model

if __package__:
    from . import study_v18 as tools
    from . import study_v20 as old
    from . import study_v21 as prior
else:
    import study_v18 as tools
    import study_v20 as old
    import study_v21 as prior

LEAGUES = ("MLB", "NPB", "CPBL", "KBO")
PERIODS = ("pooled", "2024", "2025", "2026")
THRESHOLDS = ("fixed", "relative")
SIDES = ("home", "away")


def fit(x, year):
    train = x[x.eligible20 & (x.year < year)]
    if year not in range(2024, 2028) or len(train) < 100 or train.year.max() != year - 1:
        raise ValueError("Incomplete training window")
    mat = np.array([model.features(r) for r in train.to_dict("records")])
    mu, sd = mat.mean(axis=0), mat.std(axis=0)
    if not np.isfinite(mat).all() or np.any(sd <= 0):
        raise ValueError("Unusable training data")
    z = np.column_stack([np.ones(len(mat)), np.clip((mat - mu) / sd, -4, 4)])
    base = np.array([model.poisson(v) for v in mat[:, 0]])
    beta = old.coefficients(z, train.y_low.to_numpy(float), logit(base))
    return dict(
        version=model.VERSION,
        year=year,
        through=year - 1,
        n=len(train),
        last=train.date.max(),
        features=list(model.FEATURES),
        mean=mu.tolist(),
        sd=sd.tolist(),
        beta=beta,
        ridge=old.RIDGE,
    )


def walk(data):
    x = prior.prepare(data)
    x["y_low"] = (x.home_score + x.away_score <= 8).astype(int)
    d, _ = old.walk(x)
    models = {y: fit(x, y) for y in range(2024, 2028)}
    forecasts = [
        model.predict(r, models[r["year"]]) if r["ready20"] else {} for r in d.to_dict("records")
    ]
    out = d.join(pd.DataFrame(forecasts, index=d.index).add_suffix("22"))
    out["C20"] = out.signal20 & (out.C == 1)
    out["ml_roi"] = out.y_win * out.ml_price - 1
    return out, list(models.values())


def gap(a, b, key):
    return tools.compare(a, key, b, min(len(a), len(b)) >= 10)


def summary(d):
    s = dict(
        n=len(d),
        wins=int(d.hit.sum()),
        ml_wins=int(d.y_win.sum()),
        loss1=int(d.y_loss1.sum()),
        one=int(d.y_one.sum()),
        draw=int(d.draw.sum()) if "draw" in d else 0,
    )
    if "roi" in d and len(d):
        s.update(
            roi=float(d.roi.mean()),
            ml_roi=float(d.ml_roi.mean()),
            away=int(d.side.eq("away").sum()),
            actual_low=int(d.y_low.sum()),
            price=float(d.price.mean()),
            dates=d.date.nunique(),
        )
    return s


def split(d, key):
    low = d[d[key].eq(True)]
    high = d[d[key].eq(False)]
    result = {"low": summary(low), "high": summary(high)}
    for side in SIDES:
        result["low_" + side] = summary(low[low.side == side])
        result["high_" + side] = summary(high[high.side == side])
    return result


def contrasts(d, mlb):
    masks = {"fixed": d.low22.eq(True)} if mlb else {k: d[k].eq(True) for k in THRESHOLDS}
    masks["venue"] = d.side == "away"
    result = {}
    keys = ["hit", "y_loss1"] + (["roi", "y_win", "y_one"] if mlb else [])
    for name, mask in masks.items():
        result[name] = {k.removeprefix("y_"): gap(d[mask], d[~mask], k) for k in keys}
    if mlb:
        for side in SIDES:
            z = d[d.side == side]
            result[side] = {
                k.removeprefix("y_"): gap(z[z.low22.eq(True)], z[z.low22.eq(False)], k)
                for k in keys
            }
    return result


def mlb_panel(d, primary):
    groups = {"A": d, "C": d[d.C == 1], "C20": d[d.C20.eq(True)]}
    result = {}
    for name, f in groups.items():
        panel = split(f, "low22")
        panel.update(all=summary(f), **{s: summary(f[f.side == s]) for s in SIDES})
        panel["bands"] = [
            summary(f[(f.total22 >= a) & (f.total22 < b)])
            for a, b in ((0, 7.5), (7.5, 8.5), (8.5, 9.5), (9.5, 25))
        ]
        panel["scores"] = old.evaluate(f, "y_low", ["prob22", "base22"], "base22")
        if primary:
            panel["gaps"] = contrasts(f, True)
        result[name] = panel
    return result


def prepare_leagues(frame):
    """Each year starts afresh. No game on the prediction date enters its features."""
    x = frame.copy()
    dates = pd.to_datetime(x.date, format="%Y-%m-%d", errors="raise")
    if not dates.dt.strftime("%Y-%m-%d").eq(x.date).all():
        raise ValueError("Non-canonical game dates")
    x["year"] = dates.dt.year
    scores = x[["home_score", "away_score"]]
    ml = x[["home_ml", "away_ml"]]
    if (
        x.duplicated(["league", "game_id"]).any()
        or x[["league", "game_id", "home", "away", "date"]].isna().any().any()
        or any(x[k].astype(str).str.strip().eq("").any() for k in ("game_id", "home", "away"))
        or (x.home == x.away).any()
        or not x.league.isin(LEAGUES).all()
        or not x.year.between(2024, 2026).all()
        or not (np.isfinite(scores) & scores.ge(0) & scores.mod(1).eq(0)).all().all()
        or not (ml.isna() | (np.isfinite(ml) & ml.gt(1))).all().all()
        or (ml.notna().sum(axis=1) == 1).any()
    ):
        raise ValueError("Invalid identity, paired prices or final scores")
    x = x.sort_values(["league", "date", "game_id"]).reset_index(drop=True)
    output = []
    for _, season in x.groupby(["league", "year"], sort=False):
        hist = defaultdict(lambda: deque(maxlen=20))
        total = n = 0
        for _, day in season.groupby("date", sort=False):
            rows = day.to_dict("records")
            for r in rows:
                h, a = hist[r["home"]], hist[r["away"]]
                rec = dict(
                    season_sum=total,
                    season_n=n,
                    total40=None,
                    form=None,
                    market=None,
                    fixed=None,
                    relative=None,
                )
                if len(h) == len(a) == 20:
                    runs = sum(v[0] for v in h) + sum(v[0] for v in a)
                    diff = sum(v[1] for v in h) - sum(v[1] for v in a)
                    rec.update(
                        total40=runs,
                        form="home" if diff < 0 else "away" if diff > 0 else None,
                        fixed=runs < 340,
                        relative=runs * n < 40 * total,
                    )
                    if r["home_ml"] > r["away_ml"]:
                        rec["market"] = "home"
                    elif r["away_ml"] > r["home_ml"]:
                        rec["market"] = "away"
                output.append(rec)
            for r in rows:
                runs = r["home_score"] + r["away_score"]
                margin = r["home_score"] - r["away_score"]
                hist[r["home"]].append((runs, margin))
                hist[r["away"]].append((runs, -margin))
                total += runs
                n += 1
    return x.join(pd.DataFrame(output, index=x.index))


def league_panel(x, method, pooled):
    d = x[x[method].notna()].copy()
    d["side"] = d[method]
    m = (d.home_score - d.away_score) * np.where(d.side == "home", 1, -1)
    d = d.assign(
        hit=m.ge(-1).astype(int),
        y_loss1=m.eq(-1).astype(int),
        y_win=m.gt(0).astype(int),
        y_one=m.abs().eq(1).astype(int),
        draw=m.eq(0).astype(int),
    )
    panel = {
        "all": summary(d),
        "raw": len(x),
        "ready": int(x.total40.notna().sum()),
        "priced": int(x.home_ml.notna().sum()),
    }
    panel.update({s: summary(d[d.side == s]) for s in SIDES})
    for k in THRESHOLDS:
        panel[k] = split(d, k)
    if pooled:
        panel["gaps"] = contrasts(d, False)
    return panel


def cross(x):
    data = {}
    family = []
    for league in LEAGUES:
        games = x[x.league == league]
        data[league] = {}
        for key in PERIODS:
            period = games if key == "pooled" else games[games.year == int(key)]
            methods = ["form"] if league == "MLB" else ["form", "market"]
            data[league][key] = {m: league_panel(period, m, key == "pooled") for m in methods}
        for k in ("fixed", "venue"):
            family.extend(data[league]["pooled"]["form"]["gaps"][k].values())
    ranked = sorted(family, key=lambda t: t["p"] if t["p"] is not None else 1)
    high = 0
    for i, item in enumerate(ranked):
        if item["p"] is not None:
            high = min(1, max(high, (len(ranked) - i) * item["p"]))
            item["holm"] = high
    return data


def study(data, leagues):
    games, models = walk(data)
    test = games[games.ready20 & ~games.repeat]
    eligible = prepare_leagues(leagues)
    panels = {
        k: mlb_panel(test if k == "pooled" else test[test.year == int(k)], k == "pooled")
        for k in PERIODS
    }
    result = dict(
        version=model.VERSION,
        mlb=panels,
        cross=cross(eligible),
        fits=[{k: m[k] for k in ("year", "n", "last")} for m in models],
    )
    return games, models, eligible, result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mlb", type=Path)
    cli.add_argument("leagues", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    x = pd.read_csv(args.mlb, float_precision="round_trip")
    leagues = pd.read_csv(args.leagues, dtype={"game_id": str}, float_precision="round_trip")
    games, models, rows, report = study(x, leagues)
    args.out.mkdir(exist_ok=True, parents=True)
    for name, d in (("games", games), ("league_games", rows)):
        d.to_csv(args.out / (name + ".csv"), index=False, encoding="utf-8-sig")
    for name, v in (("models", models), ("mlb22_model", models[-1]), ("mlb22_study", report)):
        (args.out / (name + ".json")).write_text(
            json.dumps(v, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
