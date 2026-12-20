"""Prior-day MLB platoon OPS and prior-three-season Retrosheet run environment.

Use byDateRange + sitCodes: the MLB statSplits leaderboard ignores endDate.
The live source can differ from the replay in official scoring corrections and
resumed games. Both use the same shrinkage, order weights and sample floors.
A missing live handedness line is never inferred from an empty player record.
No calls on the odds allowance. One shared leaderboard per season and a single
pitcher metadata lookup per pair, with bounded batch waits.
"""

from __future__ import annotations

import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from threading import Lock

from ..config import DATA_DIR
from ..fetch.mlb import BASE_URL
from ..fetch.players15 import BAD_DATA, _batch, _integer

FIELDS = (
    "stats,type,displayName,group,totalSplits,splits,season,split,stat,player,id,gameType,"
    "code,plateAppearances,totalBases,atBats,sacFlies,hitByPitch,hits,baseOnBalls"
)
_KEYS = (
    "plateAppearances",
    "hits",
    "atBats",
    "baseOnBalls",
    "hitByPitch",
    "sacFlies",
    "totalBases",
)
_LOCK = Lock()
_HISTORY: dict[date, dict] = {}


@lru_cache(maxsize=1)
def _parks() -> dict:
    return json.loads((DATA_DIR / "mlb16_parks.json").read_text(encoding="utf8"))["seasons"]


def _park(out: dict, year: int, home_id: int, venue_id: int | None) -> None:
    try:
        row = _parks()[str(year)][f"{home_id}/{venue_id}"]
        if (
            not math.isfinite(row["factor"])
            or row["factor"] <= 0
            or min(row["home_n"], row["road_n"]) < 60
        ):
            raise ValueError()
        out.update(
            park_factor=row["factor"],
            park_site=row["site"],
            park_home_n=row["home_n"],
            park_road_n=row["road_n"],
            park_last_year=year - 1,
        )
    except (*BAD_DATA, OSError):
        out["reasons"].append("主隊與場地未匹配，或前三季球場樣本不足")


def _query(year: int, end: date) -> tuple[str, dict]:
    return f"{BASE_URL}/stats", {
        "stats": "byDateRange",
        "group": "hitting",
        "season": year,
        "playerPool": "ALL",
        "gameType": "R",
        "limit": 5000,
        "sportIds": 1,
        "sitCodes": "vl,vr",
        "startDate": f"{year}-03-01",
        "endDate": min(end, date(year, 11, 30)).isoformat(),
        "fields": FIELDS,
    }


def _board(payload: dict, year: int) -> dict:
    (block,) = payload["stats"]
    if (
        block["group"]["displayName"] != "hitting"
        or block["type"]["displayName"] != "byDateRange"
        or len(block["splits"]) != block["totalSplits"]
        or not block["splits"]
    ):
        raise ValueError("incomplete split leaderboard")
    board = {}
    for row in block["splits"]:
        hand = {"vl": "L", "vr": "R"}[row["split"]["code"]]
        player = _integer(row["player"]["id"])
        key = player, hand
        if (
            not player
            or int(row["season"]) != year
            or row.get("gameType", "R") != "R"
            or key in board
        ):
            raise ValueError("unexpected season, game type or duplicate split")
        pa, hits, ab, bb, hbp, sf, tb = (_integer(row["stat"][k]) for k in _KEYS)
        if hits > ab or not hits <= tb <= 4 * hits or ab + bb + hbp + sf > pa:
            raise ValueError("inconsistent splits")
        board[key] = (pa, hits + bb + hbp, ab + bb + hbp + sf, tb, ab)
    return board


def _sum(lines):
    return tuple(map(sum, zip(*lines, strict=True)))


def _stats(day: date, deadline: float) -> dict:
    """Shared, single-flight cache for successful slates only."""
    if day in _HISTORY:
        return _HISTORY[day]
    end = day - timedelta(days=1)
    queries = {str(y): _query(y, end) for y in range(day.year - 2, day.year + 1)}
    data = _fetch(queries, deadline)
    rows = {}
    for y in queries:
        for key, line in _board(data[y], int(y)).items():
            rows.setdefault(key, []).append(line)
    if len(_HISTORY) >= 4:
        _HISTORY.pop(next(iter(_HISTORY)))
    _HISTORY[day] = {key: _sum(lines) for key, lines in rows.items()}
    return _HISTORY[day]


def _fetch(queries: dict, deadline: float) -> dict:
    pool = ThreadPoolExecutor(max_workers=len(queries))
    try:
        return _batch(pool, queries, deadline)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


