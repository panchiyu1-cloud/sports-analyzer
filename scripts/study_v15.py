"""Time-split T-10 v1.5 study on one complete pregame observation per game.

Input columns are listed below. No thresholds or model parameters are fitted here.
G and all four pregame flags must be fixed upstream, before consulting outcomes.
An observed failure and unknown data are distinct. Incomplete games belong in
the caller's exclusion audit, never silently in the control group.

Example: python scripts/study_v15.py scored.csv --out study.json
"""

from __future__ import annotations

import argparse
import json
import math
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import t

FLAGS = {"sp": "先發", "pen": "牛棚", "bat": "打線", "mc": "模擬"}
RULES = tuple(keys for size in range(5) for keys in combinations(FLAGS, size))
SPLIT = "2024-01-01"
Row = dict[str, Any]


def _validate(df: pd.DataFrame) -> pd.DataFrame:
    required = ["game_id", "date", "zone", "g", "fair", "price", "hit", *FLAGS, "prob"]
    if not set(required).issubset(df.columns):
        raise ValueError(f"Missing columns: {sorted(set(required) - set(df.columns))}")
    data = df[required].copy()
    if data.empty or data.isna().any().any():
        raise ValueError("Only complete pregame records are eligible")
    game_id = data["game_id"].astype(str).str.strip()
    if game_id.eq("").any() or game_id.duplicated().any():
        raise ValueError("Expected one row per game_id")
    dates = pd.to_datetime(data["date"], format="%Y-%m-%d", errors="raise")
    if dates.isna().any() or not dates.dt.year.between(2021, 2025).all():
        raise ValueError("Expected 2021–2025 dates")
    data["date"] = dates.dt.strftime("%Y-%m-%d")
    for key in ("hit", *FLAGS):
        if not data[key].isin([0, 1]).all():
            raise ValueError(f"{key} must be boolean or 0/1")
        data[key] = data[key].astype(bool)
    for key in ("g", "fair", "price", "prob"):
        data[key] = pd.to_numeric(data[key], errors="raise").astype(float)
        if not np.isfinite(data[key]).all():
            raise ValueError(f"{key} must be finite")
    if not data["price"].gt(1).all():
        raise ValueError("Decimal price must exceed 1")
    for key in ("prob", "fair"):
        if not data[key].between(0, 1).all():
            raise ValueError(f"{key} probabilities must be in [0, 1]")
    pos = data["zone"].eq("FAV") & data["g"].between(0.06, 1)
    neg = data["zone"].eq("DOG") & data["g"].between(-1, -0.06)
    if not (pos | neg).all():
        raise ValueError("Only G >= +6pp FAV and G <= -6pp DOG are eligible")
    data["roi"] = data["hit"].astype(float) * data["price"] - 1.0
    return data.sort_values(["date", "game_id"]).reset_index(drop=True)


def _ok(n: int, wins: int, days: int) -> bool:
    return n >= 50 and days >= 30 and min(wins, n - wins) >= 10


def _difference(x: float | None, y: float | None) -> float | None:
    return x - y if x is not None and y is not None else None


def _estimate(
    value: float | None, influence: np.ndarray, degrees: int, valid: bool
) -> tuple[float | None, float | None, float | None]:
    """Pointwise 95% interval and two-sided p using independent day clusters."""
    if value is None or degrees < 1 or not valid:
        return None, None, None
    # Summing influence *before* squaring retains same-day covariance.
    g = len(influence)
    se = math.sqrt(float(influence @ influence) * g / (g - 1))
    if se < 1e-12:
        return None, None, None
    width = float(t.ppf(0.975, degrees)) * se
    p = float(2 * t.sf(abs(value) / se, degrees))
    return value - width, value + width, p


def _summary(part: pd.DataFrame) -> Row:
    n = len(part)
    wins = int(part["hit"].sum())
    days = int(part["date"].nunique())
    return {
        "n": n,
        "wins": wins,
        "days": days,
        "valid": _ok(n, wins, days),
        **{k: float(part[k].mean()) if n else None for k in ("hit", "roi", "fair", "prob")},
    }


def _scores(part: pd.DataFrame, field: str, mean: float | None) -> pd.Series:
    if mean is None:
        return pd.Series(dtype=float)
    scores = (part[field].astype(float) - mean) / len(part)
    return scores.groupby(part["date"]).sum()


