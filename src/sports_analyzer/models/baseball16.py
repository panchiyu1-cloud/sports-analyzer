"""Frozen out-of-sample MLB feature transform. Only the target-side sign changes."""

from __future__ import annotations

import math
from typing import Any

VERSION = "1.6.0"
FEATURES = (
    "fip_edge",
    "xfip_edge",
    "kbb_edge",
    "split_edge",
    "split_lift",
    "pen_edge",
    "park_factor",
    "home_flag",
)
Row = dict[str, Any]


def number(x):
    return x if type(x) in (float, int) and math.isfinite(x) else None


def predict(raw: Row, side: str, zone: str, fair: float, model: Row) -> Row:
    if side not in ("home", "away") or zone not in ("DOG", "FAV") or not 0 < fair < 1:
        raise ValueError("無效的預測方向")
    other = "away" if side == "home" else "home"

    def edge(col, lower=False):
        a, b = (number(raw.get(t + "_" + col)) for t in (side, other))
        return None if a is None or b is None else b - a if lower else a - b

    fip, pen = edge("fip", True), edge("pen_load", True)
    split, long = edge("split_ops"), edge("long_ops")
    if any((number(raw.get(t + "_split_n")) or 0) < 7 for t in ("home", "away")):
        split = None
    lift = None if split is None or long is None else split - long
    vector = [
        fip,
        edge("xfip", True),
        edge("kbb"),
        split,
        lift,
        pen,
        number(raw.get("park_factor")),
        int(side == "home"),
    ]
    result = dict(fip=fip, pen=pen, split=split, C=None, D=None, E=None, prob=None)
    if fip is not None and pen is not None:
        result["C"] = fip > 0 and pen > 0
        if split is not None:
            result["D"] = result["C"] and split > 0
    if None in vector or vector[6] <= 0:
        return result
    if (
        model["version"] != VERSION
        or tuple(model["features"]) != FEATURES
        or model["through"] != 2023
    ):
        raise ValueError("模型規格不符")
    m = model[zone]
    logodds = math.log(fair / (1 - fair)) + m["beta"][0]
    for v, mu, sd, beta in zip(vector, m["mean"], m["sd"], m["beta"][1:], strict=True):
        logodds += max(-4, min(4, (v - mu) / sd)) * beta
    prob = 1 / (1 + math.exp(-logodds))
    result.update(prob=prob, E=prob >= m["cut"] - 1e-9)
    return result
