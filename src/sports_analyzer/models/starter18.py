"""Last five regular-season starts, strictly before the MLB official game day.

Use total runs charged, not earned runs. Reconcile the individual game log
with the separate date-range totals and the MLB calendar. A suspended, open
or ambiguous start in the last five invalidates the signal, rather than
silently substituting an older start. No target-game results are queried.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from threading import Lock

from ..fetch.mlb import BASE_URL
from ..fetch.players15 import BAD_DATA, SIDES, _get, _integer

_TIMEOUT = 9.0
_LOCK = Lock()
_LOG = (
    "stats,totalSplits,type,displayName,group,splits,season,date,stat,"
    "gamesStarted,gamesPitched,runs,earnedRuns,player,id,game,gamePk,gameType,sport"
)
_CAL = (
    "totalGames,dates,date,games,gamePk,gameType,officialDate,status,"
    "abstractGameState,detailedState,resumeDate,resumedFrom"
)
_COUNTS = ("gamesStarted", "gamesPitched", "runs", "earnedRuns")


def _params(day: date) -> dict:
    return dict(
        sportId=1,
        gameType="R",
        startDate=(day - timedelta(days=365)).isoformat(),
        endDate=(day - timedelta(days=1)).isoformat(),
    )


@lru_cache(maxsize=4)
def _calendar(day: date) -> dict[int, str | None]:
    query = f"{BASE_URL}/schedule", dict(_params(day), fields=_CAL)
    data = _get(query, time.monotonic() + _TIMEOUT)
    calendar = {}
    count = 0
    for block in data["dates"]:
        for g in block["games"]:
            count += 1
            key = _integer(g["gamePk"])
            final = (
                key not in calendar
                and g["gameType"] == "R"
                and not (g.get("resumeDate") or g.get("resumedFrom"))
                and g["officialDate"] == block["date"]
                and g["status"]["abstractGameState"] == "Final"
                and g["status"]["detailedState"] in ("Final", "Completed Early")
            )
            calendar[key] = block["date"] if final else None
    if not count or count != _integer(data["totalGames"]):
        raise ValueError("incomplete calendar")
    return calendar


def _shared(day: date):
    if not _LOCK.acquire(timeout=_TIMEOUT):
        raise TimeoutError
    try:
        return _calendar(day)
    finally:
        _LOCK.release()


@lru_cache(maxsize=96)
def _starts(day: date, pid: int) -> tuple[tuple[str, int, int], ...]:
    # Omitting season allows the date range to span two regular seasons.
    query = (
        f"{BASE_URL}/people/{pid}/stats",
        dict(_params(day), group="pitching", stats="gameLog,byDateRange", fields=_LOG),
    )
    data = _get(query, time.monotonic() + _TIMEOUT)
    blocks = {}
    for b in data["stats"]:
        kind = b["type"]["displayName"]
        if (
            kind in blocks
            or b["group"]["displayName"] != "pitching"
            or b.get("totalSplits", len(b["splits"])) != len(b["splits"])
        ):
            raise ValueError("incomplete or ambiguous game log")
        blocks[kind] = b["splits"]
    lines = blocks["gameLog"]
    totals = [r["stat"] for r in blocks["byDateRange"] if r["sport"]["id"] == 1]
    if not lines and not totals:
        return ()
    (total,) = totals
    seen = set()
    starts = []
    for row in lines:
        game = _integer(row["game"]["gamePk"])
        d = date.fromisoformat(row["date"])
        x = row["stat"]
        if (
            not game
            or game in seen
            or row["gameType"] != "R"
            or row["sport"]["id"] != 1
            or _integer(row["player"]["id"]) != pid
            or int(row["season"]) != d.year
            or not 1 <= (day - d).days <= 365
            or _integer(x["gamesPitched"]) != 1
            or _integer(x["gamesStarted"]) > 1
            or _integer(x["runs"]) < _integer(x["earnedRuns"])
        ):
            raise ValueError("invalid pitching line")
        seen.add(game)
        if x["gamesStarted"]:
            starts.append((d.isoformat(), game, x["runs"]))
    if any(sum(r["stat"][k] for r in lines) != _integer(total[k]) for k in _COUNTS):
        raise ValueError("pitching totals mismatch")
    return tuple(sorted(starts, reverse=True)[:6])


def starters(day: str, home_sp: int, away_sp: int) -> dict:
    """Return tri-state indicators; the caller must still enforce the quote time window."""
    out = dict(as_of=None, reasons=[])
    ids = dict(home=home_sp, away=away_sp)
    for side, pid in ids.items():
        out[side] = dict(id=pid, n=0, bad=None, risk=None)
    try:
        target = date.fromisoformat(day)
        if (
            target > datetime.now(UTC).date()
            or home_sp == away_sp
            or not all(_integer(i) for i in ids.values())
        ):
            raise ValueError()
        out["as_of"] = _params(target)["endDate"]
    except BAD_DATA:
        out["reasons"].append("先發投手編號或比賽日期無效")
        return out
    pool = ThreadPoolExecutor(max_workers=3)
    try:
        schedule = pool.submit(_shared, target)
        jobs = {s: pool.submit(_starts, target, pid) for s, pid in ids.items()}
        done, _ = wait([schedule, *jobs.values()], timeout=_TIMEOUT)
        for side, label in SIDES.items():
            try:
                if jobs[side] not in done or schedule not in done:
                    raise TimeoutError
                recent = jobs[side].result()
                calendar = schedule.result()
                five = recent[:5]
                item = out[side]
                item["n"] = len(five)
                if len(five) < 5:
                    out["reasons"].append(f"{label}先發近 365 天未滿五次先發")
                    continue
                if (
                    len({d for d, _, _ in five}) != 5
                    or len(recent) > 5
                    and five[-1][0] == recent[5][0]
                    or any(calendar.get(pk) != d for d, pk, _ in five)
                ):
                    raise ValueError("not five distinct completed starts")
                bad = sum(r >= 4 for _, _, r in five)
                item.update(
                    bad=bad,
                    risk=bad >= 2,
                    starts=[dict(date=d, game_pk=pk, runs=r) for d, pk, r in five],
                )
            except (*BAD_DATA, OSError):
                out["reasons"].append(f"{label}近五次先發資料未齊、逾時或與例行賽終場不符")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out
