"""Replay MLB away underdogs and fit prior-season player models. No notification changes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import expit, logit

from sports_analyzer.models import away25 as model

if __package__:
    from . import cross_v25
    from . import study_v20 as margin
    from . import study_v23 as prior
else:
    import cross_v25
    import study_v20 as margin
    import study_v23 as prior

PERIODS = {
    "all": (2021, 2026),
    "early": (2021, 2023),
    "recent": (2024, 2026),
    "joint": (2025, 2026),
    **{str(y): (y, y) for y in range(2021, 2027)},
}
PREDICT = (2024, 2025, 2026)
SP_COLS = (
    "starts",
    "avg_pitches",
    "avg_bf",
    "early_rate",
    "third_rate",
    "early_kbb",
    "third_kbb",
    "rest_days",
)
PEN_COLS = (
    "closer_b2b",
    "closer_load",
    "closer_rest",
    "closer_saves28",
    "closer_ninth28",
    "setup_load",
    "core_tired",
    "team_p3d",
)
KEY = ["game_id", "date", "team"]
SPECS = {
    "pool": model.CORE + ("home_flag",),
    "away": model.CORE,
    "sp": model.CORE + model.SP,
    "pen25": model.CORE + model.PEN,
    "full": model.CORE + model.SP + model.PEN,
}


def read(path):
    return pd.read_csv(path, dtype={"game_id": str}, float_precision="round_trip")


def prepare(folder):
    d = margin.prepare(read(folder / "prices.csv"))
    d = d[d.eligible20 & ~d.repeat].copy().reset_index(drop=True)
    d["margin_final"] = (d.home_score - d.away_score) * (2 * d.home_flag - 1)
    x = pd.DataFrame([model.inputs(r) for r in d.to_dict("records")], index=d.index)
    d[x.columns] = x
    for tag, start, fn, name in (
        ("p20", 2024, "legacy", "loss1"),
        ("p24", 2025, "joint", "both_loss1"),
    ):
        piece = read(folder / (fn + ".csv")).set_index("game_id")
        view = d[d.year >= start].set_index("game_id")
        if piece.index.has_duplicates or set(piece.index) != set(view.index):
            raise ValueError("Different test cohort")
        piece = piece.loc[view.index]
        for k in (
            "date",
            "year",
            "home",
            "away",
            "side",
            "hit",
            "C",
            "low22",
            "price",
            "roi",
            "market_loss1",
        ):
            observed = (
                view.low
                if k == "low22"
                else view.fair * 2 + view.g - 1
                if k == "market_loss1"
                else view[k]
            )
            if not (
                piece[k].eq(observed).all()
                if k in ("date", "home", "away", "side")
                else np.allclose(piece[k], observed, atol=1e-10, rtol=0)
            ):
                raise ValueError("Mismatched prior " + k)
        if not piece[name].between(0, 1).all():
            raise ValueError("Invalid archived probability")
        d[tag] = d.game_id.map(piece[name])
        passed = piece[name] > piece.market_loss1
        if tag == "p20" and not passed.eq(piece.signal20).all():
            raise ValueError("Bad v2.0 direction")
        if not piece.C20.eq(
            view.C.eq(1)
            & view.index.to_series().map(d.set_index("game_id").p20).gt(piece.market_loss1)
        ).all():
            raise ValueError("Bad C20 intersection")
        d["s" + tag[1:]] = d.game_id.map(passed).astype("boolean")
    return d


def arm(d):
    return dict(
        n=len(d),
        hit=int(d.hit.sum()),
        win=int(d.y_win.sum()),
        loss1=int(d.y_loss1.sum()),
        net=float(d.roi.sum()),
        roi=float(d.roi.mean()) if len(d) else None,
        fair=float(d.fair.mean()) if len(d) else None,
        price=float(d.price.mean()) if len(d) else None,
    )


def split(d):
    away = d.side.eq("away")
    low = d.low.eq(1)
    masks = {
        "all": d.index == d.index,
        "away": away,
        "home": ~away,
        "awayLow": away & low,
        "awayHigh": away & ~low,
        "homeLow": ~away & low,
        "homeHigh": ~away & ~low,
    }
    return {k: arm(d[m]) for k, m in masks.items()}


def subset(d, period):
    return d[d.year.between(*PERIODS[period])]


def history(d):
    result = {}
    cube = {}
    for period in PERIODS:
        a = subset(d, period)
        c = a[a.C.eq(1)]
        result[period] = {"A": split(a), "C": split(c)}
        if period in ("joint", "2025", "2026"):
            if c[["s20", "s24"]].isna().any().any():
                raise ValueError("Incomplete paired screening")
            mask = (
                c.side.eq("away").astype(int)
                + 2 * c.low
                + 4 * c.s20.astype(int)
                + 8 * c.s24.astype(int)
            )
            cube[period] = {str(j): arm(c[(mask & j) == j]) for j in range(16)}
    return result, cube


def contrasts(d):
    out = []

    def pair(period, rule, rows, condition):
        z = rows[condition]
        w = rows[~condition]
        if len(z) + len(w) != len(rows):
            raise ValueError("Unknown treated as failure")
        out.append(
            dict(
                period=period,
                rule=rule,
                yes=arm(z),
                no=arm(w),
                hit=prior.compare(z, "hit", w),
                roi=prior.compare(z, "roi", w),
                level=prior.compare(z, "roi"),
            )
        )

    for period in ("early", "recent", "joint", "all"):
        c = subset(d[d.C.eq(1)], period)
        a = c[c.side.eq("away")]
        pair(period, "venue", c, c.side.eq("away"))
        pair(period, "low", a, a.low.eq(1))
        if period in ("recent", "joint"):
            pair(period, "one", a, a.s20)
        if period == "joint":
            z = a[a.s20]
            pair(period, "extra", z, z.s24)
            w = z[z.s24]
            pair(period, "last", w, w.low.eq(1))
    prior.holm([item[key] for item in out for key in ("hit", "roi")])
    return out


def estimate(train, year, role, cols, target, offset=False):
    if (
        len(train) < 100
        or train.year.max() != year - 1
        or train.date.max() >= str(year)
        or train.date.str[:4].astype(int).ne(train.year).any()
        or not train[target].isin([0, 1]).all()
        or (offset and not train.fair.between(0, 1, inclusive="neither").all())
        or not np.isfinite(train[list(cols)]).all().all()
    ):
        raise ValueError("Invalid training cohort")
    x = train[list(cols)].to_numpy(dtype=float)
    mu = x.mean(0)
    sd = x.std(0)
    sd[sd < 1e-10] = 1
    z = np.column_stack((np.ones(len(x)), np.clip((x - mu) / sd, -4, 4)))
    base = logit(train.fair.to_numpy()) if offset else np.zeros(len(x))
    beta = margin.coefficients(z, train[target].to_numpy(float), base)
    return dict(
        version=model.VERSION,
        features=list(cols),
        role=role,
        year=year,
        through=year - 1,
        last=train.date.max(),
        n=len(train),
        mean=mu.tolist(),
        sd=sd.tolist(),
        beta=beta,
    )


def forecast(test, fit, offset=False):
    if (
        (test.year != fit["year"]).any()
        or len(test) == 0
        or test.date.min() <= fit["last"]
        or not test.date.str[:4].astype(int).eq(test.year).all()
        or (offset and not test.fair.between(0, 1, inclusive="neither").all())
    ):
        raise ValueError("No time separation")
    x = test[fit["features"]].to_numpy(float)
    if not np.isfinite(x).all():
        raise ValueError("Incomplete data")
    z = np.clip((x - fit["mean"]) / fit["sd"], -4, 4)
    base = logit(test.fair.to_numpy()) if offset else 0
    return expit(base + fit["beta"][0] + z @ fit["beta"][1:])


def pitches(folder):
    p = read(folder / "sp" / "sp.csv")
    b = read(folder / "pen" / "pen.csv")
    for d in (p, b):
        if (
            d.duplicated(KEY).any()
            or d[KEY].isna().any().any()
            or d.groupby("game_id").size().ne(2).any()
            or d.game_id.str[3:11].ne(d.date.str.replace("-", "")).any()
        ):
            raise ValueError("Bad player join")
    if (
        not p.y_early.isin([0, 1]).all()
        or not p.y_third.isin([0, 1]).all()
        or (p.last_start.notna() & (p.last_start >= p.date)).any()
        or not p.starts.gt(0).eq(p.last_start.notna()).all()
        or not b.pen_ok.isin([0, 1]).all()
    ):
        raise ValueError("Invalid history")
    b = b[b.pen_ok.eq(1)].copy()
    for d in (p, b):
        d["year"] = d.date.str[:4].astype(int)
    p["rest_days"] = p.rest_days.clip(upper=14)
    # Role models are trained on all eligible club games, not just priced underdogs.
    return p, b


def roles(p, b):
    frames = []
    params = []
    for year in (*PREDICT, 2027):
        s = p[p.year < year].copy()
        t = b[b.year < year]
        sp = p[p.year == year].copy()
        pen = b[b.year == year].copy()
        fill = s[list(SP_COLS)].mean().to_dict()
        s = s.fillna(fill)
        sp = sp.fillna(fill)
        for tag, prev, curr, cols in [
            ("early", s, sp, SP_COLS),
            ("third", s, sp, SP_COLS),
            ("closer_used", t, pen, PEN_COLS),
        ]:
            target = "y_" + tag
            fit = estimate(prev, year, tag, cols, target)
            if tag != "closer_used":
                fit["fill"] = fill
            params.append(fit)
            if year != 2027:
                curr["p_" + tag] = forecast(curr, fit)
                curr["b_" + tag] = prev[target].mean()
        if year != 2027:
            frames.append(sp.merge(pen, on=KEY + ["year"], validate="one_to_one", how="outer"))
    return pd.concat(frames, ignore_index=True), params


def enhance(d, p, b):
    # These are raw pregame summaries. Do not use current-year refitted role scores as features.
    z = p[KEY + ["early_rate", "third_rate", "third_kbb", "starts", "third_bf"]].merge(
        b[KEY + ["closer_load", "setup_load", "core_tired", "closer_b2b"]],
        on=KEY,
        validate="one_to_one",
    )
    z = z[z.starts.gt(0)].copy()
    # A small-sample third-trip K-BB estimate is shrunk to the same pitcher's early rate.
    z = z.merge(p[KEY + ["early_kbb"]], on=KEY, validate="one_to_one")
    z["kbb3"] = (z.third_kbb.fillna(0) * z.third_bf + 50 * z.early_kbb) / (z.third_bf + 50)
    z = z.dropna(subset=["kbb3", "early_rate", "third_rate", "closer_b2b"])
    result = d.copy()
    for role, side in (("us", "away"), ("them", "home")):
        result[role] = np.where(d.side == side, d.away, d.home)
        cols = [
            "early_rate",
            "third_rate",
            "kbb3",
            "closer_load",
            "setup_load",
            "core_tired",
            "closer_b2b",
        ]
        right = z[KEY + cols].rename(columns={"team": role, **{x: role + "_" + x for x in cols}})
        result = result.merge(
            right, on=["game_id", "date", role], validate="one_to_one", how="left"
        )
    for name, col, sign in zip(model.SP + model.PEN, cols, (-1, 1, 1, -1, -1, -1, -1), strict=True):
        result[name] = sign * (result["us_" + col] - result["them_" + col])
    result["complete"] = result[list(model.SP + model.PEN)].notna().all(axis=1)
    return result


def replay(d):
    fits = []
    panel = d[d.complete].copy()
    tests = []
    for year in (*PREDICT, 2027):
        test = panel[(panel.year == year) & panel.side.eq("away")].copy()
        for name, cols in SPECS.items():
            train = panel[panel.year < year]
            if name != "pool":
                train = train[train.side.eq("away")]
            fit = estimate(train, year, name, cols, "hit", True)
            fits.append(fit)
            if year != 2027:
                test["prob_" + name] = forecast(test, fit, True)
                if name == "away":
                    check = [model.predict(r, fit, year) for r in test.to_dict("records")]
                    if not np.allclose(check, test.prob_away, atol=1e-12, rtol=0):
                        raise ValueError("Live forecast mismatch")
        if year != 2027:
            tests.append(test)
    return pd.concat(tests, ignore_index=True), fits


def role_stats(test):
    data = {}
    for k in ("early", "third", "closer_used"):
        a = test.dropna(subset=["p_" + k, "y_" + k])
        y = a["y_" + k]
        old = (a["b_" + k] - y) ** 2
        new = (a["p_" + k] - y) ** 2
        data[k] = dict(
            n=len(a),
            actual=float(y.mean()),
            mean=float(a["p_" + k].mean()),
            old=float(old.mean()),
            new=float(new.mean()),
            gap=prior.compare(a.assign(diff=new - old), "diff"),
        )
    q = test[test.y_close9.eq(1) & test.y_closer_ninth.notna()]
    data["ninth"] = [
        dict(n=len(z), used=int(z.y_closer_ninth.sum()))
        for flag in (0, 1)
        for z in [q[q.closer_b2b.eq(flag)]]
    ]
    return data


def score(test):
    predictions = {"fair": test.fair, **{k: test["prob_" + k] for k in SPECS}}
    losses = {k: (p - test.hit) ** 2 for k, p in predictions.items()}
    result = {}
    for k, p in predictions.items():
        result[k] = dict(
            mean=float(p.mean()),
            brier=float(losses[k].mean()),
            selected=arm(test[p * test.price - 1 >= 0.03]),
        )
    pairs = [
        ("away", "fair"),
        ("away", "pool"),
        ("sp", "away"),
        ("pen25", "away"),
        ("full", "away"),
    ]
    tests = {
        a + "_" + b: prior.compare(test.assign(diff=losses[a] - losses[b]), "diff")
        for a, b in pairs
    }
    return dict(base=arm(test), models=result, tests=tests)


def overlap(d):
    # Exploratory check of the two overlapping selection rules on the exact same C games.
    low = d.low.eq(1)
    full = d.prob_full * d.price - 1 >= 0.03
    return dict(
        total=arm(d),
        low=arm(d[low]),
        full=arm(d[full]),
        both=arm(d[low & full]),
        lowOnly=arm(d[low & ~full]),
        fullOnly=arm(d[full & ~low]),
        neither=arm(d[~low & ~full]),
        gap=prior.compare(d[full], "roi", d[low]),
        within=prior.compare(d[low & full], "roi", d[low & ~full]),
    )


def report(folder, out):
    out.mkdir(parents=True, exist_ok=True)
    d = prepare(folder / "in")
    history_data, cube = history(d)
    p, b = pitches(folder)
    roles_test, roles_fit = roles(p, b)
    enhanced = enhance(d, p, b)
    evals, fits = replay(enhanced)
    stats = {}
    for period in ("recent", "2024", "2025", "2026"):
        t = subset(evals, period)
        all_away = subset(d[d.side.eq("away")], period)
        stats[period] = dict(
            arms=role_stats(subset(roles_test, period)),
            available=len(all_away),
            A=score(t),
            C=score(t[t.C.eq(1)]),
            overlap=overlap(t[t.C.eq(1)]),
        )
    prior.holm(list(stats["recent"]["A"]["tests"].values()))
    result = dict(
        version=model.VERSION,
        history=history_data,
        cube=cube,
        contrasts=contrasts(d),
        pitching=stats,
        leagues=cross_v25.report(read(folder / "in" / "cross.csv")),
    )
    for name, x in (
        ("t25_study", result),
        ("t25_model", next(v for v in fits if v["year"] == 2027 and v["role"] == "away")),
        ("parameters", roles_fit + fits),
    ):
        (out / (name + ".json")).write_text(
            json.dumps(x, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
        )
    enhanced.to_csv(out / "groups.csv", index=False)
    roles_test[
        KEY
        + [
            "year",
            "p_early",
            "p_third",
            "p_closer_used",
            "b_early",
            "b_third",
            "b_closer_used",
            "y_early",
            "y_third",
            "y_closer_used",
            "y_close9",
            "y_closer_ninth",
            "closer_b2b",
        ]
    ].to_csv(out / "roles.csv", index=False)
    evals.to_csv(out / "away.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    report(args.folder, args.out)
