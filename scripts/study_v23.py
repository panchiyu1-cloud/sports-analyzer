"""Fit season-specific models and replay dated predictions. Inputs stay private."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict, deque
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from sports_analyzer.models import innings23 as mc

if __package__:
    from . import study_v18 as stats
    from . import study_v22 as previous
else:
    import study_v18 as stats
    import study_v22 as previous

YEARS = (2024, 2025, 2026, 2027)


def read_lines(lines):
    if lines.duplicated(["league", "game_id"]).any() or lines.isna().any().any():
        raise ValueError("Duplicate or missing line scores")
    records = []
    for r in lines.itertuples(index=False):
        day = date.fromisoformat(r.date)
        a, h = ([int(i) for i in s.split()] for s in (r.away, r.home))
        if (
            r.league not in mc.LEAGUES
            or day.year not in range(2023, 2027)
            or min(a + h) < 0
            or max(a + h) > 40
            or len(a) < 9
            or len(h) not in (len(a), len(a) - 1)
            or (len(a) > len(h) and (len(a) != 9 or sum(h) <= sum(a)))
            or (len(a) == len(h) and sum(h[:-1]) > sum(a))
            or any(sum(a[:k]) != sum(h[:k]) for k in range(9, len(a)))
            or (len(a) == len(h) and sum(h) - sum(a) > 4)
        ):
            raise ValueError(f"Invalid inning line {r.game_id}")
        records.append((r.league, r.date, day.year, a, h))
    return records


def unit(values):
    v = np.array(values, float)
    if not v.sum() > 0:
        raise ValueError("No events")
    return (v / v.sum()).tolist()


def fit(records, league, year):
    """Fit on previous seasons only. No censored bottom ninth in the run histogram."""
    data = [r for r in records if r[0] == league and 2023 <= r[2] < year]
    if {r[2] for r in data} != set(range(2023, year)):
        raise ValueError("Incomplete history")
    reg = np.array([a[:9] + h[:8] for _, _, _, a, h in data], float)
    avg = reg.mean(axis=0)
    # Estimate an uncensored home ninth using home seventh and eighth innings.
    rates = np.array([avg[:9], [*avg[9:], avg[-2:].mean()]])
    w = (rates * len(data) + 200 * rates.mean(axis=1, keepdims=True)) / (len(data) + 200)
    pos = unit(np.bincount(reg.astype(int).ravel())[1:])
    # Only uncensored top halves. CPBL changed in 2024, omit 2023 extras.
    ext = [v for _, _, yr, a, _ in data if league != "CPBL" or yr >= 2024 for v in a[9:]]
    # For the initial CPBL transition use a declared runner prior; no newer data.
    prior = (
        [0.38, 0.37, 0.15, 0.065, 0.025, 0.01]
        if league in ("MLB", "CPBL")
        else unit(np.bincount(reg.astype(int).ravel()))
    )
    size = max(len(prior), max(ext, default=0) + 1)
    hist = np.bincount(ext, minlength=size).astype(float)
    hist[: len(prior)] += np.array(prior) * 30
    margins = [sum(h) - sum(a) for _, _, _, a, h in data if len(h) == len(a) and sum(h) > sum(a)]
    walk = np.bincount(margins, minlength=5)[1:] + np.array([8.5, 1, 0.4, 0.1])
    result = dict(
        league=league,
        version=mc.VERSION,
        year=year,
        through=year - 1,
        last=max(d[1] for d in data),
        n=len(data),
        cap=mc.limit(league, year),
        base=rates.sum(axis=1).tolist(),
        weights=[unit(z) for z in w],
        positive=pos,
        extra=unit(hist),
        walk=unit(walk),
        extras_n=len(ext),
        walk_n=len(margins),
    )
    mc.valid(result)
    return result


def enrich(x, models):
    """Prior day only. Update team histories after the entire day's predictions."""
    out = []
    for (league, year), season in x.groupby(["league", "year"], sort=False):
        history = defaultdict(lambda: deque(maxlen=20))
        b = models[(league, year)]["base"]
        for _, day in season.groupby("date", sort=False):
            games = day.to_dict("records")
            for g in games:
                a, h = history[g["away"]], history[g["home"]]
                if len(h) == len(a) == 20:
                    # Shrink the two rolling means to the league scoring environment.
                    avg = (g["season_sum"] / 2 + 40 * sum(b) / 2) / (g["season_n"] + 40)
                    for j, (own, opp, side) in enumerate(((a, h, "away"), (h, a, "home"))):
                        m = (sum(v[0] for v in own) + sum(v[1] for v in opp) + 40 * avg) / 80
                        g["mu_" + side] = min(10.0, max(1.0, m * b[j] / (sum(b) / 2)))
                    out.append(g)
            for g in games:
                a, h = g["away_score"], g["home_score"]
                history[g["home"]].append((h, a))
                history[g["away"]].append((a, h))
    return pd.DataFrame(out)


