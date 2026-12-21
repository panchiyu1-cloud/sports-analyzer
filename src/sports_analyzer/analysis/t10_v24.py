"""Compare v2.3 and v2.4 at the same 2027 pregame lock. Existing alerts are independent."""

from __future__ import annotations

from collections import defaultdict

from ..models import dynamic24 as model
from ..models import margin20
from . import t10_v14 as prices
from . import t10_v15 as players
from . import t10_v20 as margin


def dashboard(previous, locks, bases, models):
    by_key = defaultdict(list)
    for lock in locks:
        try:
            by_key[players._key(lock)].append(lock)
        except (TypeError, KeyError, AttributeError):
            continue
    output = []
    for r in previous:
        start = prices.instant(r.get("kickoff_utc"))
        if not start or start.year != 2027 or r.get("zone") != "DOG" or r.get("A") is not True:
            continue
        row = dict(r, forecast24=None, c24=None, agree24=None, why24="")
        output.append(row)
        if margin._actual(r) != r.get("actual20"):
            row["actual20"] = None
        try:
            if not r.get("forecast23") or type(r.get("c23")) is not bool:
                row["why24"] = r.get("why23") or "缺少前版賽前預測"
                continue
            (v,) = by_key[players._key(r)]
            features = margin._inputs(r, v, start)
            side = "home" if features["home_flag"] else "away"
            opp = "away" if side == "home" else "home"
            old = r["forecast23"]
            q = margin20.market(features["fair"], features["g"])["market_loss1"]
            p = model.vector(old, side)
            a, h = features["mu_for"], features["mu_against"]
            if side == "home":
                a, h = h, a
            if (
                r["c23"] != (r["C"] and p["loss1"] > q)
                or old["loss1"] != p["loss1"]
                or old["cover"] != p["cover"]
                or old["win"] != p["win"]
                or old["draw"] != 0
                or r["forecast20"]["market_loss1"] != q
                or r["signal20"] != (r["forecast20"]["loss1"] > q)
                or r["c20"] != (r["C"] and r["forecast20"]["loss1"] > q)
                or a + h != r["forecast22"]["total"]
            ):
                raise ValueError("Inconsistent source")
            fit, b = bases["MLB"], models["MLB"]
            c = b["price"][side]
            if (
                fit["league"] != "MLB"
                or fit["year"] != start.year
                or c["league"] != "MLB"
                or c["source"] != "mlb"
                or c["year"] != start.year
                or c["side"] != side
                or not c["last"].startswith("2026-")
                or c["n"] < 100
            ):
                raise ValueError("Wrong conditional model")
            pred = model.forecast(b["sim"], fit, a, h, f"live/MLB/{r['game_pk']}")
            dyn = model.vector(pred, side)
            final = model.calibrate(dyn, c["dyn"])
            estimates = dict(
                base=p,
                cal=model.calibrate(p, c["base"]),
                dyn=dyn,
                both=final,
                early=pred[opp + "_early"],
                third=pred[opp + "_third"],
            )
            flag = bool(r["C"] and final["loss1"] > q)
            row.update(forecast24=estimates, c24=flag, agree24=bool(flag and r["c20"]))
        except (ArithmeticError, TypeError, KeyError, ValueError, IndexError, AttributeError):
            row["why24"] = "原始鎖定、主客方向、模型年度或校準參數無法核對"
    return output
