"""MLB pregame +1.5 retention in prior close games, using official dates.

Start at the end of six innings, within one run in either direction. The team
retains +1.5 if it wins or loses by exactly one at the final. A single schedule
query is shared across a slate. No target date or target-game information enters.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from requests import RequestException

from ..fetch import players15 as mlb

_FIELDS = (
    "totalGames,dates,date,games,gamePk,gameType,officialDate,status,abstractGameState,"
    "detailedState,teams,home,away,team,id,score,resumeDate,resumedFrom,resumedFromDate,"
    "resumeGameDate,scheduledInnings,doubleHeader,linescore,innings,num,runs,outs,isTopInning,currentInning"
)
_SIDES = ("home", "away")
_LOOKBACK = 60
_MIN = 5
_LOCK = threading.Lock()
_CACHE: dict[date, tuple[dict, set[int]] | None] = {}


def _request(day: date) -> mlb.Query:
    return (
        mlb.BASE_URL + "/schedule",
        dict(
            sportId=1,
            gameType="R",
            startDate=(day - timedelta(days=_LOOKBACK)).isoformat(),
            endDate=(day - timedelta(days=1)).isoformat(),
            hydrate="linescore",
            fields=_FIELDS,
        ),
    )


def _margin(game: dict) -> tuple[int, int] | None:
    """Home-minus-away at 6 and the final. Preserve an unplayed last home half."""
    line = game["linescore"]
    innings = line["innings"]
    n = mlb._integer(line["currentInning"])
    if (
        n != len(innings)
        or line["scheduledInnings"] != 9
        or [i["num"] for i in innings] != list(range(1, n + 1))
    ):
        raise ValueError("incomplete inning ledger")
    if n < 9:
        return None
    home, away = (mlb._integer(game["teams"][side]["score"]) for side in _SIDES)
    outs = mlb._integer(line["outs"])
    if home == away:
        return None
    top = line["isTopInning"]
    if type(top) is not bool or outs > 3:
        raise ValueError("missing final half")
    if (top and (n != 9 or outs != 3 or away > home)) or (away > home and outs != 3):
        return None
    six = []
    totals = []
    for side, total in zip(_SIDES, (home, away), strict=True):
        runs = [i[side].get("runs") for i in innings]
        if side == "home" and top and runs[-1] is None:
            runs[-1] = 0
        if (
            sum(map(mlb._integer, runs)) != total
            or mlb._integer(line["teams"][side]["runs"]) != total
        ):
            raise ValueError("score not reconciled")
        six.append(sum(runs[:6]))
        totals.append(runs)
    h, a = totals
    if (top and h[-1]) or any(sum(h[:i]) != sum(a[:i]) for i in range(9, n)):
        raise ValueError("inconsistent last inning")
    return six[0] - six[1], home - away


def _board(payload: dict, day: date) -> tuple[dict, set[int]]:
    """Validate the whole response. Broken linescores invalidate both clubs."""
    dates = payload["dates"]
    if len({d["date"] for d in dates}) != len(dates) or sum(
        len(d["games"]) for d in dates
    ) != mlb._integer(payload["totalGames"]):
        raise ValueError("truncated schedule")
    grouped = defaultdict(list)
    interrupted = set()
    missing = set()
    games = set()
    for slate in dates:
        on = date.fromisoformat(slate["date"])
        if not 1 <= (day - on).days <= _LOOKBACK or len(slate["games"]) != mlb._integer(
            slate["totalGames"]
        ):
            raise ValueError("unexpected date or incomplete day")
        for g in slate["games"]:
            if g["gameType"] != "R":
                raise ValueError("unexpected game type")
            state = g["status"]["detailedState"]
            if state in ("Postponed", "Cancelled", "Canceled"):
                continue
            h, a = (mlb._integer(g["teams"][s]["team"]["id"]) for s in _SIDES)
            if not h or not a or h == a:
                raise ValueError("bad team IDs")
            pair = tuple(sorted((h, a)))
            key = (on, pair)
            if (
                state == "Suspended"
                or g.get("resumeDate")
                or g.get("resumedFrom")
                or g.get("resumeGameDate")
                or g.get("resumedFromDate")
            ):
                interrupted.add(key)
                for field in ("resumeGameDate", "resumedFromDate"):
                    if g.get(field):
                        interrupted.add((date.fromisoformat(g[field]), pair))
                continue
            if state == "Completed Early":
                continue
            if (
                g["officialDate"] != on.isoformat()
                or g["status"]["abstractGameState"] != "Final"
                or state != "Final"
            ):
                missing.update(pair)
                continue
            pk = mlb._integer(g["gamePk"])
            if not pk or pk in games:
                raise ValueError("invalid or duplicate final ID")
            games.add(pk)
            grouped[key].append((h, a, g))
    records = defaultdict(list)
    for key, fixtures in grouped.items():
        if key in interrupted or len(fixtures) != 1:
            continue
        h, a, g = fixtures[0]
        if g["doubleHeader"] in ("S", "Y") or g["scheduledInnings"] == 7:
            continue
        if g["doubleHeader"] != "N" or g["scheduledInnings"] != 9:
            missing.update((h, a))
            continue
        try:
            result = _margin(g)
        except mlb.BAD_DATA:
            missing.update((h, a))
            continue
        if result is None or abs(result[0]) > 1:
            continue
        margin = result[1]
        records[h].append((g["gamePk"], margin >= -1))
        records[a].append((g["gamePk"], margin <= 1))
    return dict(records), missing


def _snapshot(day: date):
    deadline = time.monotonic() + 10
    if not _LOCK.acquire(timeout=10):
        raise TimeoutError
    try:
        if day not in _CACHE:
            if len(_CACHE) >= 3:
                del _CACHE[min(_CACHE)]
            # Each run gets at most one league-wide request per slate, even
            # during an outage. A fresh scheduled process can retry later.
            _CACHE[day] = None
            _CACHE[day] = _board(mlb._get(_request(day), deadline), day)
        board = _CACHE[day]
        if board is None:
            raise ValueError("unavailable schedule")
        return board
    finally:
        _LOCK.release()


def hold(day: str, home_id: int, away_id: int) -> dict:
    """One record per team, with no rate for sparse or unknown histories."""
    out = {s: dict(n=None, kept=None, rate=None) for s in _SIDES}
    out.update(as_of=None, reasons=[])
    try:
        target = date.fromisoformat(day)
        if (
            target > datetime.now(UTC).date()
            or target.month < 3
            or home_id == away_id
            or not mlb._integer(home_id)
            or not mlb._integer(away_id)
        ):
            raise ValueError("invalid game identity")
        out["as_of"] = (target - timedelta(days=1)).isoformat()
        board, missing = _snapshot(target)
    except (*mlb.BAD_DATA, OSError, RequestException):
        out["reasons"].append("近 60 天六局比分資料逾時或未通過核對")
        return out
    for side, club in zip(_SIDES, (home_id, away_id), strict=True):
        if club in missing:
            out["reasons"].append(mlb.SIDES[side] + "近 60 天有未決或無法核對的球賽")
            continue
        games = board.get(club, [])
        n = len(games)
        kept = sum(flag for _, flag in games)
        out[side] = dict(
            n=n, kept=kept, rate=kept / n if n >= _MIN else None, game_ids=[pk for pk, _ in games]
        )
        if n < _MIN:
            out["reasons"].append(mlb.SIDES[side] + "六局結束差一分內的歷史場次不足五場")
    return out
