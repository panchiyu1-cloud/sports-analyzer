"""T-10 v1.6 live pitching inputs, shared across a slate of MLB games.

The MLB Stats API date-range tables provide prior-day counts. They do not
report Retrosheet fly balls or the score at entry. The live model therefore
uses air outs + HR as its exposure for HR regression, and holds plus save
opportunities to identify important relievers. Keep these estimates distinct
from the historical play-by-play study. Workload describes usage, not health.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ..fetch import players15 as mlb

METHOD = "mlb365-air-28rp-v1"
Row = dict[str, Any]
_METRICS = ("fip", "xfip", "kbb", "pen_load")
_COUNTS = (
    "outs",
    "earnedRuns",
    "battersFaced",
    "homeRuns",
    "baseOnBalls",
    "hitByPitch",
    "strikeOuts",
    "airOuts",
)
_FIELDS = "stats,totalSplits,type,displayName,group,splits,season,stat,team,id,player,numTeams,split,code,"
_LOCK = threading.Lock()
_CACHE: dict[date, tuple[float, Row]] = {}
_TIMEOUT = 16.0


def _queries(day: date) -> dict[str, mlb.Query]:
    # Split the 365-day interval into calendar seasons. Never use an unbounded
    # season leaderboard, including in the second game of a doubleheader.
    end = day - timedelta(days=1)
    start = day - timedelta(days=365)
    days = mlb._days(day)

    def stats(lo: str, hi: str, fields: str, *, teams=False, relief=False) -> mlb.Query:
        params = dict(
            stats="byDateRange",
            group="pitching",
            sportIds=1,
            gameType="R",
            season=int(lo[:4]),
            startDate=lo,
            endDate=hi,
            fields=_FIELDS + fields,
        )
        if not teams:
            params.update(playerPool="ALL", limit=5000)
        if relief:
            params.update(sitCodes="rp")
        return mlb.BASE_URL + ("/teams/stats" if teams else "/stats"), params

    result = {"schedule": mlb._queries(day)["schedule"]}
    for year in range(start.year, end.year + 1):
        lo = max(start, date(year, 1, 1))
        hi = min(end, date(year, 12, 31))
        result[str(year)] = stats(lo.isoformat(), hi.isoformat(), ",".join(_COUNTS))
    result["rp"] = stats(
        (day - timedelta(days=28)).isoformat(),
        days[0],
        "gamesStarted,gamesPitched,holds,saveOpportunities",
        relief=True,
    )
    workload = "gamesStarted,numberOfPitches,outs"
    result["clubs"] = stats(days[2], days[0], workload, teams=True)
    for prior in days:
        result[prior] = stats(prior, prior, workload)
    return result


def _snapshot(day: date) -> Row:
    """Only one request batch, even when several matchups arrive concurrently."""
    deadline = time.monotonic() + _TIMEOUT
    if not _LOCK.acquire(timeout=_TIMEOUT):
        return {}
    try:
        cached = _CACHE.get(day)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        pool = ThreadPoolExecutor(max_workers=4)
        try:
            raw = mlb._batch(pool, _queries(day), deadline)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if len(_CACHE) >= 2 and day not in _CACHE:
            del _CACHE[min(_CACHE)]
        _CACHE[day] = (time.monotonic(), raw)
        return raw
    finally:
        _LOCK.release()


def _rows(raw: Row, key: str, year: int, *, teams=False) -> list[Row]:
    (block,) = raw[key]["stats"]
    rows = block["splits"]
    if (
        block["type"]["displayName"] != "byDateRange"
        or block["group"]["displayName"] != "pitching"
        or mlb._integer(block.get("totalSplits", 0)) != len(rows)
        or any(int(r["season"]) != year for r in rows if not teams)
        or len({r["team" if teams else "player"]["id"] for r in rows}) != len(rows)
        or any((r.get("split") or {}).get("code") != ("rp" if key == "rp" else None) for r in rows)
    ):
        raise ValueError("wrong or incomplete date range")
    return rows


def _starters(raw: Row, day: date, ids: tuple[int, int]) -> tuple[Counter, dict[int, Counter]]:
    league: Counter = Counter()
    players = {pid: Counter() for pid in ids}
    for year in range((day - timedelta(days=365)).year, day.year + 1):
        rows = _rows(raw, str(year), year)
        if not rows:
            raise ValueError("empty season fragment")
        for r in rows:
            line = {k: mlb._integer(r["stat"][k]) for k in _COUNTS}
            if (
                sum(line[k] for k in ("homeRuns", "baseOnBalls", "hitByPitch", "strikeOuts"))
                > line["battersFaced"]
            ):
                raise ValueError("inconsistent batters faced")
            league.update(line)
            pid = r["player"]["id"]
            if pid in players:
                players[pid].update(line)
    return league, players


def _metrics(p: Counter, league: Counter) -> dict[str, float]:
    def core(t: Counter, hr: float) -> float:
        return 13 * hr + 3 * (t["baseOnBalls"] + t["hitByPitch"]) - 2 * t["strikeOuts"]

    def exposure(t: Counter) -> int:
        return t["airOuts"] + t["homeRuns"]

    if p["outs"] < 9 or not p["battersFaced"] or not exposure(league):
        raise ValueError("insufficient pitching")
    era = 27 * league["earnedRuns"] / league["outs"]
    constant = era - 3 * core(league, league["homeRuns"]) / league["outs"]
    kbb = (league["strikeOuts"] - league["baseOnBalls"]) / league["battersFaced"]

    def shrunk(hr: float) -> float:
        return constant + (3 * core(p, hr) + 120 * (era - constant)) / (p["outs"] + 120)

    return dict(
        fip=shrunk(p["homeRuns"]),
        xfip=shrunk(exposure(p) * league["homeRuns"] / exposure(league)),
        kbb=(p["strikeOuts"] - p["baseOnBalls"] + 170 * kbb) / (p["battersFaced"] + 170),
    )


def _calendar(raw: Row, day: date, club: int) -> Counter:
    schedule = raw["schedule"]
    games = Counter()
    seen = set()
    for d in schedule["dates"]:
        if d["date"] not in mlb._days(day):
            raise ValueError("invalid calendar")
        for g in d["games"]:
            if g["gamePk"] in seen or g["gameType"] != "R":
                raise ValueError("ambiguous schedule")
            seen.add(g["gamePk"])
            if club not in [g["teams"][side]["team"]["id"] for side in mlb.SIDES]:
                continue
            if g["status"]["detailedState"] in ("Postponed", "Cancelled"):
                continue
            if (
                g["officialDate"] != d["date"]
                or g["status"]["abstractGameState"] != "Final"
                or g.get("resumedFrom")
                or g.get("resumeDate")
            ):
                raise ValueError("unsettled or suspended game")
            games[d["date"]] += 1
    if len(seen) != mlb._integer(schedule["totalGames"]):
        raise ValueError("incomplete schedule")
    return games


def _pen(raw: Row, day: date, club: int) -> tuple[float, Row]:
    pool = []
    for r in _rows(raw, "rp", day.year):
        # Ignore ambiguous traded-player totals. The 28-day leaderboard cannot
        # split them reliably across teams, nor prove current roster eligibility.
        if r["team"]["id"] != club or r["numTeams"] != 1:
            continue
        s = r["stat"]
        n = mlb._integer(s["gamesPitched"])
        if mlb._integer(s["gamesStarted"]) != 0 or n == 0:
            raise ValueError("invalid relief ledger")
        important = mlb._integer(s["holds"]) + mlb._integer(s["saveOpportunities"])
        pool.append((-important, -n, mlb._integer(r["player"]["id"])))
    if len(pool) < 4:
        raise ValueError("too few relievers")
    core = sorted(pool)[:4]
    work: dict[int, list[int]] = {pid: [] for _, _, pid in core}
    games = _calendar(raw, day, club)
    totals: Counter = Counter()
    fields = ("gamesStarted", "outs", "numberOfPitches")
    for prior in mlb._days(day):
        daily = {}
        starts = 0
        for r in _rows(raw, prior, day.year):
            if r["team"]["id"] != club:
                continue
            if r["numTeams"] != 1 or not games[prior]:
                raise ValueError("ambiguous team")
            line = {k: mlb._integer(r["stat"][k]) for k in fields}
            starts += line["gamesStarted"]
            totals.update(line)
            daily[r["player"]["id"]] = line["numberOfPitches"]
        if starts != games[prior]:
            raise ValueError("missing game")
        for pid, counts in work.items():
            # No appearance is a rest only after schedule AND team total checks.
            counts.append(daily.get(pid, 0))
    audit = [
        r["stat"] for r in _rows(raw, "clubs", day.year, teams=True) if r["team"]["id"] == club
    ]
    if len(audit) != int(bool(games)) or (
        audit and any(mlb._integer(audit[0][k]) != totals[k] for k in fields)
    ):
        raise ValueError("team workload mismatch")
    load = sum(a + 0.65 * b + 0.35 * c + 15 * (a > 0 and b > 0) for a, b, c in work.values())
    return round(load / 4, 5), dict(
        club=club,
        regular_games=sum(games.values()),
        core=[
            dict(id=pid, holds_plus_opps=-key, appearances=-n, pitches=work[pid])
            for key, n, pid in core
        ],
    )


def arms(day: str, home_id: int, away_id: int, home_sp: int, away_sp: int) -> Row:
    """All intervals end on the preceding MLB official date. Preserve partial data."""
    result: Row = {f"{side}_{k}": None for side in mlb.SIDES for k in _METRICS}
    evidence: Row = {}
    gaps: list[str] = []
    result.update(method=METHOD, as_of=None, gaps=gaps, evidence=evidence)
    try:
        target = date.fromisoformat(day)
        if (
            target > datetime.now(UTC).date()
            or not 3 <= target.month <= 11
            or home_id == away_id
            or home_sp == away_sp
            or not all(mlb._integer(x) for x in (home_id, away_id, home_sp, away_sp))
        ):
            raise ValueError("bad IDs")
    except mlb.BAD_DATA:
        gaps.append("MLB 日期、球隊或先發識別碼不符")
        return result
    result["as_of"] = mlb._days(target)[0]
    raw = _snapshot(target)
    try:
        league, players = _starters(raw, target, (home_sp, away_sp))
        evidence["league365"] = dict(league)
    except mlb.BAD_DATA:
        players = {}
    for side, club, pid in (("home", home_id, home_sp), ("away", away_id, away_sp)):
        try:
            p = players[pid]
            evidence[side + "_starter"] = dict(id=pid, **p)
            for metric, value in _metrics(p, league).items():
                result[f"{side}_{metric}"] = value
        except mlb.BAD_DATA:
            gaps.append(mlb.SIDES[side] + "先發近 365 天不足九出局或資料不齊")
        try:
            result[side + "_pen_load"], evidence[side + "_pen"] = _pen(raw, target, club)
        except mlb.BAD_DATA:
            gaps.append(mlb.SIDES[side] + "四名後援或前三日投球紀錄未通過核對")
    return result
