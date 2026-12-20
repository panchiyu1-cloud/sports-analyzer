"""MLB v1.5 pregame roster and prior-calendar-day statistics.

Use the *pregame* live box's assigned starter and batting-order slots. Never
read a game's seasonStats (which may include today's first doubleheader game).
Only a completed, unambiguous prior day can count towards bullpen workload.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, date, datetime, timedelta
from typing import Any

import requests

from .mlb import BASE_URL

Row = dict[str, Any]
Query = tuple[str, Row]
SIDES = {"home": "主隊", "away": "客隊"}
FEED = "https://statsapi.mlb.com/api/v1.1/game/{}/feed/live"
FEED_FIELDS = (
    "gamePk,metaData,timeStamp,gameData,game,pk,type,season,venue,datetime,officialDate,dateTime,"
    "status,detailedState,teams,home,away,name,id,fullName,probablePitchers,liveData,plays,"
    "allPlays,pitchIndex,about,isComplete,linescore,scheduledInnings,boxscore,team,players,person,battingOrder,"
    "gameStatus,isSubstitute,isOnBench,pitchers"
)
BAT = {
    "ab": "atBats",
    "h": "hits",
    "b2": "doubles",
    "b3": "triples",
    "hr": "homeRuns",
    "bb": "baseOnBalls",
    "hbp": "hitByPitch",
    "sf": "sacFlies",
    "pa": "plateAppearances",
}
STAT_FIELDS = (
    "stats,totalSplits,type,displayName,group,splits,season,stat,team,id,player,numTeams,"
    "gamesStarted,outs,gamesPitched,inningsPitched,earnedRuns,"
)
BAD_DATA = (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError)
log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def _get(query: Query, deadline: float) -> Row:
    left = deadline - time.monotonic()
    if left <= 0:
        return {}
    url, params = query
    response = requests.get(url, params=params, timeout=min(8, left))
    response.raise_for_status()
    return response.json()


def _batch(pool: ThreadPoolExecutor, queries: dict[str, Query], deadline: float) -> dict[str, Row]:
    jobs = {pool.submit(_get, q, deadline): k for k, q in queries.items()}
    done, pending = wait(jobs, timeout=max(0, deadline - time.monotonic()))
    for job in pending:
        job.cancel()
    result = {}
    for job in done:
        try:
            result[jobs[job]] = job.result()
        except (requests.RequestException, ValueError, OSError) as exc:
            log.warning("MLB player data %s: %s", jobs[job], type(exc).__name__)
    return result


def _days(day: date) -> list[str]:
    return [(day - timedelta(days=i)).isoformat() for i in (1, 2, 3)]


def _queries(day: date) -> dict[str, Query]:
    days = _days(day)
    result: dict[str, Query] = {
        "schedule": (
            f"{BASE_URL}/schedule",
            {
                "sportId": 1,
                "gameType": "R",
                "startDate": days[-1],
                "endDate": days[0],
                "fields": "totalGames,dates,date,games,gamePk,gameType,officialDate,status,"
                "abstractGameState,detailedState,teams,home,away,team,id,resumeDate,resumedFrom",
            },
        )
    }
    for key in ["pitching", "hitting", *days]:
        single = key in days
        group = "hitting" if key == "hitting" else "pitching"
        result[key] = (
            f"{BASE_URL}/stats",
            {
                "stats": "byDateRange",
                "sportIds": 1,
                "group": group,
                "gameType": "R",
                "playerPool": "ALL",
                "limit": 5000,
                "season": day.year,
                "startDate": key if single else f"{day.year}-03-01",
                "endDate": key if single else days[0],
                "fields": STAT_FIELDS
                + (",".join(BAT.values()) if group == "hitting" else "fullName"),
            },
        )
    return result


def _rows(payload: Row, group: str, year: int) -> list[Row]:
    (block,) = payload["stats"]
    rows = block["splits"]
    if (
        block["type"]["displayName"] != "byDateRange"
        or block["group"]["displayName"] != group
        or len(rows) != block["totalSplits"]
        or any(int(row["season"]) != year for row in rows)
        or len({row["player"]["id"] for row in rows}) != len(rows)
    ):
        raise ValueError("incomplete leaderboard")
    return rows


def _integer(n: int) -> int:
    if type(n) is not int or n < 0:
        raise ValueError("invalid count")
    return n


def _outs(stats: Row) -> int:
    whole, _, part = stats["inningsPitched"].partition(".")
    if not whole.isdecimal() or part not in ("", "0", "1", "2"):
        raise ValueError("invalid IP")
    outs = 3 * int(whole) + int(part or 0)
    if outs != _integer(stats["outs"]):
        raise ValueError("IP mismatch")
    return outs


def _pen(raw: dict[str, Row], day: date, team: int) -> list[int]:
    schedule = raw["schedule"]
    games = [g for d in schedule["dates"] for g in d["games"]]
    if (
        len(games) != schedule["totalGames"]
        or len({g["gamePk"] for g in games}) != len(games)
        or any(d["date"] not in _days(day) for d in schedule["dates"])
    ):
        raise ValueError("ambiguous schedule")
    workload = []
    for prior in _days(day):
        expected = 0
        for g in games:
            if team not in [g["teams"][s]["team"]["id"] for s in SIDES]:
                continue
            if g["gameType"] != "R":
                continue
            if g["officialDate"] not in _days(day):
                raise ValueError("unexpected prior date")
            if g["officialDate"] != prior:
                continue
            if g["status"]["detailedState"] in ("Cancelled", "Postponed"):
                continue
            if (
                g["status"]["abstractGameState"] != "Final"
                or g.get("resumeDate")
                or g.get("resumedFrom")
            ):
                raise ValueError("unsettled day")
            expected += 1
        if not expected:
            workload.append(0)
            continue
        starts = relief = 0
        for row in _rows(raw[prior], "pitching", day.year):
            if row["team"]["id"] != team:
                continue
            line = row["stat"]
            count = _integer(line["gamesStarted"])
            if row.get("numTeams") != 1 or count not in (0, _integer(line["gamesPitched"])):
                raise ValueError("mixed roles on a doubleheader")
            starts += count
            if not count:
                relief += _outs(line)
        if starts != expected:
            raise ValueError("missing team or starter")
        workload.append(relief)
    return workload


def _roster(card: Row, feed: Row, result: Row) -> date:
    data = feed["gameData"]
    day = date.fromisoformat(data["datetime"]["officialDate"])
    kind = data["game"]["type"]
    stamp = datetime.strptime(feed["metaData"]["timeStamp"], "%Y%m%d_%H%M%S").replace(tzinfo=UTC)
    start = datetime.fromisoformat(card["kickoff_utc"])
    if (
        int(card["game_pk"]) != feed["gamePk"]
        or data["game"]["pk"] != feed["gamePk"]
        or datetime.fromisoformat(data["datetime"]["dateTime"]) != start
        or day.year != int(data["game"]["season"])
        or abs((day - start.astimezone(UTC).date()).days) > 1
        or stamp > _now()
        or stamp >= start
        or feed["liveData"]["linescore"]["scheduledInnings"] != 9
        or data["status"]["detailedState"] not in ("Pre-Game", "Warmup")
        or any(
            p.get("pitchIndex") or p.get("about", {}).get("isComplete")
            for p in feed["liveData"]["plays"]["allPlays"]
        )
    ):
        raise ValueError("not pregame")
    for side in SIDES:
        team = data["teams"][side]
        box = feed["liveData"]["boxscore"]["teams"][side]
        if team["name"] != card[side] or team["id"] != box["team"]["id"]:
            raise ValueError("team mismatch")
    result.update(
        venue_id=(data.get("venue") or {}).get("id"),
        official_date=day.isoformat(),
        as_of=_days(day)[0],
        game_type=kind,
        feed_at=stamp.isoformat(),
    )
    return day


def _person(box: Row, player: int, slot: int = 0) -> Row:
    entry = box["players"][f"ID{player}"]
    person, state = entry["person"], entry["gameStatus"]
    if (
        not person["fullName"]
        or person["id"] != player
        or state["isOnBench"] is not False
        or state["isSubstitute"] is not False
        or (slot and int(entry["battingOrder"]) != 100 * slot)
    ):
        raise ValueError("not a starter")
    return {"id": player, "name": person["fullName"]}


def _enrich(feed: Row, raw: dict[str, Row], day: date, result: Row) -> None:
    for side, label in SIDES.items():
        box = feed["liveData"]["boxscore"]["teams"][side]
        team = result[side]
        team["team_id"] = box["team"]["id"]
        try:
            (pitcher,) = box["pitchers"]
            if pitcher != feed["gameData"]["probablePitchers"][side]["id"]:
                raise ValueError("unconfirmed starter")
            player = _person(box, pitcher)
            lines = {
                r["player"]["id"]: r["stat"] for r in _rows(raw["pitching"], "pitching", day.year)
            }
            stats = lines[pitcher]
            team["starter"] = dict(player, outs=_outs(stats), er=_integer(stats["earnedRuns"]))
        except BAD_DATA:
            result["reasons"].append(f"{label}先發未確認或缺本季投球紀錄")
        try:
            order = box["battingOrder"]
            if len(order) != 9 or len(set(order)) != 9:
                raise ValueError("incomplete lineup")
            lines = {
                r["player"]["id"]: r["stat"] for r in _rows(raw["hitting"], "hitting", day.year)
            }
            lineup = []
            for slot, player_id in enumerate(order, 1):
                player = _person(box, player_id, slot)
                player.update(
                    {key: _integer(lines[player_id][field]) for key, field in BAT.items()}
                )
                lineup.append(player)
            team["lineup"] = lineup
        except BAD_DATA:
            result["reasons"].append(f"{label}九棒未齊或缺本季打擊紀錄")
        try:
            team["pen_outs"] = _pen(raw, day, box["team"]["id"])
        except BAD_DATA:
            result["reasons"].append(f"{label}近三日牛棚紀錄不完整")
    result["status"] = "incomplete" if result["reasons"] else "ready"


def fetch_players(cards: list[Row], *, timeout: float = 18.0) -> dict[str, Row]:
    """After saving prices, call once per batch. Keys are string MLB game IDs.

    One live feed per game and six shared calls per official day. The first
    pitch and timeout are checked again after retrieval. Missing stats stay
    missing; an off-day requires an intact schedule.
    """
    deadline = time.monotonic() + timeout
    batch = {str(c["game_pk"]): c for c in cards if str(c.get("game_pk", "")).isdecimal()}
    results: dict[str, Row] = {}
    queries: dict[str, Query] = {}
    for pk, card in batch.items():
        kickoff = card.get("kickoff_utc")
        info = results[pk] = {
            "game_pk": int(pk),
            "kickoff_utc": kickoff,
            "source": "MLB Stats API",
            "status": "unavailable",
            "reasons": [],
            "official_date": None,
            "as_of": None,
            "game_type": None,
            "feed_at": None,
            **{s: {"starter": None, "lineup": [], "pen_outs": None} for s in SIDES},
        }
        try:
            if datetime.fromisoformat(kickoff) <= _now():
                raise ValueError()
            queries[pk] = (FEED.format(pk), {"fields": FEED_FIELDS})
        except BAD_DATA:
            info["reasons"].append("已過預定開賽時間或時間不明")
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        feeds = _batch(pool, queries, deadline)
        dates: dict[date, list[str]] = {}
        for pk in queries:
            info = results[pk]
            try:
                day = _roster(batch[pk], feeds[pk], info)
            except BAD_DATA:
                info["reasons"].append("未取得相符的 MLB 官方賽前名單")
                continue
            if info["game_type"] != "R":
                info["reasons"].append("本版僅分析 MLB 例行賽")
                continue
            dates.setdefault(day, []).append(pk)
        for day, ids in dates.items():
            raw = _batch(pool, _queries(day), deadline)
            for pk in ids:
                _enrich(feeds[pk], raw, day, results[pk])
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    observed = _now()
    for info in results.values():
        info["observed_at"] = observed.isoformat()
        if info["status"] != "unavailable" and (
            observed >= datetime.fromisoformat(info["kickoff_utc"]) or time.monotonic() > deadline
        ):
            info["status"] = "unavailable"
            info["reasons"].append("取得資料時已超時或開賽")
    return results
