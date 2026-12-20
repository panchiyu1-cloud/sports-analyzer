"""Fixed eight comparisons on the frozen v1.6/1.7 underdog replay. No parameter search."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import t

FILTERS = ("P", "H", "PH", "M")


def signals(x):
    """No game results or sixth-inning situation enter the pregame indicators."""
    if not x.side.isin(["home", "away"]).all():
        raise ValueError("invalid target")

    def choose(s, opp=False):
        return x["home_" + s].where((x.side == "home") ^ opp, x["away_" + s])

    sp = choose("sp_bad")
    y = choose("late_kept")
    n = choose("late_n")
    m = choose("late_n", True)
    z = choose("late_kept", True)
    p = (sp < 2).astype("boolean").where((choose("sp_n") == 5) & sp.notna())
    h = (y * m > z * n).astype("boolean").where((n >= 5) & (m >= 5) & y.notna() & z.notna())
    move = (x.g - x.open_g).round(12)
    return x.assign(
        P=p,
        H=h,
        PH=(p & h).where(p.notna() & h.notna()),
        M=(move <= -0.02).astype("boolean").where(move.notna()),
        delta_g=move,
    )


def validate(x):
    if (
        not x.game_id.is_unique
        or x.game_id.isna().any()
        or not (x.g <= -0.06).all()
        or not x.C.dropna().isin([0, 1]).all()
        or not (x.price > 1).all()
    ):
        raise ValueError("duplicate ID, invalid price or incorrect base")
    pd.to_datetime(x.date, format="%Y-%m-%d", errors="raise")
    for s in ("home", "away"):
        n, k = x[s + "_late_n"], x[s + "_late_kept"]
        m, b = x[s + "_sp_n"], x[s + "_sp_bad"]
        if not (
            (n >= k) & (k >= 0) & m.between(0, 5) & (b.isna() | ((m == 5) & b.between(0, 5)))
        ).all():
            raise ValueError("invalid historical counts")
    diff = (x.home_score - x.away_score) * np.where(x.side == "home", 1, -1)
    if (
        diff.isna().any()
        or not x.hit.eq((diff >= -1).astype(int)).all()
        or not np.allclose(x.roi, x.hit * x.price - 1, rtol=0, atol=1e-9)
    ):
        raise ValueError("score, side or ROI inconsistent")


def stats(d):
    return dict(
        n=len(d),
        dates=d.date.nunique(),
        wins=int(d.hit.sum()),
        hit=float(d.hit.mean()) if len(d) else None,
        roi=float(d.roi.mean()) if len(d) else None,
    )


def eligible(r):
    return r["n"] >= 50 and r["dates"] >= 30 and min(r["wins"], r["n"] - r["wins"]) >= 10


def compare(a, k, b=None, test=False):
    # In a difference, games from both arms on the same date share a cluster.
    def influence(d):
        return ((d[k] - d[k].mean()) / len(d)).groupby(d.date).sum()

    out = {"value": None, "ci": None, "p": None, "holm": None}
    if a.empty or (b is not None and b.empty):
        return out
    v = float(a[k].mean() - (0 if b is None else b[k].mean()))
    out["value"] = v
    if not test:
        return out
    w = influence(a)
    if b is not None:
        w = w.sub(influence(b), fill_value=0)
    n = len(w)
    if n >= 2 and (w**2).sum() > 1e-16:
        se = np.sqrt((w**2).sum() * n / (n - 1))
        half = float(t.ppf(0.975, n - 1) * se)
        out.update(ci=[v - half, v + half], p=float(2 * t.sf(abs(v / se), n - 1)))
    return out


def correct(rows):
    for name in ("hit_gap", "roi_gap", "return"):
        ranked = sorted(
            [row[name] for row in rows], key=lambda r: r["p"] if r["p"] is not None else 1
        )
        adjusted = 0
        for i, r in enumerate(ranked):
            if r["p"] is not None:
                adjusted = min(1, max(adjusted, r["p"] * (len(ranked) - i)))
                r["holm"] = adjusted


def mechanism(d):
    runs = d.home_sp_runs.where(d.side == "home", d.away_sp_runs)
    close = d.margin6.abs() <= 1

    def count(mask, success):
        return [int(success[mask].sum()), int(mask.sum())]

    return {
        "allowed4": [count((d.P == v) & runs.notna(), runs >= 4) for v in (True, False)],
        "held": [count((d.H == v) & close, d.hit) for v in (True, False)],
    }


def panel(d, primary=False):
    result = {
        "all": stats(d),
        "C": stats(d[d.C == 1]),
        "missing_C": int(d.C.isna().sum()),
        "checks": mechanism(d),
        "rows": [],
    }
    for group, base in [("A", d), ("C", d[d.C == 1])]:
        for k in FILTERS:
            y = base[base[k].notna()]
            a, b = y[y[k]], y[~y[k]]
            passed, failed = stats(a), stats(b)
            test = primary and eligible(passed) and eligible(failed)
            result["rows"].append(
                {
                    "group": group,
                    "rule": k,
                    "missing": len(base) - len(y),
                    "base": stats(y),
                    "unknown": stats(base[base[k].isna()]),
                    "yes": passed,
                    "no": failed,
                    "hit_gap": compare(a, "hit", b, test),
                    "roi_gap": compare(a, "roi", b, test),
                    "return": compare(a, "roi", test=test),
                }
            )
    if primary:
        correct(result["rows"])
    return result


def study(x):
    validate(x)
    x = signals(x)
    repeat = x.date.between("2026-07-28", "2026-08-05")
    recent = x.date.str.startswith("2026")
    x["repeat"] = repeat
    periods = {
        "early": x.date < "2024",
        "prior": x.date.between("2024-01-01", "2025-08-16"),
        "2025": x.date.between("2025-08-17", "2025-09-28"),
        "2026": recent & ~repeat,
        "2026all": recent,
    }
    if sum(int(m.sum()) for k, m in periods.items() if k != "2026") != len(x):
        raise ValueError("out-of-scope dates")
    return x, {k: panel(x[mask], k == "2026") for k, mask in periods.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input", type=Path)
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    x, data = study(pd.read_csv(args.input))
    args.out.mkdir(exist_ok=True, parents=True)
    x.to_csv(args.out / "games.csv", index=False, encoding="utf-8-sig")
    items = [dict(period=k, **row) for k, p in data.items() for row in p["rows"]]
    pd.json_normalize(items).to_csv(args.out / "summary.csv", index=False, encoding="utf-8-sig")
    (args.out / "mlb18_study.json").write_text(
        json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    main()
