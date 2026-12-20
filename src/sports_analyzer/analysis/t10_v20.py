"""Replay the 2027 MLB DOG margin forecast from the original pregame locks."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any

from ..models import margin20
from . import t10_v14 as prices
from . import t10_v15 as players

Row = dict[str, Any]
YEAR = 2027


def _number(x: Any) -> bool:
    return type(x) in (int, float) and math.isfinite(x)


def _on_time(r: Row, v: Row, start: datetime) -> bool:
    a, b, first, last = (
        prices.instant(r.get(k)) for k in ("first_at", "intl_at", "observed_a", "observed_b")
    )
    feed, fetched, seen = (prices.instant(v.get(k)) for k in ("feed_at", "observed_at", "seen"))
    return (
        all((a, b, first, last, feed, fetched, seen))
        and a <= first < b <= fetched <= seen <= last < start
        and feed <= fetched
        and (b - a).total_seconds() >= 120
        and (last - first).total_seconds() >= 120
        and all(prices.window((start - t).total_seconds()) == "A" for t in (a, first))
        and all(prices.window((start - t).total_seconds()) == "B" for t in (b, last))
    )


def _inputs(r: Row, v: Row, start: datetime) -> Row:
    """Only pregame fields cross the boundary into the fitted model."""
    if (
        v.get("locked") is not True
        or v.get("version") != "1.5.0"
        or v.get("status") != "ready"
        or type(r.get("B")) is not bool
    ):
        raise ValueError("缺少兩輪已鎖定的球員資料")
    side = v.get("side")
    other = "away" if side == "home" else "home"
    if (
        not r.get("game_pk")
        or not r.get("home")
        or not r.get("away")
        or r["home"] == r["away"]
        or side not in ("home", "away")
        or r[side] != r.get("team")
        or v.get("fav") != other
        or v.get("zone") != "DOG"
        or not all(_number(r.get(k)) for k in ("fair", "g", "g_first"))
        or not 0 < r["fair"] < 1
        or not 0.5 < r["fair"] + r["g"] < 1
        or r["g_first"] < -0.5
        or any(prices.zone(r[k]) != "DOG" for k in ("g", "g_first"))
        or v.get("fair") != r["fair"]
        or v.get("g") != r["g"]
    ):
        raise ValueError("兩輪冷門方向或機率不符")
    if type(r.get("C")) is not bool or not all(_number(r.get(k)) for k in ("fip", "pen")):
        raise ValueError("缺少兩輪先發或牛棚資料")
    if r["C"] != (r["fip"] > 0 and r["pen"] > 0):
        raise ValueError("先發與牛棚優勢和原始判定不符")
    if v.get("phase") != "B" or v.get("intl_at") != r.get("intl_at") or not _on_time(r, v, start):
        raise ValueError("報價與球員快照時間不符或間隔不足")
    sim = v["model"]
    through = sim.get("trained_through")
    if (
        type(through) is not int
        or not 0 < through < YEAR
        or (start.date() - date.fromisoformat(v["as_of"])).days not in (1, 2)
    ):
        raise ValueError("球員統計日期或訓練年度不符")
    team, opponent = sim[side], sim[other]
    if not all(
        _number(t.get("runs"))
        and 1 <= t["runs"] <= 12
        and _number(t.get("ops"))
        and 0 <= t["ops"] <= 5
        for t in (team, opponent)
    ):
        raise ValueError("缺少有效的預期得分或打線 OPS")
    return dict(
        g=r["g"],
        fair=r["fair"],
        home_flag=int(side == "home"),
        mu_for=team["runs"],
        mu_against=opponent["runs"],
        fip=r["fip"],
        pen=r["pen"],
        ops=team["ops"] - opponent["ops"],
    )


def _actual(r: Row) -> str | None:
    """v1.4 supplies verified final scores (away–home, including extra innings)."""
    score, hit = r.get("score"), r.get("hit")
    if (
        type(hit) is not bool
        or not isinstance(score, str)
        or not re.fullmatch(r"[0-9]{1,3}–[0-9]{1,3}", score)
    ):
        return None
    team = r.get("team")
    if not team or team not in (r.get("home"), r.get("away")) or r.get("home") == r.get("away"):
        return None
    away, home = map(int, score.split("–"))
    margin = home - away if team == r.get("home") else away - home
    if not margin or hit != (margin >= -1):
        return None
    if margin > 0:
        return "win1" if margin == 1 else "win2"
    return "loss1" if margin == -1 else "loss2"


def dashboard(t16: list[Row], t15: list[Row], model: Row) -> list[Row]:
    """Preserve unavailable rows for auditing. No TW prices or outcomes enter predict."""
    players_by_game = defaultdict(list)
    for v in t15:
        try:
            players_by_game[players._key(v)].append(v)
        except (KeyError, TypeError):
            continue

    out = []
    for r in t16:
        start = prices.instant(r.get("kickoff_utc"))
        if not start or start.year != YEAR or r.get("zone") != "DOG" or r.get("A") is not True:
            continue
        row = dict(
            r,
            ready20=False,
            why20="",
            forecast20=None,
            residual20=None,
            edge20=None,
            actual20=_actual(r),
        )
        out.append(row)
        try:
            if (
                model.get("version") != margin20.VERSION
                or model.get("year") != YEAR
                or model.get("through") != YEAR - 1
            ):
                raise ValueError("分差模型版本或訓練年度不符")
            matches = players_by_game.get(players._key(r), [])
            if len(matches) != 1:
                raise ValueError("找不到唯一相符的球員快照")
            raw = _inputs(r, matches[0], start)
            forecast = margin20.predict(raw, model)
            residual = forecast["loss1"] - forecast["market_loss1"]
            price = r.get("intl_price")
            edge = forecast["cover"] * price - 1 if _number(price) and price > 1 else None
            row.update(ready20=True, forecast20=forecast, residual20=residual, edge20=edge)
        except ValueError as exc:
            row["why20"] = str(exc) if not str(exc).isascii() else "分差模型輸入無效"
        except (KeyError, TypeError, AttributeError, IndexError, ArithmeticError):
            row["why20"] = "缺少有效的賽前資料或模型參數"
    return out
