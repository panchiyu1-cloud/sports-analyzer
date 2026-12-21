"""Replay the 6th-inning mixture on an archived cohort. No network or future data."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np
from scipy.stats import rankdata, t

from sports_analyzer.models import risk27 as model

if __package__:
    from . import study_v20
else:
    import study_v20

PERIODS = {"all": 2024, "joint": 2025, "2024": 2024, "2025": 2025, "2026": 2026}
METRICS = ("behind", "ifBehind", "ifSafe", "risk", "alert")


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = []
        for r in csv.DictReader(stream):
            for key in ("g", "fair", "mu_for", "mu_against", "fip", "pen", "ops", "price"):
                r[key] = float(r[key])
            for key in ("margin6", "margin_final", "home_flag"):
                r[key] = int(r[key])
            model.inputs(r)
            year = date.fromisoformat(r["date"]).year
            if (
                year not in range(2021, 2027)
                or r["joint"] not in (("0", "1") if year >= 2025 else ("",))
                or not math.isfinite(r["price"])
                or r["price"] <= 1
                or not r["margin_final"]
            ):
                raise ValueError("Invalid archived row")
            hit = int(r["margin_final"] >= -1)
            rows.append(
                dict(
                    **r,
                    year=year,
                    trail=int(r["margin6"] <= -2),
                    miss=1 - hit,
                    hit=hit,
                    main=r["fip"] > 0 and r["pen"] > 0 and r["mu_for"] + r["mu_against"] < 8.5,
                    net=r["price"] * hit - 1,
                    market=1 - r["fair"],
                )
            )
    if len({r["game_id"] for r in rows}) != len(rows):
        raise ValueError("Non-unique game")
    return rows


def train(rows, year):
    history = [r for r in rows if r["year"] < year]
    if (
        year not in range(2024, 2028)
        or set(r["year"] for r in history) != set(range(2021, year))
        or any(date.fromisoformat(r["date"]).year != r["year"] for r in history)
        or model.RIDGE != study_v20.RIDGE
    ):
        raise ValueError("Bad training seasons or penalty")
    fits = {}
    for name, subset, target in (
        ("behind", history, "trail"),
        ("ifBehind", [r for r in history if r["trail"]], "miss"),
        ("ifSafe", [r for r in history if not r["trail"]], "miss"),
    ):
        if len(subset) < 100:
            raise ValueError("Insufficient observations")
        x = np.array([[v[k] for k in model.FEATURES] for v in map(model.inputs, subset)])
        mu, sd = x.mean(0), x.std(0)
        sd[sd < 1e-10] = 1
        z = np.column_stack((np.ones(len(x)), np.clip((x - mu) / sd, -4, 4)))
        y = np.array([r[target] for r in subset], dtype=float)
        beta = study_v20.coefficients(z, y, np.zeros(len(x)))
        fits[name] = dict(
            name=name,
            n=len(x),
            features=list(model.FEATURES),
            mean=mu.tolist(),
            sd=sd.tolist(),
            beta=beta,
        )
    return dict(
        version=model.VERSION,
        year=year,
        through=year - 1,
        last=max(r["date"] for r in history),
        ridge=model.RIDGE,
        inning=6,
        side="away",
        fits=fits,
    )


def replay(rows):
    predictions = []
    fits = {}
    for year in range(2024, 2028):
        fit = train(rows, year)
        fits[year] = fit
        for r in rows:
            if r["year"] != year:
                continue
            raw = {k: r[k] for k in (*model.FEATURES[1:], "home_flag", "g")}
            p = model.predict(raw, fit, year)
            predictions.append(
                dict(
                    **r,
                    **p,
                    brier=(p["risk"] - r["miss"]) ** 2,
                    brierMarket=(r["market"] - r["miss"]) ** 2,
                )
            )
    return predictions, fits


def mean(rows, key):
    return math.fsum(r[key] for r in rows) / len(rows) if rows else None


def arm(rows):
    n = len(rows)
    return dict(
        n=n,
        days=len({r["date"] for r in rows}),
        hit=sum(r["hit"] for r in rows),
        win=sum(r["margin_final"] > 0 for r in rows),
        loss1=sum(r["margin_final"] == -1 for r in rows),
        miss=sum(r["miss"] for r in rows),
        net=math.fsum(r["net"] for r in rows),
        roi=mean(rows, "net"),
        risk=mean(rows, "risk"),
        market=mean(rows, "market"),
        price=mean(rows, "price"),
        trail=sum(r["trail"] for r in rows),
        behind=mean(rows, "behind"),
    )


def contrast(a, b, x, y):
    """Retain overlap and calendar-day correlation of both series."""
    if not a or not b:
        return dict(value=None, ci=None)
    diff = mean(a, x) - mean(b, y)
    impact = defaultdict(float)
    for sign, rows, field in ((1, a, x), (-1, b, y)):
        if len(rows) < 30 or len({r["date"] for r in rows}) < 20:
            return dict(value=diff, ci=None)
        avg = mean(rows, field)
        for r in rows:
            impact[r["date"]] += sign * (r[field] - avg) / len(rows)
    n = len(impact)
    se = math.sqrt(n / (n - 1) * math.fsum(s * s for s in impact.values()))
    half = float(t.ppf(0.975, n - 1)) * se
    return dict(value=diff, ci=[diff - half, diff + half] if half > 1e-12 else None)


def score(rows, field):
    n = len(rows)
    failures = sum(r["miss"] for r in rows)
    ranks = rankdata([r[field] for r in rows])
    rank_sum = math.fsum(s for r, s in zip(rows, ranks, strict=True) if r["miss"])
    auc = (
        (rank_sum - failures * (failures + 1) / 2) / (failures * (n - failures))
        if 0 < failures < n
        else None
    )
    return dict(
        auc=auc,
        brier=mean(rows, "brier" if field == "risk" else "brierMarket"),
        logLoss=-math.fsum(
            math.log(max(1e-15, r[field] if r["miss"] else 1 - r[field])) for r in rows
        )
        / n,
    )


def market_matched(rows):
    """Diagnostic only. Matching the end-of-year sample size cannot be run in advance."""
    ranked = []
    for year in sorted({r["year"] for r in rows}):
        group = [r for r in rows if r["year"] == year]
        n = sum(not r["alert"] for r in group)
        ranked.extend(sorted(group, key=lambda r: (r["market"], r["game_id"]))[:n])
    return ranked


def summarize(rows):
    kept = [r for r in rows if not r["alert"]]
    skip = [r for r in rows if r["alert"]]
    matched = market_matched(rows)
    return dict(
        base=arm(rows),
        marketMatched=arm(matched),
        overlap=len({r["game_id"] for r in kept} & {r["game_id"] for r in matched}),
        matchedGap=contrast(kept, matched, "net", "net"),
        keep=arm(kept),
        warn=arm(skip),
        marketKeep=arm([r for r in rows if r["market"] < model.LIMIT]),
        risk=score(rows, "risk"),
        market=score(rows, "market"),
        brierGap=contrast(rows, rows, "brier", "brierMarket"),
        roiGap=contrast(kept, rows, "net", "net"),
        hitGap=contrast(kept, rows, "hit", "hit"),
    )


def study(predictions):
    result = {}
    for period, start in PERIODS.items():
        stop = start if period.isdecimal() else 2026
        panel = [r for r in predictions if start <= r["year"] <= stop]
        low = [r for r in panel if r["main"]]
        result[period] = dict(away=summarize(panel), low=summarize(low))
        if start >= 2025:
            joint = [r for r in low if r["joint"] == "1"]
            result[period]["joint"] = summarize(joint)
    return result


def save_json(path, obj):
    path.write_text(
        json.dumps(obj, allow_nan=False, separators=(",", ":"), sort_keys=True) + "\n",
        encoding="utf-8",
    )


def export(folder, result, predictions, fits):
    save_json(folder / "fits.json", fits)
    save_json(folder / "summary.json", result)
    low = [r for r in predictions if r["main"]]
    same = {r["game_id"] for r in market_matched(low)}
    with (folder / "逐場風險.csv").open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(
            "場號 日期 預測訓練截至 賽前預期總分 估六局落後至少2分 估落後後未中 估其餘未中 "
            "估終場未中 市場未中 風險達三分之一 市場等量入選 雙模型皆過 十進位報價 "
            "實際六局分差 終場分差 受讓命中 淨單位".split()
        )
        for r in low:
            writer.writerow(
                [
                    r["game_id"],
                    r["date"],
                    fits[r["year"]]["last"],
                    r["mu_for"] + r["mu_against"],
                    *(r[k] for k in METRICS[:4]),
                    r["market"],
                    int(r["alert"]),
                    int(r["game_id"] in same),
                    r["joint"],
                    r["price"],
                    r["margin6"],
                    r["margin_final"],
                    r["hit"],
                    r["net"],
                ]
            )
    names = dict(
        base="全部",
        keep="模型風險低於三分之一",
        warn="模型風險至少三分之一",
        marketKeep="市場風險低於三分之一",
        marketMatched="市場逐年等場數",
    )
    groups = dict(away="客場 A", low="客場 C 低分", joint="客場 C 低分且兩版通過")
    with (folder / "篩選回測.csv").open("w", newline="", encoding="utf-8-sig") as out:
        w = csv.writer(out)
        w.writerow(
            "期間 樣本 選法 場次 天數 勝 一分敗 未中 命中 命中率 模擬ROI 淨單位 平均估計風險".split()
        )
        for period, items in result.items():
            label = {"all": "2024–26", "joint": "2025–26"}.get(period, period)
            for group, summary in items.items():
                for k, name in names.items():
                    a = summary[k]
                    w.writerow(
                        [
                            label,
                            groups[group],
                            name,
                            *(a[u] for u in ("n", "days", "win", "loss1", "miss", "hit")),
                            a["hit"] / a["n"] if a["n"] else "",
                            a["roi"],
                            a["net"],
                            a["risk"],
                        ]
                    )


# The repository serves reviewed aggregates only, never private game rows.
DIGESTS = {
    "arms": "56ac60d331541d8160f86bcb3d4f8f76cd3f47117ccc3d7b3b232b8fbbe89e75",
    "paths": "4ddbaedcf1820cd3d210dd54ab44c9066e7496be55491724d375a4158e2bcf89",
    "champ": "1f6820cc9e55fca7c54e77f7d3758de53a085cabd8a9dd3a68771a4216b427f1",
    "model": "61b3b98673b53b5ff2d3e351b68591bea1a598fa2a49fd4e452959c566f03606",
}


def assemble(source, output, write_private=False):
    data = {"version": model.VERSION}
    for key in ("champ", "arms", "paths"):
        obj = json.loads((source / key / "summary.json").read_text(encoding="utf-8"))
        payload = json.dumps(obj, allow_nan=False, sort_keys=True).encode()
        if hashlib.sha256(payload).hexdigest() != DIGESTS[key]:
            raise ValueError("Unexpected summary in " + key)
        data[key] = obj
    path = source / "model" / "inputs.csv"
    if hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != DIGESTS["model"]:
        raise ValueError("Different game archive")
    rows = read(path)
    predictions, fits = replay(rows)
    result = study(predictions)
    data["risk"] = result
    if len(predictions) != 1204 or len(rows) != 2192:
        raise ValueError("Archive coverage mismatch")
    for year in PERIODS:
        base = result[year]["low"]["base"]
        earlier = data["arms"][year]["raw"]
        if any(earlier[k] != base[k] for k in ("n", "win", "loss1", "hit", "miss")):
            raise ValueError("Different low-total cohort")
        if "joint" in result[year]:
            common = data["champ"]["all" if year == "joint" else year]["arms"]
            for group, index in (("low", 3), ("joint", 15)):
                arm1, arm2 = result[year][group]["base"], common[index]
                if any(
                    not math.isclose(arm1[k], arm2[k], abs_tol=1e-10)
                    for k in ("n", "net", "hit", "loss1", "win")
                ):
                    raise ValueError("Common-period results differ")
    for year in [*range(2021, 2027), "all"]:
        chosen = [r for r in rows if r["main"] and year in (r["year"], "all")]
        stats = data["paths"][str(year)]
        if (
            len(chosen) != stats["n"]
            or sum(r["trail"] for r in chosen) != stats["innings"]["6"]["behind"]
            or sum(r["miss"] for r in chosen) != stats["miss"]
        ):
            raise ValueError("Inning cohort mismatch")
    output.mkdir(exist_ok=True, parents=True)
    save_json(output / "t27_study.json", data)
    save_json(output / "t27_model.json", fits[2027])
    if write_private:
        export(source / "model", result, predictions, fits)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--export-private", action="store_true")
    args = parser.parse_args()
    assemble(args.source, args.output, args.export_private)
