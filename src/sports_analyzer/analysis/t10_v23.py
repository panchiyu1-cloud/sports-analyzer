"""2027 MLB half-inning shadow forecasts from the locked player and price snapshots."""

from __future__ import annotations

from collections import defaultdict

from ..models import innings23 as mc
from ..models import margin20
from . import t10_v14 as prices
from . import t10_v15 as players
from . import t10_v20 as margin


def dashboard(previous, locks, model):
    by_game = defaultdict(list)
    for v in locks:
        try:
            by_game[players._key(v)].append(v)
        except (TypeError, KeyError):
            continue
    output = []
    for r in previous:
        start = prices.instant(r.get("kickoff_utc"))
        if not start or start.year != 2027 or r.get("A") is not True or r.get("zone") != "DOG":
            continue
        row = dict(r, forecast23=None, c23=None, why23="")
        output.append(row)
        if margin._actual(r) != r.get("actual20"):
            row["actual20"] = None
        try:
            if not r.get("forecast22") or type(r.get("c20")) is not bool:
                row["why23"] = r.get("why22") or "原兩輪預測未通過檢核"
                continue
            if not model or model["league"] != "MLB" or model["year"] != start.year:
                raise ValueError("Wrong model")
            (v,) = by_game[players._key(r)]
            raw = margin._inputs(r, v, start)
            q = margin20.market(raw["fair"], raw["g"])["market_loss1"]
            original = r["forecast20"]
            if (
                q != original["market_loss1"]
                or r["signal20"] != (original["loss1"] > q)
                or r["c20"] != (r["C"] and r["signal20"])
            ):
                raise ValueError("Conflicting baseline")
            a, h = raw["mu_for"], raw["mu_against"]
            side = "home" if raw["home_flag"] else "away"
            if side == "home":
                a, h = h, a
            if a + h != r["forecast22"]["total"] or r["forecast22"]["low"] != (a + h < 8.5):
                raise ValueError("Conflicting run totals")
            p = mc.forecast(model, a, h, f"live/MLB/{r['game_pk']}")
            p.update(mc.view(p, side))
            row.update(forecast23=p, c23=bool(r["C"] and p["loss1"] > q))
        except (ArithmeticError, TypeError, KeyError, ValueError, IndexError, AttributeError):
            row["why23"] = "球員快照、盤口、原判定或半局模型未通過核對"
    return output
