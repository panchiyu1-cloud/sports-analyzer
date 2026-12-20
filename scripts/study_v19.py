"""Frozen MLB underdog replay, annual walk-forward calibration and data coverage.

Run python scripts/study_v19.py inputs.csv output_dir from the project root.
Dates are MLB official game dates. All observations are retrospective.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit, logit

if __package__:
    from . import study_v18 as prior
else:
    import study_v18 as prior

MODELS = ("fair", "mc_prob", "cal19", "model_e")
BINS = [0, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 1]
RULES = ("reverse", "complete", "drop", "edge")
VAL_YEARS = (2024, 2025, 2026)


def check(x):
    prior.validate(x)
    if x.date.isna().any() or not x.date.between("2021-01-01", "2026-12-31").all():
        raise ValueError("Unexpected MLB season")
    if not np.isfinite(x[["price", "roi", "g"]]).all().all() or x.fair.isna().any():
        raise ValueError("Invalid closing quote")
    for field in ("mc_prob", "model_e", "fair", "open_fair"):
        if not x[field].dropna().between(0, 1, inclusive="neither").all():
            raise ValueError("Invalid probability")
    if not x.open_fair.isna().equals(x.open_g.isna()) or not x.open_fair.isna().equals(
        x.open_price.isna()
    ):
        raise ValueError("Unmatched opening book")
    if not (x.open_price.dropna() > 1).all() or x.loc[x.date < "2024", "model_e"].notna().any():
        raise ValueError("Opening price or in-sample predictions")
    if not x.repeat.eq(x.date.between("2026-07-28", "2026-08-05")).all():
        raise ValueError("Overlap mask changed")
    derived = prior.signals(x)
    for field in ("P", "H", "PH", "M"):
        if not derived[field].equals(x[field].astype("boolean")):
            raise ValueError("Inconsistent v1.8 flag " + field)


def fit(calibration, year):
    """Fit only one intercept and slope to the preceding years' MC logits."""
    train = calibration.loc[calibration.date.lt(f"{year}-01-01")].dropna(subset=["mc_prob"])
    m = logit(train.mc_prob.to_numpy(float))
    y = train.hit.to_numpy(float)
    if len(train) < 100 or np.unique(y).size != 2 or np.ptp(m) < 1e-6:
        raise ValueError("Insufficient calibration history")
    design = np.column_stack([np.ones(len(train)), m])

    def objective(b):
        z = design @ b
        return (np.logaddexp(0, z) - y * z).mean(), design.T @ (expit(z) - y) / len(y)

    opt = minimize(objective, x0=[0.0, 1.0], jac=True, method="BFGS", tol=1e-10)
    if not np.all(np.isfinite(opt.x)) or np.max(np.abs(opt.jac)) > 1e-7:
        raise ValueError("Calibration did not converge")
    return dict(
        year=year,
        through=year - 1,
        last=train.date.max(),
        n=len(train),
        intercept=float(opt.x[0]),
        slope=float(opt.x[1]),
    )


def calibrated(x):
    out = x.copy()
    out["cal19"] = np.nan
    fits = []
    for year in (*VAL_YEARS, 2027):
        p = fit(x, year)
        fits.append(p)
        mask = x.date.str.startswith(str(year)) & x.mc_prob.notna()
        out.loc[mask, "cal19"] = expit(
            p["intercept"] + p["slope"] * logit(x.loc[mask, "mc_prob"].to_numpy(float))
        )
    return out, fits


def classify(x):
    c = x.C.eq(1)
    ph = x.PH.astype("boolean")
    d = (x.fair - x.open_fair).round(12)
    ev = x.cal19 * x.price - 1
    return x.assign(
        reverse=(~ph).where(c),
        complete=ph.notna().astype("boolean").where(c),
        delta_q19=d,
        drop=(d <= -0.02).astype("boolean").where(d.notna()),
        edge19=ev,
        edge=(ev >= 0.03).astype("boolean").where(ev.notna()),
    )


def stats(x):
    s = prior.stats(x)
    if x.empty:
        return s
    net = x.roi.cumsum().to_numpy()
    peak = np.maximum.accumulate(np.r_[0, net])[1:]
    lost = streak = 0
    for hit in x.hit:
        lost = 0 if hit else lost + 1
        streak = max(streak, lost)
    s.update(
        net=float(net[-1]),
        dd=float((peak - net).max()),
        streak=streak,
        price=float(x.price.mean()),
        fair=float(x.fair.mean()),
        residual=float((x.hit - x.fair).mean()),
    )
    if x.open_fair.notna().all():
        s.update(open_fair=float(x.open_fair.mean()), delta=float(x.delta_q19.mean()))
    return s


