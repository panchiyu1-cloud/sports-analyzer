"""Same-book MLB underdog ML and +1.5 pairs alongside the frozen v2.1 model.

Prices are read only from the original observation selected by v1.4. No later
price, consensus fair probability or score can supply a missing moneyline.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from ..models import upset21
from . import flow18
from . import t10_v14 as prices
from . import t10_v15 as players
from . import t10_v20 as margin

Row = dict[str, Any]
YEAR = 2027
_BAD = (KeyError, ValueError, TypeError, AttributeError, IndexError, ArithmeticError)


def _index(rows: list[Row]):
    grouped = defaultdict(list)
    for r in rows:
        try:
            grouped[players._key(r)].append(r)
        except _BAD:
            continue
    return grouped


def _pair(row: Row, base: Row, start: datetime) -> Row:
    """Audit a raw two-way quote against both the v1.4 lock and v2.0 row."""
    if (
        base.get("scope") != "v1.4"
        or base.get("both") is not True
        or not base.get("target")
        or base.get("zone") != "DOG"
        or any(
            row.get(k) != base.get(k)
            for k in ("first_at", "intl_at", "team", "g", "g_first", "intl_book", "intl_price")
        )
        or not margin._number(row.get("intl_price"))
        or row["intl_price"] <= 1
        or not row.get("intl_book")
        or not margin._number(base.get("c"))
        or row.get("fair") != 1 - base["c"]
    ):
        raise ValueError("未取得相符的後窗受讓報價")
    lock = base.get("paired21")
    if not lock:
        raise ValueError("後窗受讓來源缺唯一且可核對的原始兩盤報價")
    if (
        players._key(lock) != players._key(row)
        or not lock.get("event_id")
        or lock["event_id"] != base.get("first_event21")
        or lock.get("intl_at") != row.get("intl_at")
        or lock["offer"].get("book") != row["intl_book"]
    ):
        raise ValueError("賽事、後窗時刻或莊家不一致")
    first = prices.instant(row.get("first_at"))
    observed = prices.instant(lock.get("intl_at"))
    seen = prices.instant(lock.get("seen"))
    if not (
        first
        and observed
        and seen
        and first < observed <= seen < start
        and (observed - first).total_seconds() >= 120
        and prices.window((start - first).total_seconds()) == "A"
        and prices.window((start - observed).total_seconds()) == "B"
        and prices.window((start - seen).total_seconds()) == "B"
    ):
        raise ValueError("國際兩輪時間不符")
    quote = flow18._quote(lock["offer"], observed, start)
    if "reason" in quote:
        raise ValueError(quote["reason"])
    dog = int(quote["fav"] == "home")
    if (
        quote["fav"] != base.get("fav")
        or row.get("team") != row[("home", "away")[dog]]
        or quote["rl"][dog] != row["intl_price"]
    ):
        raise ValueError("同莊熱門方向或受讓報價不符")
    return dict(
        ml_price=quote["ml"][dog],
        ml_event_id=lock["event_id"],
        ml_updated=quote["ml_updated"],
        rl_updated=quote["rl_updated"],
        ml_fresh=quote["fresh"],
    )


def _reason(exc: Exception, fallback: str) -> str:
    return str(exc) if isinstance(exc, ValueError) and not str(exc).isascii() else fallback


def dashboard(t20: list[Row], t14: list[Row], t15: list[Row], model: Row) -> list[Row]:
    """Keep unpriced and incomplete games. The two checks are independent."""
    prices_by_game, players_by_game = _index(t14), _index(t15)
    out = []
    for r in t20:
        start = prices.instant(r.get("kickoff_utc"))
        if not start or start.year != YEAR or r.get("zone") != "DOG" or r.get("A") is not True:
            continue
        residual = r.get("residual20")
        signal = residual > 0 if r.get("ready20") is True and margin._number(residual) else None
        row = dict(
            r,
            signal20=signal,
            ml_price=None,
            ml_why="",
            ml_event_id=None,
            ml_updated=None,
            rl_updated=None,
            ml_fresh=None,
            ready21=False,
            why21="",
            forecast21=None,
        )
        out.append(row)
        try:
            locks = prices_by_game.get(players._key(r), [])
            if len(locks) != 1:
                raise ValueError("找不到唯一相符的國際盤紀錄")
            row.update(_pair(r, locks[0], start))
        except _BAD as exc:
            row["ml_why"] = _reason(exc, "缺少有效的同莊獨贏原始報價")
        try:
            if (
                model.get("version") != upset21.VERSION
                or type(model.get("year")) is not int
                or type(model.get("through")) is not int
                or model["year"] != YEAR
                or model["through"] != YEAR - 1
            ):
                raise ValueError("主客場模型版本或訓練年度不符")
            matches = players_by_game.get(players._key(r), [])
            if len(matches) != 1:
                raise ValueError("找不到唯一相符的球員快照")
            raw = margin._inputs(r, matches[0], start)
            forecast = upset21.predict(raw, model)
            row.update(ready21=True, forecast21=forecast)
        except _BAD as exc:
            row["why21"] = _reason(exc, "主客場模型資料或參數無效")
    return out
