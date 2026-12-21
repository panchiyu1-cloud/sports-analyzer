"""Pitching changes and prior-season home/away calibration. No current game events at inference."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit, logit

from sports_analyzer.models import dynamic24 as model
from sports_analyzer.models import innings23 as old

if __package__:
    from . import study_v23 as prior
else:
    import study_v23 as prior

YEARS = (2024, 2025, 2026, 2027)
METHODS = ("base", "cal", "dyn", "both")
VARS = ("win", "draw", "win1", "loss1", "one", "cover")


def read(path):
    return pd.read_csv(path, dtype={"game_id": str}, float_precision="round_trip")


def training(folder):
    lines = read(folder / "innings.csv")
    prior.read_lines(lines)
    blocks = []
    for league in old.LEAGUES:
        d = read(folder / (league + ".csv"))
        key = ["game_id", "batting"]
        cols = key + ["inning"]
        nums = d[["inning", "runs", "pa", "sp_pa", "sp_runs", "rp_count"]]
        if (
            d.duplicated(cols).any()
            or not d.batting.isin(model.ROLES).all()
            or not (np.isfinite(nums) & (nums >= 0) & nums.mod(1).eq(0)).all().all()
            or (d.sp_pa > d.pa).any()
            or (d.sp_runs > d.runs).any()
        ):
            raise ValueError("Inconsistent official scores")
        cut = lines[lines.league == league]
        check = pd.concat(
            [
                cut[["game_id", "date"]].assign(batting=t, runs=cut[t].str.split()).explode("runs")
                for t in model.ROLES
            ]
        )
        check["inning"] = check.groupby(key).cumcount() + 1
        check["runs"] = check.runs.astype(int)
        z = d.merge(check, on=cols + ["runs"], how="inner", validate="one_to_one")
        if len(z) != len(d) or len(z) != len(check):
            raise ValueError("Incomplete PA archive " + league)
        z = z.sort_values(cols).reset_index(drop=True)
        z["league"] = league
        z["year"] = z.date.str[:4].astype(int)
        z["replaced"] = (z.rp_count > 0) | (z.sp_pa < z.pa)
        g = z.groupby(key)
        z["bf"] = g.sp_pa.cumsum() - z.sp_pa
        z["before"] = g.runs.cumsum() - z.runs
        z["active"] = ~g.replaced.shift(fill_value=False)
        if ((~z.active) & (z.sp_pa > 0)).any():
            raise ValueError("Starter returned " + league)
        blocks.append(z)
    return pd.concat(blocks, ignore_index=True)


def fit(frame, league, year):
    history = frame[(frame.league == league) & (frame.year < year)]
    if set(history.year) != set(range(2023, year)):
        raise ValueError("No complete earlier seasons")
    # Uncensored halves, never use a truncated home ninth as a full inning.
    z = history[(history.inning <= 8) | ((history.inning == 9) & (history.batting == "away"))]
    active = z[z.active]
    counts = np.zeros((9, 4, 3, 3))
    np.add.at(
        counts,
        (
            active.inning - 1,
            np.minimum(active.bf // 9, 3),
            np.minimum(active.before // 2, 2),
            np.where(active.sp_pa == 0, 0, np.where(active.replaced, 1, 2)),
        ),
        1,
    )
    pooled = counts.sum((1, 2))
    if (pooled.sum(1) == 0).any():
        raise ValueError("Missing inning")
    pooled = pooled / pooled.sum(1, keepdims=True)
    hazard = counts + 30 * pooled[:, None, None, :]
    hazard /= hazard.sum(axis=-1, keepdims=True)
    # Approximate the order by the first PA of the half. Pool sparse late turns.
    turn = np.minimum(z.bf.to_numpy() // 9, 2)
    late = (z.inning.to_numpy() >= 7).astype(int)
    runs = np.r_[
        np.bincount(turn, z.sp_runs, minlength=3),
        np.bincount(late, z.runs - z.sp_runs, minlength=2),
    ]
    pas = np.r_[
        np.bincount(turn, z.sp_pa, minlength=3), np.bincount(late, z.pa - z.sp_pa, minlength=2)
    ]
    avg = runs.sum() / pas.sum()
    rates = np.clip(((runs + 500 * avg) / (pas + 500)) / avg, 0.5, 1.75)
    w = np.where(z.sp_pa == 0, 0, np.where(z.replaced, 0.5, 1))
    norm = (
        pd.Series(w * rates[turn] + (1 - w) * rates[3 + late]).groupby(z.inning.to_numpy()).mean()
    )
    lob = np.full((4, 4), 0.5)
    np.add.at(lob, (np.minimum(z.runs, 3), np.clip(z.pa - 3 - z.runs, 0, 3)), 1)
    lob /= lob.sum(axis=1, keepdims=True)
    return dict(
        version=model.VERSION,
        league=league,
        year=year,
        through=year - 1,
        last=history.date.max(),
        n=history.game_id.nunique(),
        halves=len(history),
        pas=int(history.pa.sum()),
        tto=rates[:3].tolist(),
        pen=rates[3:].tolist(),
        norm=norm.tolist(),
        exit=hazard.tolist(),
        lob=lob.tolist(),
        exposure=pas.astype(int).tolist(),
        runs=runs.astype(int).tolist(),
    )


def simulate_job(job):
    params, base, mu_a, mu_h, stream, gid, n = job
    return model.forecast(
        params, base, mu_a, mu_h, stream + "/" + base["league"] + "/" + gid, gid, n
    )


def dynamic(folder, out, workers, n=model.PATHS):
    frame = training(folder)
    sims = {(code, y): fit(frame, code, y) for code in old.LEAGUES for y in YEARS}
    olds = {(p["league"], p["year"]): p for p in json.loads((folder / "fits.json").read_text())}
    for k in sims:
        model.validate(sims[k], olds[k])
    prior.write_json(out / "pitch.json", list(sims.values()))
    mlb = read(folder / "mlb_raw.csv")
    for label, df, size in (
        ("mlb", mlb, n),
        ("cross", read(folder / "cross_raw.csv"), n),
        ("repeat", mlb[mlb.C.eq(1)], 5 * n),
    ):
        print("Simulating", label, len(df), size, flush=True)
        jobs = (
            (
                sims[(r.league, r.year)],
                olds[(r.league, r.year)],
                r.mu_away,
                r.mu_home,
                label,
                r.game_id,
                size,
            )
            for r in df.itertuples()
        )
        results = []
        with ProcessPoolExecutor(workers) as pool:
            for i, p in enumerate(pool.map(simulate_job, jobs, chunksize=14), 1):
                results.append(p)
                if i % 1000 == 0:
                    print(label, i, flush=True)
        pd.concat(
            [df[["league", "game_id", "year"]].reset_index(drop=True), pd.DataFrame(results)],
            axis=1,
        ).to_csv(out / (label + "_dyn.csv"), index=False)


def calibrator(p, actual):
    """Platt scaling around identity, with fixed shrinkage and no slope reversal."""
    p = np.asarray(p, float)
    y = np.asarray(actual, float)
    if not len(y) or not np.isfinite(p).all() or np.min(p) < -1e-9 or np.max(p) > 1 + 1e-9:
        raise ValueError("Unusable conditional probabilities")
    if np.all(p == 0) or len(y) < 30:
        return [0.0, 1.0]
    x = logit(np.clip(p, 1e-6, 1 - 1e-6))
    center = float(x.mean())
    z = x - center

    def objective(theta):
        off, b = theta
        eta = center + off + b * z
        residual = expit(eta) - y
        cost = np.sum(np.logaddexp(0, eta) - y * eta) + 0.5 * (12 * off**2 + 4 * (b - 1) ** 2)
        grad = np.array([residual.sum() + 12 * off, residual @ z + 4 * (b - 1)])
        return float(cost), grad

    sol = minimize(
        objective,
        [0.0, 1.0],
        jac=True,
        method="L-BFGS-B",
        bounds=[(-4, 4), (0, 4)],
        options={"ftol": 1e-13, "gtol": 1e-7, "maxls": 80},
    )
    if not sol.success:
        raise ValueError(f"Calibration did not converge: {sol.message} {sol.jac}")
    off, b = map(float, sol.x)
    return [off + (1 - b) * center, b]


def estimate(d, tag):
    w, dw = d[tag + "_win"], d[tag + "_draw"]
    won, lost, dec = d.margin > 0, d.margin < 0, d.margin != 0
    return dict(
        win=calibrator(w[dec] / (1 - dw[dec]), won[dec]),
        loss=calibrator(
            d.loc[lost, tag + "_loss1"] / (1 - w[lost] - dw[lost]), d.margin[lost] == -1
        ),
        win1=calibrator(d.loc[won, tag + "_win1"] / w[won], d.margin[won] == 1),
        draw=calibrator(dw, d.margin == 0),
    )


def training_cal(d, source, league, side, year):
    train = d[(d.league == league) & (d.side == side) & (d.year < year)]
    if (
        set(train.year) != set(range(2024, year))
        or train.date.max() >= str(year)
        or len(train) < 100
    ):
        raise ValueError("Incomplete calibration period")
    return dict(
        league=league,
        side=side,
        source=source,
        year=year,
        last=train.date.max(),
        n=len(train),
        base=estimate(train, "base"),
        dyn=estimate(train, "dyn"),
    )


def observed(folder, out, label):
    cross = label == "cross"
    d = read(folder / ("cross_raw.csv" if cross else "mlb_raw.csv"))
    if label == "repeat":
        d = d[d.C.eq(1)].copy()
    raw = read(out / (label + "_dyn.csv"))
    keys = ["game_id", "league", "year"]
    if (
        len(raw) != len(d)
        or d.duplicated(["game_id", "league"]).any()
        or not d[keys].reset_index(drop=True).equals(raw[keys])
    ):
        raise ValueError("Mismatched forecasts")
    if not d.date.str[:4].astype(int).eq(d.year).all() or not d.year.between(2024, 2026).all():
        raise ValueError("Incorrect event season")
    if cross:
        d["side"] = d.form.where(d.form.notna(), np.where(d.mu_home < d.mu_away, "home", "away"))
    if not d.side.isin(model.ROLES).all():
        raise ValueError("Unknown evaluation side")
    keep = keys + ["date", "side", "home", "away", "mu_home", "mu_away"]
    keep += (
        ["home_ml", "away_ml"]
        if cross
        else ["price", "ml_price", "C", "C20", "low22", "market_loss1", "hit", "roi"]
    )
    data = d[keep].reset_index(drop=True).copy()
    data["margin"] = ((d.home_score - d.away_score) * np.where(d.side == "home", 1, -1)).to_numpy()
    data["y_win"] = (data.margin > 0).astype(int)
    data["y_one"] = (data.margin.abs() == 1).astype(int)
    data["y_cover"] = (data.margin >= -1).astype(int)
    data["y_loss1"] = (data.margin == -1).astype(int)
    if not cross and not (data.y_cover == data.hit).all():
        raise ValueError("Inconsistent settlement")
    for tag, df, prefix in (("base", d, "mc_"), ("dyn", raw, "")):
        cols = {k: prefix + k for k in ("home", "away", "draw", "home1", "away1")}
        vectors = [
            model.vector({k: r[v] for k, v in cols.items()}, s)
            for r, s in zip(df[list(cols.values())].to_dict("records"), data.side, strict=True)
        ]
        data = data.join(pd.DataFrame(vectors).add_prefix(tag + "_"))
    return data


def evaluated(d, calibrations, cross):
    data = d[d.year >= 2025].copy().reset_index(drop=True)
    for raw, new in [("base", "cal"), ("dyn", "both")]:
        rows = []
        for r in data.to_dict("records"):
            c = calibrations[(r["league"], r["side"], r["year"])]
            rows.append(model.calibrate({k: r[raw + "_" + k] for k in VARS}, c[raw]))
        data = data.join(pd.DataFrame(rows).add_prefix(new + "_"))
    for tag in METHODS:
        p = tag + "_"
        q = data[p + "win"]
        # Ties in predicted decisive win probabilities go to the designated home team.
        home = np.where(
            data.side == "home",
            2 * q + data[p + "draw"] >= 1 - 1e-12,
            2 * q + data[p + "draw"] <= 1 + 1e-12,
        )
        agree = home == data.side.eq("home")
        data[p + "right"] = np.where(agree, data.margin > 0, data.margin < 0).astype(int)
        if cross:
            price = np.where(home, data.home_ml, data.away_ml)
            data[p + "ml"] = (
                (data[p + "right"] * price - 1)
                .mask(data.margin == 0, 0.0)
                .where(np.isfinite(price))
            )
    return data


def calibrate(folder, out):
    allfits = []
    panels = {}
    for source in ("mlb", "cross"):
        d = observed(folder, out, source)
        coefs = {
            (code, side, y): training_cal(d, source, code, side, y)
            for code in d.league.unique()
            for side in model.ROLES
            for y in YEARS[1:]
        }
        allfits.extend(coefs.values())
        panels[source] = evaluated(d, coefs, source == "cross")
        if source == "mlb":
            panels["repeat"] = evaluated(observed(folder, out, "repeat"), coefs, False)
    for label, df in panels.items():
        df.to_csv(out / (label + ".csv"), index=False, encoding="utf-8-sig")
    prior.write_json(out / "calibration.json", allfits)
    pitchers = json.loads((out / "pitch.json").read_text())
    params = {}
    for sim in pitchers:
        if sim["year"] != 2027:
            continue
        code = sim["league"]
        subset = [a for a in allfits if a["year"] == 2027 and a["league"] == code]
        params[code] = dict(
            sim=sim,
            cal={a["side"]: a["dyn"] for a in subset if a["source"] == "cross"},
            price={a["side"]: a for a in subset if a["source"] == "mlb"},
        )
    prior.write_json(out / "t24_models.json", params)
    return panels, allfits


def loss(d, m, target):
    return (d[m + "_" + target] - d["y_" + target]) ** 2


def common(d):
    rates = {}
    dec = d[d.margin != 0]
    odds = d[d.home_ml.notna()]
    for m in METHODS:
        rates[m] = dict(
            correct=int(dec[m + "_right"].sum()),
            ml=float(odds[m + "_ml"].mean()) if len(odds) else None,
            predicted=float(d[m + "_cover"].mean()),
            **{x: float(loss(d, m, x).mean()) for x in ("win", "cover", "one", "loss1")},
        )
    return dict(
        n=len(d),
        dec=len(dec),
        quoted=len(odds),
        refund=int(odds.margin.eq(0).sum()),
        actual=float(d.y_cover.mean()),
        rows=rates,
        hit=prior.compare(dec.assign(diff=dec.both_right - dec.base_right), "diff"),
        cover=prior.compare(
            d.assign(diff=loss(d, "both", "cover") - loss(d, "base", "cover")), "diff"
        ),
        roi=prior.compare(odds.assign(diff=odds.both_ml - odds.base_ml), "diff"),
    )


def arm(d):
    return dict(
        n=len(d),
        hits=int(d.hit.sum()),
        wins=int(d.y_win.sum()),
        roi=float(d.roi.mean()) if len(d) else None,
        net=float(d.roi.sum()),
        ml=float((d.y_win * d.ml_price - 1).mean()) if len(d) else None,
    )


def selections(c):
    return {m: c[c[m + "_loss1"] > c.market_loss1] for m in METHODS}


def market(d, repeat):
    c = d[d.C.eq(1)]
    g = selections(c)
    old = c[c.C20]
    both = g["both"]
    extra = dict(
        c=c,
        old=old,
        agree=both[both.C20],
        low=old[old.low22],
        bothLow=both[both.low22],
        agreeLow=both[both.C20 & both.low22],
        calAgree=g["cal"][g["cal"].C20],
        priorAgree=g["base"][g["base"].C20],
    )
    alt = selections(repeat)["both"]
    changed = len(set(alt.game_id) ^ set(both.game_id))
    return dict(
        n=len(d),
        rows={k: arm(v) for k, v in {**g, **extra}.items()},
        hit=prior.compare(both, "hit", g["base"]),
        roi=prior.compare(both, "roi", g["base"]),
        repeat=arm(alt),
        changed=changed,
        repeatAgree=arm(alt[alt.C20]),
        repeatLow=arm(alt[alt.C20 & alt.low22]),
        agree_delta={k: prior.compare(extra["agree"], k, old) for k in ("hit", "roi")},
        agree_vs_cal=prior.compare(extra["agree"], "roi", extra["calAgree"]),
        brier={m: float(loss(d, m, "cover").mean()) for m in METHODS},
    )


def report(folder, out):
    panels, coefs = calibrate(folder, out)
    base = panels["cross"]
    price = panels["mlb"]
    other = panels["repeat"]

    def splits(d, function):
        result = {}
        for year in ("all", "2025", "2026"):
            sub = d if year == "all" else d[d.year == int(year)]
            result[year] = {
                side: function(sub if side == "all" else sub[sub.side == side])
                for side in ("all", "away", "home")
            }
        return result

    leagues = {code: splits(base[base.league == code], common) for code in old.LEAGUES}
    markets = splits(price, lambda d: market(d, other[other.game_id.isin(d.game_id)]))
    tests = [v["all"]["all"][key] for v in leagues.values() for key in ("hit", "cover")]
    prior.holm(tests + [markets["all"]["all"][key] for key in ("hit", "roi")])
    sim = json.loads((out / "pitch.json").read_text())
    obj = dict(
        version=model.VERSION,
        leagues=leagues,
        mlb=markets,
        calibration=[{k: v for k, v in c.items() if k not in ("base", "dyn")} for c in coefs],
        fits=[
            {k: r[k] for k in ("league", "year", "last", "n", "halves", "pas", "tto", "pen")}
            for r in sim
        ],
    )
    prior.write_json(out / "t24_study.json", obj)
    return obj


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("--workers", type=int, default=2)
    args = cli.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    dynamic(args.folder, args.out, args.workers)
    report(args.folder, args.out)


if __name__ == "__main__":
    main()