@lru_cache(maxsize=48)
def _hands(day: date, home: int, away: int) -> dict:
    args = {"personIds": f"{home},{away}", "fields": "people,id,pitchHand,code"}
    people = _fetch({"hands": (f"{BASE_URL}/people", args)}, time.monotonic() + 8)["hands"][
        "people"
    ]
    hands = {p["id"]: p["pitchHand"]["code"] for p in people}
    if len(people) != 2 or set(hands) != {home, away} or set(hands.values()) - {"L", "R"}:
        raise ValueError("unconfirmed pitcher hand")
    return hands


def _lineup(stats: dict, order: list[int], hand: str) -> tuple[float, float, list[int]]:
    pa_by_slot = []
    split = overall = 0.0
    for i, player in enumerate(order):
        own = stats[player, hand]
        all_lines = [stats[player, h] for h in ("L", "R") if (player, h) in stats]
        _, ob, obd, tb, ab = _sum(all_lines)
        base_ob = (ob + 32) / (obd + 100)
        base_slg = (tb + 36.9) / (ab + 90)
        pa, ob, obd, tb, ab = own
        pa_by_slot.append(pa)
        weight = (1.12 - 0.03 * i) / 9
        split += weight * ((ob + 200 * base_ob) / (obd + 200) + (tb + 180 * base_slg) / (ab + 180))
        overall += weight * (base_ob + base_slg)
    return split, overall, pa_by_slot


def bats(
    day: str,
    home_id: int,
    away_id: int,
    home_sp: int,
    away_sp: int,
    home_order: list[int],
    away_order: list[int],
    venue_id: int | None,
) -> dict:
    """Take the confirmed MLB team, starter, batting order and venue IDs."""
    out = dict(
        home_split_ops=None,
        away_split_ops=None,
        home_long_ops=None,
        away_long_ops=None,
        park_factor=None,
        reasons=[],
    )
    try:
        target = date.fromisoformat(day)
        if (
            target > datetime.now(UTC).date()
            or target <= date(target.year, 3, 1)
            or home_id == away_id
            or not _integer(home_id)
            or not _integer(away_id)
        ):
            raise ValueError()
    except BAD_DATA:
        out["reasons"].append("打線日期或隊伍無效")
        return out
    _park(out, target.year, home_id, venue_id)
    try:
        if (
            home_sp == away_sp
            or not _integer(home_sp)
            or not _integer(away_sp)
            or any(
                len(line) != 9 or not all(_integer(p) for p in line)
                for line in (home_order, away_order)
            )
            or len(set(home_order) | set(away_order)) != 18
            or home_sp in away_order
            or away_sp in home_order
        ):
            raise ValueError()
    except BAD_DATA:
        out["reasons"].append("兩隊先發投手或九棒名單不完整")
        return out

    # Start the pair lookup before the three league queries. The lock covers
    # only the shared history; concurrent games still fetch pitcher hands.
    pool = ThreadPoolExecutor(max_workers=1)
    hands_job = pool.submit(_hands, target, home_sp, away_sp)
    deadline = time.monotonic() + 9
    try:
        if not _LOCK.acquire(timeout=8):
            raise TimeoutError
        try:
            stats = _stats(target, deadline)
        finally:
            _LOCK.release()
        hands = hands_job.result(timeout=max(0, deadline - time.monotonic()))
    except (*BAD_DATA, OSError):
        out["reasons"].append("MLB 投手手別或分拆打擊統計缺漏或逾時")
        return out
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    out.update(
        home_sp_hand=hands[home_sp],
        away_sp_hand=hands[away_sp],
        split_through=(target - timedelta(days=1)).isoformat(),
        split_first_year=target.year - 2,
    )
    for side, label, order, hand in (
        ("home", "主", home_order, hands[away_sp]),
        ("away", "客", away_order, hands[home_sp]),
    ):
        try:
            split, overall, pa = _lineup(stats, order, hand)
        except BAD_DATA:
            out["reasons"].append(f"{label}隊打者缺對手先發手別的打擊紀錄")
            continue
        n = sum(x >= 30 for x in pa)
        out[side + "_pa_by_slot"] = pa
        out[side + "_split_n"] = n
        out[side + "_split_pa"] = sum(pa)
        if n < 7:
            out["reasons"].append(f"{label}隊對該手別達 30 打席者不足七人")
            continue
        out[side + "_split_ops"] = split
        out[side + "_long_ops"] = overall
    return out
