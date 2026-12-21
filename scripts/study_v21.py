"""Compare same-book MLB dog ML against +1.5 and test a venue-split model.

PYTHONPATH=src python scripts/study_v21.py inputs.csv output
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from sports_analyzer.models import upset21

if __package__:
    from . import study_v18 as tools
    from . import study_v20 as old
    from .backtest_t10_v14 import power
else:
    import study_v18 as tools
    import study_v20 as old
    from backtest_t10_v14 import power

RULES = ("signal20", "signal21", "upset21", "priced21")
TESTS = ("ml_test", "paired_test", "hit_gap", "roi_gap")
SPLITS = ("both", *upset21.SIDES)


def prepare(data):
    x = old.prepare(data)
    # Historical replay requires the original, paired, two-way closing prices.
    # Never synthesize prices from market probabilities.
    if not (
        np.isfinite(x[["fav_price", "ml_price"]]).all().all()
        and (x.fav_price > 1).all()
        and (x.ml_price > x.fav_price).all()
        and x.book.fillna("").str.strip().ne("").all()
        and x.source21.isin(("archive", "espn")).all()
    ):
        raise ValueError("Missing, reversed or invalid closing moneylines")
    p = np.asarray([power(f, d) for f, d in zip(x.fav_price, x.ml_price, strict=True)])
    if not np.allclose(p, x.fair + x.g, rtol=0, atol=1e-10):
        raise ValueError("Price pair does not match the original market")
    return x


def fit(x, year):
    sides = {s: dict(side=s, **old.fit(x, year, side=s)) for s in upset21.SIDES}
    return dict(
        version=upset21.VERSION,
        year=year,
        through=year - 1,
        n=sum(s["n"] for s in sides.values()),
        **sides,
    )


def walk(x):
    games, pooled = old.walk(x)
    models = [fit(x, m["year"]) for m in pooled]
    fitted = {m["year"]: m for m in models}
    forecasts = []
    for r in games.to_dict("records"):
        f = upset21.predict(r, fitted[r["year"]]) if r["ready20"] else {}
        forecasts.append(
            {
                k + "21": f[k]
                for k in ("win", "win1", "win2", "loss1", "loss2", "one", "cover", "total")
                if k in f
            }
        )
    d = games.join(pd.DataFrame(forecasts, index=games.index))
    d["ml_roi"] = d.y_win * d.ml_price - 1
    d["paired"] = d.ml_roi - d.roi
    d["edge21"] = d.win21 * d.ml_price - 1
    if not d.win21.notna().equals(d.ready20):
        raise ValueError("Mismatched prediction population")
    for name, rule in (
        ("signal21", d.loss121 > d.market_loss1),
        ("upset21", d.win21 >= 0.5),
        ("priced21", d.edge21 >= 0.03),
        ("low21", d.total21 < 8.5),
    ):
        d[name] = rule.astype("boolean").where(d.ready20)
    return d, models, pooled


def summary(d):
    s = tools.stats(d)
    s.update(ml_wins=int(d.y_win.sum()), one=int(d.y_one.sum()), loss1=int(d.y_loss1.sum()))
    if not len(d):
        return s
    acc = d.ml_roi.cumsum().to_numpy()
    dd = np.maximum.accumulate(np.r_[0.0, acc])[1:] - acc
    streak = cur = 0
    for hit in d.y_win:
        cur = 0 if hit else cur + 1
        streak = max(cur, streak)
    s.update(
        ml_hit=float(d.y_win.mean()),
        ml_roi=float(d.ml_roi.mean()),
        ml_price=float(d.ml_price.mean()),
        price=float(d.price.mean()),
        paired=float(d.paired.mean()),
        ml_dd=float(dd.max()),
        ml_net=float(acc[-1]),
        ml_streak=streak,
        net=float(d.roi.sum()),
        pred=float(d.win21.mean()),
        market=float(d.market_win.mean()),
    )
    return s


def eligible(s):
    return tools.eligible(dict(s, wins=s["ml_wins"]))


def compare(d, rule, primary):
    a, b = d[d[rule]], d[~d[rule]]
    yes, no = summary(a), summary(b)
    check = primary and eligible(yes)
    both = check and eligible(no)
    return dict(
        rule=rule,
        yes=yes,
        no=no,
        ml_test=tools.compare(a, "ml_roi", test=check),
        paired_test=tools.compare(a, "paired", test=check and tools.eligible(yes)),
        hit_gap=tools.compare(a, "y_win", b, both),
        roi_gap=tools.compare(a, "ml_roi", b, both),
    )


def holm(rows):
    # Preserve the multiplicity of a test family even when some groups are tiny.
    for key in TESTS:
        ranked = sorted((r[key] for r in rows), key=lambda t: t["p"] if t["p"] is not None else 1)
        top = 0
        for i, r in enumerate(ranked):
            if r["p"] is not None:
                top = min(1.0, max(top, (len(ranked) - i) * r["p"]))
                r["holm"] = top


def metrics(d):
    out = {}
    for target, y, market, mc in (
        ("win", "y_win", "market_win", "mc_win"),
        ("loss1", "y_loss1", "market_loss1", "mc_loss1"),
        ("one", "y_one", None, "mc_one"),
        ("cover", "hit", "market_cover", "mc_prob"),
    ):
        choices = [target + "21", target, mc] + ([market] if market else [])
        out[target] = old.evaluate(d, y, choices, target)
    return out


def breakdown(d):
    return {name: summary(df) for name, df in (("yes", d[d.low21]), ("no", d[~d.low21]))}


def panel(d, primary):
    c = d[d.C == 1]
    rows = [compare(c, rule, primary) for rule in RULES]
    if primary:
        holm(rows)
    return dict(
        base=dict(A=summary(d), C=summary(c)),
        rows=rows,
        metrics=metrics(d),
        metrics_c=metrics(c),
        low=dict(A=breakdown(d), C=breakdown(c), C20=breakdown(c[c.signal20])),
    )


def study(data):
    d, models, pooled = walk(prepare(data))
    mask = (d.year >= 2024) & ~d.repeat
    periods = {
        "pooled": mask,
        **{str(y): mask & (d.year == y) for y in range(2024, 2027)},
        "full": d.year == 2026,
    }
    study_data = dict(
        version=upset21.VERSION,
        n=len(d),
        training=int((d.year < 2024).sum()),
        repeat=int(d.repeat.sum()),
        excluded=int((mask & ~d.ready20).sum()),
        fits=[
            dict(year=m["year"], through=m["through"], **{s: m[s]["n"] for s in upset21.SIDES})
            for m in models
        ],
        periods={},
    )
    for period, keep in periods.items():
        z = d[keep & d.ready20]
        study_data["periods"][period] = {
            side: panel(
                z if side == "both" else z[z.side == side], period == "pooled" and side == "both"
            )
            for side in SPLITS
        }
    return d, models, pooled, study_data


def save(dest, games, models, pooled, study_data):
    dest.mkdir(parents=True, exist_ok=True)
    games.to_csv(dest / "games.csv", index=False, encoding="utf-8-sig")
    for name, obj in (
        ("models", models),
        ("models20", pooled),
        ("mlb21_model", models[-1]),
        ("mlb21_study", study_data),
    ):
        (dest / (name + ".json")).write_text(
            json.dumps(obj, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf8"
        )
    cmp_rows = []
    scores = []
    for period, groups in study_data["periods"].items():
        for side, q in groups.items():
            for r in q["rows"]:
                cmp_rows.append(dict(period=period, side=side, base=q["base"]["C"], **r))
            for group, m in (("A", q["metrics"]), ("C", q["metrics_c"])):
                for target, item in m.items():
                    if item:
                        for method, row in item["models"].items():
                            scores.append(
                                dict(
                                    period=period,
                                    side=side,
                                    group=group,
                                    target=target,
                                    method=method,
                                    n=item["n"],
                                    actual=item["actual"],
                                    **row,
                                )
                            )
    for name, items in (("summary", cmp_rows), ("scores", scores)):
        pd.json_normalize(items).to_csv(dest / (name + ".csv"), index=False, encoding="utf-8-sig")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    save(args.out, *study(pd.read_csv(args.input, float_precision="round_trip")))


if __name__ == "__main__":
    main()
