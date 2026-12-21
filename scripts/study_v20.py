"""Train only on earlier years and replay the archived MLB underdog direction.

PYTHONPATH=src python scripts/study_v20.py inputs.csv output
The raw pregame records and game-level outcomes stay in the private archive.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit, logit

from sports_analyzer.models import margin20 as model

if __package__:
    from . import study_v18 as tools
else:
    import study_v18 as tools

FIT_COLS = ["mu_for", "mu_against", "fip", "pen", "ops"]
FUTURE = 2027
RIDGE = 100.0
RULES = ("signal20", "priced20")


def prepare(frame):
    x = frame.copy()
    if (
        not x.game_id.is_unique
        or x.game_id.isna().any()
        or not x.side.isin(["home", "away"]).all()
        or not x.C.dropna().isin([0, 1]).all()
        or not x.hit.isin([0, 1]).all()
        or not x.repeat.eq(x.date.between("2026-07-28", "2026-08-05")).all()
    ):
        raise ValueError("Invalid identity, labels or overlap")
    x["year"] = pd.to_datetime(x.date, format="%Y-%m-%d", errors="raise").dt.year
    if (
        not x.year.between(2021, FUTURE - 1).all()
        or not np.isfinite(x[["g", "price", "fair", "roi", "home_score", "away_score"]]).all().all()
        or not x.price.gt(1).all()
    ):
        raise ValueError("Invalid period, score or price")
    x["time"] = pd.to_datetime(x.start_utc, utc=True, errors="raise")
    if (
        x.time.isna().any()
        or not (x[["home_score", "away_score"]].ge(0) & (x[["home_score", "away_score"]] % 1 == 0))
        .all()
        .all()
    ):
        raise ValueError("Invalid start or final score")
    x["home_flag"] = (x.side == "home").astype(int)
    diff = (x.home_score - x.away_score) * (2 * x.home_flag - 1)
    if (
        diff.eq(0).any()
        or not x.hit.eq(diff.ge(-1)).all()
        or not np.allclose(x.price * x.hit - 1, x.roi, rtol=0, atol=1e-9)
    ):
        raise ValueError("Inconsistent +1.5 settlement")
    x["actual20"] = np.select(
        [diff > 1, diff == 1, diff == -1], ["win2", "win1", "loss1"], default="loss2"
    )
    x["y_win"] = (diff > 0).astype(int)
    x["y_one"] = (diff.abs() == 1).astype(int)
    x["y_loss1"] = (diff == -1).astype(int)
    x["y_win1"] = (diff == 1).astype(int)
    x["eligible20"] = x.C.notna() & x[FIT_COLS].notna().all(axis=1)
    used = x[x.eligible20]
    if not used.C.eq((used.fip > 0) & (used.pen > 0)).all():
        raise ValueError("C does not match pitcher and bullpen edges")
    for q, g in zip(x.fair, x.g, strict=True):
        model.market(q, g)
    return x.sort_values(["time", "game_id"]).drop(columns="time").reset_index(drop=True)


def coefficients(z, y, offset):
    if np.unique(y).size != 2:
        raise ValueError("Need both outcomes")

    def objective(b):
        eta = offset + z @ b
        delta = z.T @ (expit(eta) - y)
        delta[1:] += RIDGE * b[1:]
        return float(np.logaddexp(0, eta).sum() - eta @ y + 0.5 * RIDGE * (b[1:] @ b[1:])), delta

    result = minimize(objective, np.zeros(z.shape[1]), jac=True, method="BFGS", tol=1e-7)
    if not np.all(np.isfinite(result.x)) or np.max(np.abs(result.jac)) > 1e-4:
        raise RuntimeError("Unstable training solution")
    return result.x.tolist()


def fit(x, year, *, side=None):
    d = x[(x.year < year) & x.eligible20]
    if side is not None:
        if side not in ("home", "away"):
            raise ValueError("Invalid venue")
        d = d[d.side == side]
    if year not in range(2024, 2028) or len(d) < 100 or not d.year.max() == year - 1:
        raise ValueError("No valid previous-season history")
    mat = np.asarray([model.features(row) for row in d.to_dict("records")])
    mu, sd = mat.mean(axis=0), mat.std(axis=0)
    if side is not None:
        # v2.1 uses one fit per venue. The constant flag centers to zero, so
        # its contribution is identically zero without changing v2.0 inputs.
        if sd[0] != 0 or mu[0] != int(side == "home"):
            raise ValueError("Incorrect venue in training data")
        sd[0] = 1
    if not np.isfinite(mat).all() or np.any(sd <= 0):
        raise ValueError("Invalid or constant features")
    z = np.column_stack([np.ones(len(d)), np.clip((mat - mu) / sd, -4, 4)])
    wins = d.y_win.to_numpy(bool)
    y1 = d.y_one.to_numpy(float)
    beta = dict(
        win=coefficients(z, wins.astype(float), logit(1 - mat[:, -2])),
        loss1=coefficients(z[~wins], y1[~wins], logit(mat[~wins, -1])),
        win1=coefficients(z[wins], y1[wins], np.zeros(wins.sum())),
    )
    return dict(
        year=year,
        through=year - 1,
        last=d.date.max(),
        version=model.VERSION,
        features=list(model.FEATURES),
        mean=mu.tolist(),
        sd=sd.tolist(),
        beta=beta,
        n=len(d),
        wins=int(wins.sum()),
        losses=int((~wins).sum()),
        ridge=RIDGE,
    )


def walk(x):
    fits = [fit(x, yr) for yr in range(2024, FUTURE + 1)]
    lookup = {m["year"]: m for m in fits}
    results = []
    for r in x.to_dict("records"):
        if not r["eligible20"] or r["year"] not in lookup:
            results.append({})
            continue
        results.append(model.predict(r, lookup[r["year"]]))
    df = x.join(pd.DataFrame(results, index=x.index))
    df["ready20"] = df.cover.notna()
    df["residual20"] = df.loss1 - df.market_loss1
    df["edge20"] = df.cover * df.price - 1
    df["signal20"] = df.residual20.gt(0).astype("boolean").where(df.ready20)
    df["priced20"] = (df.signal20 & df.edge20.ge(0.03)).where(df.ready20)
    df["mc_one"] = df.mc_win1 + df.mc_loss1
    return df, fits


def summary(d):
    item = tools.stats(d)
    if len(d):
        net = d.roi.cumsum().to_numpy()
        dd = np.maximum.accumulate(np.r_[0.0, net])[1:] - net
        streak = cur = 0
        for hit in d.hit:
            cur = 0 if hit else cur + 1
            streak = max(streak, cur)
        item.update(
            price=float(d.price.mean()),
            net=float(net[-1]),
            dd=float(dd.max()),
            streak=streak,
            outright=int(d.y_win.sum()),
            one=int(d.y_one.sum()),
            **{k: int((d.actual20 == k).sum()) for k in model.OUTCOMES},
        )
    return item


def compare(d, group, rule, primary):
    a = d[d[rule]]
    b = d[~d[rule]]
    sa, sb = summary(a), summary(b)
    test = primary and tools.eligible(sa) and tools.eligible(sb)
    return dict(
        group=group,
        rule=rule,
        base=summary(d),
        yes=sa,
        no=sb,
        hit_gap=tools.compare(a, "hit", b, test),
        roi_gap=tools.compare(a, "roi", b, test),
        **{"return": tools.compare(a, "roi", test=test)},
    )


def evaluate(d, actual, choices, reference):
    # All alternatives in the panel must have exactly the same underlying games.
    matched = d.dropna(subset=choices)
    if matched.empty:
        return None
    y = matched[actual]
    stats = dict(n=len(y), actual=float(y.mean()), hits=int(y.sum()), models={})
    for k in choices:
        p = matched[k]
        if not p.between(0, 1).all():
            raise ValueError("Incoherent probabilities")
        b = (p - y) ** 2
        diff = b - (matched[reference] - y) ** 2
        change = tools.compare(matched.assign(diff=diff), "diff", test=True)
        clipped = p.clip(1e-12, 1 - 1e-12)
        stats["models"][k] = dict(
            mean=float(p.mean()),
            brier=float(b.mean()),
            logloss=float(-(y * np.log(clipped) + (1 - y) * np.log1p(-clipped)).mean()),
            delta=change["value"],
            ci=change["ci"],
        )
    return stats


def metrics(d):
    return dict(
        loss1=evaluate(d, "y_loss1", ["loss1", "market_loss1", "mc_loss1"], "market_loss1"),
        one=evaluate(d, "y_one", ["one", "mc_one"], "mc_one"),
        win=evaluate(d, "y_win", ["win", "market_win", "mc_win"], "market_win"),
        cover=evaluate(
            d, "hit", ["cover", "market_cover", "mc_prob", "anchor_cover"], "market_cover"
        ),
        component=evaluate(d, "hit", ["cover", "anchor_cover"], "anchor_cover"),
    )


def bins(d):
    rows = []
    for k, y, lo, hi, step in (
        ("loss1", "y_loss1", 10, 25, 5),
        ("one", "y_one", 20, 40, 5),
        ("cover", "hit", 55, 75, 5),
    ):
        bounds = [0, *range(lo, hi + 1, step), 100]
        for a, b in zip(bounds[:-1], bounds[1:], strict=True):
            block = d[(d[k] >= a / 100) & (d[k] < b / 100)]
            if len(block):
                rows.append(
                    dict(
                        metric=k,
                        lo=a,
                        hi=b,
                        n=len(block),
                        observed=int(block[y].sum()),
                        mean=float(block[k].mean()),
                    )
                )
    return rows


def panel(x, primary):
    d = x[x.ready20]
    c = d[d.C == 1]
    rows = [
        compare(data, group, rule, primary)
        for group, data in [("A", d), ("C", c)]
        for rule in RULES
    ]
    if primary:
        tools.correct(rows)
    return dict(
        all=summary(x),
        C=summary(x[x.C == 1]),
        excluded=summary(x[~x.ready20]),
        eligible=summary(d),
        rows=rows,
        metrics=metrics(d),
        metrics_c=metrics(c),
        bins=bins(d),
    )


def study(data):
    games, fits = walk(prepare(data))
    scope = (games.year >= 2024) & ~games.repeat
    periods = {
        "pooled": scope,
        **{str(y): (games.year == y) & scope for y in range(2024, 2027)},
        "full": games.year == 2026,
    }
    result = dict(
        version=model.VERSION,
        n=len(games),
        training=int((games.year < 2024).sum()),
        repeat=int(games.repeat.sum()),
        fits=[{k: m[k] for k in ("year", "through", "last", "n", "wins", "losses")} for m in fits],
        periods={k: panel(games[mask], k == "pooled") for k, mask in periods.items()},
    )
    return games, fits, result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    frame = pd.read_csv(args.input, float_precision="round_trip")
    games, fits, study_data = study(frame)
    dest = args.out
    dest.mkdir(parents=True, exist_ok=True)
    games.to_csv(dest / "games.csv", encoding="utf-8-sig", index=False)
    for name, data in [("models", fits), ("mlb20_model", fits[-1]), ("mlb20_study", study_data)]:
        (dest / (name + ".json")).write_text(
            json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf8"
        )
    summaries = []
    scores = []
    cal = []
    for period, p in study_data["periods"].items():
        summaries.extend(dict(period=period, **s) for s in p["rows"])
        cal.extend(dict(period=period, **b) for b in p["bins"])
        for group, block in [("A", p["metrics"]), ("C", p["metrics_c"])]:
            for target, m in block.items():
                if m:
                    scores.extend(
                        dict(
                            period=period,
                            group=group,
                            target=target,
                            model=k,
                            n=m["n"],
                            actual=m["actual"],
                            **r,
                        )
                        for k, r in m["models"].items()
                    )
    for name, items in [("comparisons", summaries), ("scores", scores), ("bins", cal)]:
        pd.json_normalize(items).to_csv(dest / (name + ".csv"), index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
