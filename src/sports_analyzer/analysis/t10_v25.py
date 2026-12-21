"""Append observational 2027 tags to locked MLB games. No changes to operational selections."""

from __future__ import annotations

from collections import defaultdict

from ..models import away25, margin20
from . import t10_v14 as prices
from . import t10_v15 as players
from . import t10_v20 as prior


def dashboard(previous, locks, fit):
    grouped = defaultdict(list)
    for lock in locks:
        try:
            grouped[players._key(lock)].append(lock)
        except (TypeError, KeyError, AttributeError):
            continue
    games = []
    for r in previous:
        start = prices.instant(r.get("kickoff_utc"))
        if (
            not start
            or start.year != 2027
            or r.get("A") is not True
            or r.get("zone") != "DOG"
            or not r.get("away")
            or r.get("team") != r["away"]
        ):
            continue
        row = dict(r, forecast25=None, why25="")
        games.append(row)
        if prior._actual(r) != r.get("actual20"):
            row["actual20"] = None
        try:
            (lock,) = grouped[players._key(r)]
            raw = prior._inputs(r, lock, start)
            prob = away25.predict(raw, fit, start.year)
            low = raw["mu_for"] + raw["mu_against"] < 8.5
            q = margin20.market(raw["fair"], raw["g"])["market_loss1"]
            joint = None
            if r.get("forecast24"):
                old, new = r["forecast20"], r["forecast24"]["both"]
                if not (
                    old["market_loss1"] == q
                    and prior._number(old["loss1"])
                    and prior._number(new["loss1"])
                    and 0 <= old["loss1"] <= 1
                    and 0 <= new["loss1"] <= 1
                    and r["forecast22"]["total"] == raw["mu_for"] + raw["mu_against"]
                    and r["forecast22"]["low"] is low
                    and r["signal20"] is (old["loss1"] > q)
                    and r["c20"] is (r["C"] and old["loss1"] > q)
                    and r["c24"] is (r["C"] and new["loss1"] > q)
                    and r["agree24"] is (r["c20"] and r["c24"])
                ):
                    raise ValueError("Inconsistent earlier forecasts")
                joint = r["agree24"] and low
            price = r.get("intl_price")
            edge = prob * price - 1 if prior._number(price) and price > 1 else None
            row.update(
                forecast25=dict(
                    cover=prob,
                    edge=edge,
                    total=raw["mu_for"] + raw["mu_against"],
                    low=low,
                    cLow=r["C"] and low,
                    intersection=joint,
                    priced=(r["C"] and edge >= 0.03) if edge is not None else None,
                )
            )
        except (AttributeError, KeyError, IndexError, ValueError, TypeError, ArithmeticError):
            row["why25"] = "缺少唯一賽前鎖定、球員資料或版本核對未通過"
    return games