def _compare(data: pd.DataFrame, keys: tuple[str, ...], base: Row, dev: bool) -> Row:
    chosen = data[list(keys)].all(axis=1)
    passed, failed = data[chosen], data[~chosen]
    a, b = _summary(passed), _summary(failed)
    row = dict(a)
    row["coverage"] = a["n"] / len(data) if len(data) else None
    row["valid"] = a["valid"] and (not keys or b["valid"])
    for k in ("n", "wins", "days", "hit", "roi"):
        row[k + "_other"] = b[k]
    for field in ("hit", "roi"):
        row["base_" + field] = base[field]
        row["lift_" + field] = _difference(a[field], base[field])
        delta = _difference(a[field], b[field])
        row["delta_" + field] = delta
        if dev:
            continue
        first = _scores(passed, field, a[field])
        lo, hi, p = _estimate(a[field], first.to_numpy(), a["days"] - 1, a["valid"])
        if field == "hit" and lo is not None:
            lo, hi = max(0.0, lo), min(1.0, hi)
        row[field + "_lo"], row[field + "_hi"] = lo, hi
        if field == "roi":
            row["p_profit"] = p if row["valid"] and keys else None
        second = _scores(failed, field, b[field])
        influence = first.subtract(second, fill_value=0).to_numpy()
        df = min(a["days"], b["days"]) - 1
        lo, hi, p = _estimate(delta, influence, df, row["valid"])
        row["delta_" + field + "_lo"], row["delta_" + field + "_hi"] = lo, hi
        row["p_" + field] = p
    return row


def _holm(rows: list[Row], key: str) -> None:
    """Adjust one prespecified family, retaining underpowered tests as p=1 slots."""
    running = 0.0
    for i, row in enumerate(sorted(rows, key=lambda r: 1 if r[key] is None else r[key])):
        if row[key] is not None:
            running = min(1.0, max(running, (len(rows) - i) * row[key]))
            row[key] = running


def _calibration(data: pd.DataFrame, zone: str) -> Row:
    """Compare both forecasts on exactly the same games. Lower Brier is better."""
    part = data if zone == "ALL" else data[data["zone"] == zone]
    row = _summary(part)
    result = {k: row[k] for k in ("n", "hit", "fair", "prob")}
    result["zone"] = zone
    for name, key in (("mc", "prob"), ("market", "fair")):
        result["brier_" + name] = (
            float(((part[key] - part["hit"].astype(float)) ** 2).mean()) if len(part) else None
        )
    return result


def _annual(year: pd.DataFrame, keys: tuple[str, ...], base: Row) -> Row:
    selected = _summary(year[year[list(keys)].all(axis=1)])
    return {
        **{k: selected[k] for k in ("n", "wins", "hit", "roi")},
        **{"base_" + k: base[k] for k in ("n", "hit", "roi")},
    }


def evaluate(df: pd.DataFrame) -> Row:
    """Return a JSON-safe report. The validation period alone is used for inference.

    ROI is the mean net return per one unit at decimal closing odds. Lift compares
    against the full eligible zone, but significance uses the disjoint complement.
    Each endpoint has its own Holm family of 30 nonempty rule combinations across
    both directions. Baselines are descriptive. Positive flags also require a
    well-supported, same-direction effect in the earlier period.
    """
    data = _validate(df)
    dev, held = data[data.date < SPLIT], data[data.date >= SPLIT]
    rows: list[Row] = []
    for zone in ("FAV", "DOG"):
        train, test = dev[dev.zone == zone], held[held.zone == zone]
        dev_base, base = _summary(train), _summary(test)
        years = {y: test[test.date.str.startswith(y)] for y in ("2024", "2025")}
        year_base = {y: _summary(part) for y, part in years.items()}
        for keys in RULES:
            row = {
                "zone": zone,
                "key": "_".join(keys) or "base",
                "label": "＋".join(FLAGS[k] for k in keys) or "原始 G",
                **_compare(test, keys, base, False),
            }
            early = _compare(train, keys, dev_base, True)
            for k in ("n", "wins", "hit", "roi", "delta_hit", "delta_roi", "valid"):
                row["dev_" + k] = early[k]
            for y, part in years.items():
                row["year" + y] = _annual(part, keys, year_base[y])
            rows.append(row)
    tests = [r for r in rows if r["key"] != "base"]
    for target, measure in (("hit", "delta_hit"), ("roi", "delta_roi"), ("profit", "roi")):
        _holm(tests, "p_" + target)
        for row in rows:
            p = row["p_" + target]
            row["confirmed_" + target] = bool(
                row["valid"]
                and row["dev_valid"]
                and p is not None
                and p < 0.05
                and row[measure] > 0
                and row["dev_" + measure] > 0
            )
    return {
        "start": held.date.min() if len(held) else None,
        "end": held.date.max() if len(held) else None,
        "dev_start": dev.date.min() if len(dev) else None,
        "dev_end": dev.date.max() if len(dev) else None,
        "n": len(held),
        "dev_n": len(dev),
        "rows": rows,
        "calibration": [_calibration(held, z) for z in ("FAV", "DOG", "ALL")],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scored", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = evaluate(pd.read_csv(args.scored))
    args.out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
