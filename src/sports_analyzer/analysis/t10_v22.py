"""Use locked MLB inputs; never treat a missing forecast as a negative test."""

from __future__ import annotations

from collections import defaultdict

from ..models import lowscore22
from . import t10_v14 as prices
from . import t10_v15 as players
from . import t10_v20 as margin


def dashboard(t21, t15, fit):
    by_key = defaultdict(list)
    for v in t15:
        try:
            by_key[players._key(v)].append(v)
        except (TypeError, KeyError):
            continue
    output = []
    for r in t21:
        start = prices.instant(r.get("kickoff_utc"))
        if not start or start.year != 2027 or r.get("A") is not True or r.get("zone") != "DOG":
            continue
        row = dict(r, forecast22=None, why22="", c20=None, actual_low=None)
        output.append(row)
        if margin._actual(r) is not None and margin._actual(r) == r.get("actual20"):
            row["actual_low"] = sum(map(int, r["score"].split("–"))) <= 8
        else:
            row["actual20"] = None
        try:
            if not r.get("ready20") or type(r.get("signal20")) is not bool:
                row["why22"] = r.get("why20") or "未取得原一分敗判定"
                continue
            if not fit or fit.get("year") != start.year:
                row["why22"] = "缺當季低分模型"
                continue
            (v,) = by_key[players._key(r)]
            raw = margin._inputs(r, v, start)
            forecast = lowscore22.predict(raw, fit)
            if r["signal20"] != (r["forecast20"]["loss1"] > r["forecast20"]["market_loss1"]):
                raise ValueError("Contradictory v2.0 result")
            row.update(forecast22=forecast, c20=bool(r["C"] and r["signal20"]))
        except (AttributeError, TypeError, ValueError, IndexError, KeyError, ArithmeticError):
            row["why22"] = "賽前紀錄、方向或參數不符"
    return output