def contrast(d, field, primary):
    eligible = d[d[field].notna()]
    target = eligible[eligible[field]]
    other = eligible[~eligible[field]]
    a, b = stats(target), stats(other)
    test = primary and prior.eligible(a) and prior.eligible(b)
    return dict(
        rule=field,
        base=stats(eligible),
        yes=a,
        no=b,
        missing=len(d) - len(eligible),
        hit_gap=prior.compare(target, "hit", other, test),
        roi_gap=prior.compare(target, "roi", other, test),
        **{"return": prior.compare(target, "roi", test=test)},
    )


def reliability(d):
    """Compare all methods on precisely the same games, including in each score difference."""
    common = d.dropna(subset=list(MODELS))
    if common.empty:
        return None
    data = dict(n=len(common), wins=int(common.hit.sum()), hit=float(common.hit.mean()), rows={})
    for name in MODELS:
        p = common[name]
        y = common.hit
        bins = []
        for lo, hi in zip(BINS[:-1], BINS[1:], strict=True):
            group = common[(p >= lo) & (p < hi)]
            if len(group):
                bins.append(
                    dict(
                        lo=lo,
                        hi=hi,
                        n=len(group),
                        wins=int(group.hit.sum()),
                        expected=float(group[name].mean()),
                        observed=float(group.hit.mean()),
                    )
                )
        loss = (p - y) ** 2
        diff = loss - (common.fair - y) ** 2
        gap = prior.compare(common.assign(diff=diff), "diff", test=True)
        data["rows"][name] = dict(
            expected=float(p.mean()),
            brier=float(loss.mean()),
            logloss=float(-(y * np.log(p) + (1 - y) * np.log1p(-p)).mean()),
            gap=gap["value"],
            ci=gap["ci"],
            bins=bins,
        )
    improvement = (common.cal19 - common.hit) ** 2 - (common.mc_prob - common.hit) ** 2
    data["cal_minus_raw"] = prior.compare(
        common.assign(improvement=improvement), "improvement", test=True
    )
    return data


def panel(d, primary=False):
    c = d[d.C == 1]
    rows = [contrast(c if rule in ("reverse", "complete") else d, rule, primary) for rule in RULES]
    if primary:
        prior.correct(rows)
    return dict(
        all=stats(d),
        C=stats(c),
        missing_c=int(d.C.isna().sum()),
        c_interval=prior.compare(c, "roi", test=prior.eligible(stats(c)))["ci"],
        c_no=stats(d[d.C == 0]),
        rows=rows,
        C_drop=contrast(c, "drop", False),
        calibration=reliability(d),
    )


def study(x):
    check(x)
    x = (
        x.assign(utc=pd.to_datetime(x.start_utc, utc=True, errors="raise"))
        .sort_values(["utc", "game_id"])
        .drop(columns="utc")
        .reset_index(drop=True)
    )
    x, fits = calibrated(x)
    x = classify(x)
    periods = {str(y): x.date.str.startswith(str(y)) & ~x.repeat for y in range(2021, 2027)}
    periods.update(
        prior=x.date.lt("2026"),
        pooled=x.date.ge("2024") & ~x.repeat,
        full=x.date.str.startswith("2026"),
        archive=~x.repeat,
    )
    panels = {k: panel(x[m], k == "pooled") for k, m in periods.items()}
    return x, dict(n=len(x), version="1.9.0", periods=panels, fits=fits)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    x, data = study(pd.read_csv(args.input, float_precision="round_trip"))
    dest = args.out
    dest.mkdir(parents=True, exist_ok=True)
    x.to_csv(dest / "games.csv", index=False, encoding="utf-8-sig")
    comparisons = []
    metrics = []
    bins = []
    for period, p in data["periods"].items():
        comparisons.extend(dict(period=period, **r) for r in p["rows"])
        comparisons.append(dict(p["C_drop"], period=period, rule="C_drop"))
        if cal := p["calibration"]:
            for name, model in cal["rows"].items():
                metrics.append(
                    dict(
                        period=period,
                        model=name,
                        n=cal["n"],
                        actual=cal["hit"],
                        **{k: v for k, v in model.items() if k != "bins"},
                    )
                )
                bins.extend(dict(period=period, model=name, **b) for b in model["bins"])
    for name, rows in [
        ("comparisons", comparisons),
        ("metrics", metrics),
        ("bins", bins),
        ("fits", data["fits"]),
    ]:
        pd.json_normalize(rows).to_csv(dest / (name + ".csv"), index=False, encoding="utf-8-sig")
    (dest / "mlb19_study.json").write_text(
        json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    main()
