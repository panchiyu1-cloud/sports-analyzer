"""Time extension with a different book per season. No refitting or new thresholds.

PYTHONPATH=src python scripts/replay_v16.py ../ --out ../work17
Uses only inputs in the private archive. Only the aggregated report is published.
"""

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import t

from sports_analyzer.config import DATA_DIR
from sports_analyzer.models.baseball16 import predict

if __package__:
    from .backtest_t10_v14 import quote
else:
    from backtest_t10_v14 import quote

LABELS = {
    "A": "原始 G",
    "B": "v1.5 四項",
    "C": "先發 FIP＋關鍵牛棚",
    "D": "C＋左右投打線",
    "E": "市場＋投打＋球場",
    "BC": "B、C 都通過",
    "B!C": "只過 B，未過 C",
    "C!B": "只過 C，未過 B",
    "neither": "B、C 都未過",
}


def classify(x, coeff):
    q = quote(x, "close")
    if not q or q["c"] > q["p"]:
        return "報價相同、方向或機率不符", None
    zone = q["zone"]
    if zone not in ("DOG", "FAV"):
        return "中性", None
    home = q["home"] == (zone == "FAV")
    side, other = ("home", "away") if home else ("away", "home")
    price = q["ml"] if zone == "FAV" else q["rl"]
    fair = q["p"] if zone == "FAV" else 1 - q["c"]
    flags = predict(x, side, zone, fair, coeff)
    ready = pd.isna(x["v15_missing"])
    mc = None
    b = None
    if ready:
        mc = x[side + "_win"] if zone == "FAV" else 1 - x[other + "_cover"]
        b = (
            x[side + "_era"] < x[other + "_era"]
            and x[side + "_pen"] < x[other + "_pen"]
            and x[side + "_ops"] > x[other + "_ops"] + 1e-12
            and mc - fair >= 0.02 - 1e-12
        )
    else:
        flags = dict.fromkeys(flags)
    # Score and in-game indicators are attached only after selection is fixed.
    margin = x[side + "_score"] - x[other + "_score"]
    hit = int(margin > (0 if zone == "FAV" else -2))
    labels = []
    for test, label in [
        (x[other + "_first5"] - x[side + "_first5"] >= 3, "五局後落後至少 3 分"),
        (x[side + "_sp_runs"] >= 4, "先發失至少 4 分"),
        (x[side + "_sp_outs"] < 15, "先發未滿 5 局"),
        (x[side + "_rp_r_7_end"] >= 2, "七局起後援失至少 2 分"),
        (ready and x[side + "_runs"] - x[side + "_through9"] >= 2, "前九局得分低於預估至少 2 分"),
        (x[side + "_team_unearned"] > 0, "有非自責分"),
        (x["innings_played"] > 9, "延長賽"),
    ]:
        if test:
            labels.append(label)
    row = {
        k: x[k]
        for k in (
            "game_id",
            "date",
            "home",
            "away",
            "start_utc",
            "home_score",
            "away_score",
            "book",
            "espn_id",
        )
    }
    row.update(
        zone=zone,
        side=side,
        g=q["g"],
        fair=fair,
        price=price,
        A=True,
        B=b,
        mc_prob=mc,
        **flags,
        hit=hit,
        roi=price * hit - 1,
        tags="｜".join(labels),
    )
    row["repeat_window"] = "2026-07-28" <= x["date"] <= "2026-08-05"
    return "有效方向", row


def ci(value, series):
    n = len(series)
    if n < 2 or (series**2).sum() <= 1e-16:
        return [None, None]
    se = np.sqrt((series**2).sum() * n / (n - 1))
    w = t.ppf(0.975, n - 1) * se
    return [value - w, value + w]


def influence(d, k):
    return ((d[k] - d[k].mean()) / len(d)).groupby(d.date).sum()


def stats(d, key):
    net, peak, dd, streak, loss = 0, 0, 0, 0, 0
    r = {"key": key, "n": len(d), "wins": int(d.hit.sum())}
    if len(d):
        for x in d.roi:
            net += x
            peak = max(peak, net)
            dd = max(dd, peak - net)
            loss = loss + 1 if x < 0 else 0
            streak = max(streak, loss)
        r.update(
            hit=d.hit.mean(),
            roi=d.roi.mean(),
            dd=dd,
            streak=streak,
            price=d.price.mean(),
            fair=d.fair.mean(),
            net=net,
            interval=ci(d.roi.mean(), influence(d, "roi")),
        )
        f = "prob" if key == "E" else "mc_prob" if key == "B" else None
        if f:
            r.update(pred=d[f].mean(), brier=((d.hit - d[f]) ** 2).mean())
    return r