def run_game(job):
    fit, mu_a, mu_h, gid, stream, n = job
    key = f"{stream}/{fit['league']}/{gid}"
    one = mc.forecast(fit, mu_a, mu_h, key, gid, n)
    out = {"mc_" + k: v for k, v in one.items()}
    if stream == "cross":
        full = mc.forecast(fit, mu_a, mu_h, key, gid, n, baseline=True)
        out.update({"full_" + k: v for k, v in full.items()})
    return out


def simulate(data, models, workers, stream, n):
    jobs = (
        (models[(g.league, g.year)], g.mu_away, g.mu_home, g.game_id, stream, n)
        for g in data.itertuples(index=False)
    )
    if workers == 1:
        preds = list(map(run_game, jobs))
    else:
        with ProcessPoolExecutor(workers) as pool:
            preds = []
            for i, v in enumerate(pool.map(run_game, jobs, chunksize=32), 1):
                preds.append(v)
                if i % 1000 == 0:
                    print(stream, i, len(data), flush=True)
    return data.reset_index(drop=True).join(pd.DataFrame(preds))


def write_json(path, content):
    path.write_text(
        json.dumps(content, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n",
        encoding="utf8",
    )


def replay(folder, out, workers, n):
    def inp(name):
        return pd.read_csv(
            folder / (name + ".csv"), dtype={"game_id": str}, float_precision="round_trip"
        )

    records = read_lines(inp("innings"))
    models = {(league, y): fit(records, league, y) for league in mc.LEAGUES for y in YEARS}
    write_json(out / "fits.json", list(models.values()))
    write_json(out / "t23_models.json", {league: models[(league, 2027)] for league in mc.LEAGUES})
    prev = previous.prepare_leagues(inp("leagues"))
    cross = enrich(prev, models)
    old, _ = previous.walk(inp("inputs"))
    a = old[old.ready20 & ~old.repeat].copy()
    a["league"] = "MLB"
    a["mu_away"] = np.where(a.side == "away", a.mu_for, a.mu_against)
    a["mu_home"] = np.where(a.side == "home", a.mu_for, a.mu_against)
    # Older inputs already have a column called mc_one.
    a = a.rename(columns={"mc_one": "old_one", "mc_loss1": "old_loss1", "mc_win": "old_win"})
    for label, data in (("mlb", a), ("cross", cross)):
        print("Running", label, len(data), n, flush=True)
        raw = simulate(data, models, workers, label, n)
        raw.to_csv(out / (label + "_raw.csv"), encoding="utf-8-sig", index=False)


def stability(out, workers):
    """One independent million-path calculation for C only. Do not retune on it."""
    models = {(r["league"], r["year"]): r for r in json.loads((out / "fits.json").read_text())}
    a = pd.read_csv(out / "mlb_raw.csv", float_precision="round_trip")
    c = a[a.C == 1][
        [
            "league",
            "year",
            "game_id",
            "mu_away",
            "mu_home",
            "side",
            "market_loss1",
            "hit",
            "roi",
            "C20",
            "low22",
        ]
    ]
    raw = simulate(c, models, workers, "repeat", 1_000_000)
    raw.to_csv(out / "repeat.csv", encoding="utf-8-sig", index=False)


def compare(a, key, b=None):
    parts = [a] if b is None else [a, b]
    return stats.compare(a, key, b, all(len(x) >= 30 and x.date.nunique() >= 20 for x in parts))


def holm(items):
    value = 0.0
    for i, item in enumerate(sorted(items, key=lambda x: x["p"] if x["p"] is not None else 1.0)):
        if item["p"] is not None:
            value = min(1.0, max(value, item["p"] * (len(items) - i)))
            item["holm"] = value


def new_signal(d):
    return (
        pd.Series(np.where(d.side == "home", d.mc_away1, d.mc_home1), index=d.index)
        > d.market_loss1
    )


def profit(d):
    r = {
        "n": len(d),
        "hit": int(d.hit.sum()),
        "win": int(d.y_win.sum()),
        "loss1": int(d.y_loss1.sum()),
        "away": int(d.side.eq("away").sum()),
        "profit": float(d.roi.sum()),
        "roi": None,
        "ml": None,
    }
    if len(d):
        r.update(roi=float(d.roi.mean()), ml=float(d.ml_roi.mean()))
    return r


def brier(d, outcome, cols, primary=None):
    result = {"n": len(d), "actual": None}
    if d.empty:
        return result
    y = d[outcome]
    result["actual"] = float(y.mean())
    for tag, col in cols.items():
        z = d[col]
        if z.isna().any() or not z.between(0, 1).all():
            raise ValueError("Invalid forecast")
        result[tag] = dict(mean=float(z.mean()), score=float(((z - y) ** 2).mean()))
    if primary:
        delta = (d[cols["half"]] - y) ** 2 - (d[cols[primary]] - y) ** 2
        result["delta"] = compare(d.assign(diff=delta), "diff")
    return result


def mlb_study(d, repeat, pooled):
    d = d.copy()
    d["mc_loss1"] = np.where(d.side == "home", d.mc_away1, d.mc_home1)
    d["mc_cover"] = d.mc_loss1 + np.where(d.side == "home", d.mc_home, d.mc_away)
    d["C23"] = d.C.eq(1) & new_signal(d)
    c = d[d.C.eq(1)]
    old, new = c[c.C20], c[c.C23]
    both = new[new.C20]
    groups = {
        "a": d,
        "c": c,
        "old": old,
        "new": new,
        "both": both,
        "oldLow": old[old.low22],
        "newLow": new[new.low22],
        "bothLow": both[both.low22],
    }
    ret = dict(groups={k: profit(g) for k, g in groups.items()})
    for k, g in (("new", new), ("both", both), ("bothLow", both[both.low22])):
        base = old if k != "bothLow" else old[old.low22]
        ret[k] = {m: compare(g, m, base) for m in ("hit", "roi")}
    ret["accuracy"] = {
        "one": brier(
            d, "y_one", dict(half="mc_one", v20="one", v15="old_one"), "v20" if pooled else None
        ),
        "loss1": brier(
            d,
            "y_loss1",
            dict(half="mc_loss1", v20="loss1", v15="old_loss1"),
            "v20" if pooled else None,
        ),
        "cover": brier(
            d, "hit", dict(half="mc_cover", v20="cover", v15="mc_prob"), "v20" if pooled else None
        ),
        "low": brier(
            d,
            "y_low",
            dict(half="mc_low", v22="prob22", poisson="base22"),
            "v22" if pooled else None,
        ),
    }
    rep = repeat[repeat.game_id.isin(c.game_id)]
    if set(rep.game_id) != set(c.game_id) or len(rep) != len(c):
        raise ValueError("Missing repeat forecasts")
    alt = c[c.game_id.isin(rep[new_signal(rep)].game_id)]
    ret["sensitivity"] = dict(
        repeat=profit(alt),
        both=profit(alt[alt.C20]),
        changed=len(set(alt.game_id) ^ set(new.game_id)),
        n=len(c),
    )
    return ret


def cross_results(x):
    d = x.copy()
    m = d.home_score - d.away_score
    d["y_one"] = m.abs().eq(1).astype(int)
    d["y_low"] = (d.home_score + d.away_score).le(8).astype(int)
    d["draw"] = m.eq(0)
    weak = np.where(d.form == "home", m, -m)
    d["y_cover"] = (weak >= -1).astype(int)
    d["y_loss1"] = (weak == -1).astype(int)
    for name in ("mc", "full"):
        p = name + "_"
        home = d[p + "home"] >= d[p + "away"]
        d[p + "right"] = np.where(home, m > 0, m < 0).astype(int)
        d[p + "price"] = np.where(home, d.home_ml, d.away_ml)
        net = d[p + "price"] * d[p + "right"] - 1
        d[p + "ml"] = net.mask(d.draw, 0.0).where(d[p + "price"].notna())
        loss = np.where(d.form == "home", d[p + "away1"], d[p + "home1"])
        d[p + "loss1"] = loss
        d[p + "cover"] = (
            np.where(d.form == "home", d[p + "home"], d[p + "away"]) + d[p + "draw"] + loss
        ).clip(0, 1)
    for k in ("mc_loss1", "mc_cover", "full_loss1", "full_cover", "y_loss1", "y_cover"):
        d.loc[d.form.isna(), k] = np.nan
    return d


def cross_panel(d, pooled):
    decisive = d[~d.draw]
    priced = d[d.home_ml.notna()]
    weak = d[d.form.notna()]
    result = dict(
        n=len(d),
        decisive=len(decisive),
        priced=len(priced),
        refund=int(priced.draw.sum()),
        skips=float(d.mc_skip.mean()),
        extras=float(d.mc_extras.mean()),
        walk=float(d.mc_walk.mean()),
        changed=int((decisive.mc_right != decisive.full_right).sum()),
    )
    for k, sub in (("one", d), ("low", d), ("cover", weak), ("loss1", weak)):
        result[k] = brier(
            sub, "y_" + k, {"half": "mc_" + k, "full": "full_" + k}, "full" if pooled else None
        )
    result["prior"] = brier(
        d, "y_one", {"half": "mc_one", "historical": "prior_one"}, "historical" if pooled else None
    )
    for k, p in (("half", "mc_"), ("full", "full_")):
        result[k] = dict(
            correct=int(decisive[p + "right"].sum()),
            roi=float(priced[p + "ml"].mean()) if len(priced) else None,
            wins=int(priced[p + "right"].sum()),
        )
    if pooled:
        result["hitGap"] = compare(
            decisive.assign(diff=decisive.mc_right - decisive.full_right), "diff"
        )
        result["roiGap"] = compare(priced.assign(diff=priced.mc_ml - priced.full_ml), "diff")
    return result


def report(out, folder):
    def read(name):
        return pd.read_csv(
            out / (name + ".csv"), dtype={"game_id": str}, float_precision="round_trip"
        )

    cross = cross_results(read("cross_raw"))
    # Additional benchmark, separate from the six planned contrasts.
    records = read_lines(pd.read_csv(folder / "innings.csv", dtype={"game_id": str}))
    for league in mc.LEAGUES:
        for year in YEARS[:-1]:
            reference = [
                abs(sum(a) - sum(h)) == 1
                for code, _, y, a, h in records
                if code == league and y < year
            ]
            cross.loc[(cross.league == league) & (cross.year == year), "prior_one"] = float(
                np.mean(reference)
            )
    d, rep = read("mlb_raw"), read("repeat")
    fits = json.loads((out / "fits.json").read_text())

    def by_year(x, fn):
        return {"pooled": fn(x, True), **{str(y): fn(x[x.year == y], False) for y in YEARS[:-1]}}

    results = dict(
        version=mc.VERSION,
        n=int(d.mc_n.iloc[0]),
        repeat=int(rep.mc_n.iloc[0]),
        mlb=by_year(d, lambda f, p: mlb_study(f, rep, p)),
        leagues={
            league: by_year(cross[cross.league == league], cross_panel) for league in mc.LEAGUES
        },
        fits=[
            {k: r[k] for k in ("year", "last", "league", "n", "walk_n", "extras_n", "cap", "base")}
            for r in fits
        ],
    )
    primary = [results["leagues"][league]["pooled"]["one"]["delta"] for league in mc.LEAGUES]
    holm(primary + list(results["mlb"]["pooled"]["new"].values()))
    write_json(out / "t23_study.json", results)
    return results


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("--workers", type=int, default=2)
    args = cli.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    replay(args.folder, args.out, args.workers, mc.PATHS)
    stability(args.out, args.workers)
    report(args.out, args.folder)


if __name__ == "__main__":
    main()