def breakdown(d):
    flags = {k: d[k].eq(True) for k in "ABCDE"}
    both = d.B.notna() & d.C.notna()
    b, c = flags["B"], flags["C"]
    flags.update(
        {"BC": b & c, "B!C": both & b & ~c, "C!B": both & c & ~b, "neither": both & ~b & ~c}
    )
    rows = []
    tags = {}
    for k, m in flags.items():
        sub = d[m]
        r = stats(sub, k)
        available = d[d[k].notna()] if k in tuple("ABCDE") else d[both]
        r["available"] = len(available)
        if len(available):
            r.update(base=available.hit.mean(), base_roi=available.roi.mean())
        if "tags" in sub:
            missed = sub[sub.hit == 0]
            tags[k] = {
                "losses": len(missed),
                "tagged": Counter(x for s in missed.tags for x in s.split("｜") if x),
            }
        rows.append(r)
    diffs = {}
    if (both & b).any() and (both & c).any():
        for k in ["hit", "roi"]:
            x, y = d[both & c], d[both & b]
            delta = x[k].mean() - y[k].mean()
            diffs[k] = [delta, *ci(delta, influence(x, k).subtract(influence(y, k), fill_value=0))]
    return dict(rows=rows, comparison=diffs, failures=tags)


def study(root, out):
    def load(path):
        d = pd.read_csv(root / path, encoding="utf-8-sig", float_precision="round_trip")
        assert d.game_id.is_unique
        return d

    completed = load("extra17/completed.csv")
    features = load("feats17/features.csv")
    markets = load("extension17/markets.csv")
    assert set(features.game_id) == set(completed[completed.eligible == 1].game_id)
    assert markets.espn_id.is_unique
    keys = ["game_id", "date", "home", "away", "home_score", "away_score"]
    d = markets.merge(completed, on=keys, validate="1:1").merge(
        features, on=keys[:4], validate="1:1"
    )
    assert len(d) == len(markets)
    coeff = json.loads((DATA_DIR / "mlb16_model.json").read_text())
    audit, rows = {}, []
    for x in d.to_dict("records"):
        why, row = classify(x, coeff)
        audit[x["game_id"]] = why
        if row:
            rows.append(row)
    g = pd.DataFrame(rows).sort_values(["start_utc", "game_id"])
    judged = g[~g.repeat_window]
    out.mkdir(exist_ok=True, parents=True)
    g.to_csv(out / "directions.csv", index=False, encoding="utf-8-sig")
    completed["status"] = completed.game_id.map(audit).fillna("無可用的同場 ±1.5 與獨贏報價")
    completed.loc[completed.eligible == 0, "status"] = "賽事排除"
    completed[["game_id", "date", "status", "excluded_reason"]].to_csv(
        out / "eligibility.csv", index=False, encoding="utf-8-sig"
    )
    report = dict(
        games=len(completed),
        matched=len(markets),
        direction=len(g),
        omitted=len(g) - len(judged),
        status=Counter(completed.status),
        labels=LABELS,
        periods={},
    )
    for year in ("2025", "2026"):
        cohort = judged[judged.date.str.startswith(year)]
        report["periods"][year] = {z: breakdown(cohort[cohort.zone == z]) for z in ("DOG", "FAV")}
    report["periods"]["2026all"] = {
        z: breakdown(g[(g.zone == z) & g.date.str.startswith("2026")]) for z in ("DOG", "FAV")
    }
    for label, sub in (
        ("2025", judged[judged.date.str.startswith("2025")]),
        ("2026", judged[judged.date.str.startswith("2026")]),
        ("2026all", g[g.date.str.startswith("2026")]),
    ):
        report["periods"][label]["FAV140"] = breakdown(
            sub[(sub.zone == "FAV") & (sub.price >= 1.4)]
        )
    old = root / "research16/games.csv"
    if old.is_file():
        prev = load("research16/games.csv").sort_values(["start_utc", "game_id"])
        flags = load("research16/flags.csv")
        prev = prev.merge(flags[["game_id", "R10", "R08", "R32"]], on="game_id", validate="1:1")
        prev = prev.assign(
            A=True,
            B=prev.sp & prev.pen & prev.bat & prev.mc,
            C=prev.R10,
            D=prev.R08,
            E=prev.R32,
            mc_prob=prev.prob,
            prob=prev.blend_pred,
        )
        for name, cut in [("early", prev.date < "2024"), ("prior", prev.date >= "2024")]:
            report["periods"][name] = {
                z: breakdown(prev[cut & (prev.zone == z)]) for z in ("DOG", "FAV")
            }
            report["periods"][name]["FAV140"] = breakdown(
                prev[cut & (prev.zone == "FAV") & (prev.price >= 1.4)]
            )
    (out / "mlb16_study.json").write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    print(study(args.root, args.out)["status"])
