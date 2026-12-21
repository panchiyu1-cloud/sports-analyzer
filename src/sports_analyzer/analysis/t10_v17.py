"""Postgame-only facts. A tag describes the selected team, never infers a cause.

Read locked prices and v1.5 estimates, never write them. Only the review job may
query MLB. Store the small audited summary, not a live feed or any API secrets.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from ..fetch.players15 import FEED
from ..http import Session
from ..teams import canonical
from .t10_v14 import instant

Row = dict[str, Any]
VERSION = "1.7.0"
JOURNAL = "t10_v17.jsonl"
FIELDS = (
    "gamePk,gameData,game,pk,type,datetime,dateTime,status,abstractGameState,detailedState,"
    "teams,home,away,name,liveData,linescore,scheduledInnings,innings,num,runs,errors,"
    "boxscore,team,teamStats,pitchers,players,stats,pitching,outs,gamesStarted,earnedRuns"
)
SIDES = ("away", "home")
BAD = (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError)
log = logging.getLogger(__name__)


def _count(n: Any) -> int:
    if type(n) is not int or n < 0:
        raise ValueError("invalid count")
    return n


def _pitching(club: Row, allowed: list[int]) -> Row:
    pitchers = club["pitchers"]
    if not pitchers or len(set(pitchers)) != len(pitchers):
        raise ValueError("pitcher list")
    staff = [club["players"][f"ID{i}"]["stats"]["pitching"] for i in pitchers]
    team = club["teamStats"]["pitching"]
    if (
        any(_count(p["gamesStarted"]) != int(i == 0) for i, p in enumerate(staff))
        or sum(_count(p["runs"]) for p in staff) != sum(allowed)
        or sum(_count(p["outs"]) for p in staff) != _count(team["outs"])
        or not 3 * (len(allowed) - 1) <= team["outs"] <= 3 * len(allowed)
    ):
        raise ValueError("inconsistent staff totals")
    starter = staff[0]
    outs, runs = starter["outs"], starter["runs"]
    pen = sum(allowed) - runs
    # A starter who finishes six innings cannot have yielded a run charged to
    # a reliever before the 7th. If relieved earlier, all 7th+ runs are relief.
    # Use runs charged, not innings in which inherited runners crossed the plate.
    late = sum(allowed[6:]) if outs < 18 else pen
    if late > min(pen, sum(allowed[6:])):
        raise ValueError("inconsistent inning attribution")
    return dict(starter_outs=outs, starter_runs=runs, bullpen_runs=pen, late_bullpen_runs=late)


def _audit(base: Row, feed: Row) -> tuple[Row, list[str]]:
    info, live = feed["gameData"], feed["liveData"]
    line = live["linescore"]
    if (
        str(feed["gamePk"]) != base["game_pk"]
        or feed["gamePk"] != info["game"]["pk"]
        or info["game"]["type"] != "R"
        or instant(info["datetime"]["dateTime"]) != instant(base["kickoff_utc"])
        or info["status"]["abstractGameState"] != "Final"
        or info["status"]["detailedState"] != "Final"
        or line["scheduledInnings"] != 9
        or any(canonical(info["teams"][s]["name"]) != canonical(base[s]) for s in SIDES)
    ):
        raise ValueError("game identity or final status")
    scores = {s: _count(line["teams"][s]["runs"]) for s in SIDES}
    innings = line["innings"]
    n = len(innings)
    if (
        n < 9
        or [x["num"] for x in innings] != list(range(1, n + 1))
        or f"{scores['away']}–{scores['home']}" != base["score"]
    ):
        raise ValueError("final score")
    by_side = {}
    for s in SIDES:
        runs = [x[s].get("runs") for x in innings]
        # A missing home half is valid only if the home club already won.
        if s == "home" and runs[-1] is None and scores["home"] > scores["away"]:
            runs[-1] = 0
        if sum(map(_count, runs)) != scores[s]:
            raise ValueError("inning totals")
        by_side[s] = runs
    side = base["side"]
    own, opp = by_side[side], by_side["away" if side == "home" else "home"]
    if any(sum(own[:i]) != sum(opp[:i]) for i in range(9, n)):
        raise ValueError("extra innings after non-tie")
    facts = dict(
        innings=n,
        early_for=sum(own[:5]),
        early_against=sum(opp[:5]),
        late_against=sum(opp[6:]),
        runs_9=sum(own[:9]),
    )
    start = instant(base.get("kickoff_utc"))
    if not start:
        raise ValueError("Invalid start time")
    if start.year == 2027 and side == "away":
        facts["margins26"] = [sum(own[:i]) - sum(opp[:i]) for i in range(6, 10)]
    missing = []
    try:
        facts["errors"] = _count(line["teams"][side]["errors"])
    except BAD:
        missing.append("失誤數缺漏")
    club = ((live.get("boxscore") or {}).get("teams") or {}).get(side)
    if not club:
        return facts, missing + ["缺投球紀錄"]
    if canonical(club["team"]["name"]) != canonical(base[side]):
        raise ValueError("box team")
    team = (club.get("teamStats") or {}).get("pitching") or {}
    if _count(team["runs"]) != sum(opp):
        raise ValueError("box score")
    try:
        facts["unearned"] = _count(sum(opp) - _count(team["earnedRuns"]))
    except BAD:
        missing.append("自責分資料不完整")
    try:
        facts.update(_pitching(club, opp))
    except BAD:
        missing.append("投手分工無法核對")
    return facts, missing


def _selected(r: Row, now: datetime) -> Row | None:
    """Only settled, original v1.4 two-window decisions, including all misses."""
    when = instant(r.get("kickoff_utc"))
    if not (
        when
        and when < now
        and r.get("scope") == "v1.4"
        and r.get("both")
        and r.get("target")
        and r.get("fav") in SIDES
        and r.get("zone") in ("FAV", "DOG")
        and str(r.get("game_pk", "")).isascii()
        and str(r.get("game_pk", "")).isdecimal()
        and type(r.get("hit")) is bool
        and r.get("home")
        and r.get("away")
    ):
        return None
    try:
        a, h = map(int, r["score"].split("–"))
    except BAD:
        return None
    fav = r["fav"]
    side = fav if r["zone"] == "FAV" else ("away" if fav == "home" else "home")
    margin = (h - a) if side == "home" else (a - h)
    if h == a or min(a, h) < 0 or r["hit"] != (margin > (0 if r["zone"] == "FAV" else -2)):
        return None
    return dict(r, game_pk=str(r["game_pk"]), side=side)


def _identity(r: Row) -> tuple:
    return str(r["game_pk"]), instant(r["kickoff_utc"]), r["home"], r["away"]


def _key(r: Row) -> tuple:
    return (*_identity(r), r["score"], r["zone"], r["side"])


def _read(path: Path, now: datetime) -> dict[tuple, Row]:
    rows = {}
    if path.is_file():
        for line in path.read_text(encoding="utf8").splitlines():
            try:
                r = json.loads(line)
                if (
                    r["version"] == VERSION
                    and instant(r["fetched_at"]) <= now
                    and r["status"] in ("ready", "partial", "unavailable")
                    and isinstance(r["reasons"], list)
                    and isinstance(r["facts"], dict)
                    and (
                        not r["facts"]
                        or {"early_against", "early_for", "innings", "runs_9"} <= r["facts"].keys()
                    )
                ):
                    rows[_key(r)] = r
            except BAD:
                log.warning("Ignoring unreadable v1.7 journal entry")
    return rows


def _describe(r: Row, saved: Row, model: Row) -> Row:
    out = dict(saved, local=r.get("local"), hit=r["hit"])
    if not saved["facts"]:
        return out
    f, reasons = dict(saved["facts"]), list(saved["reasons"])
    tags = []
    if f["early_against"] - f["early_for"] >= 3:
        tags.append("五局後落後至少 3 分")
    if f.get("starter_runs", 0) >= 4:
        tags.append("先發失至少 4 分")
    if f.get("starter_outs", 15) < 15:
        tags.append("先發未滿 5 局")
    if f.get("late_bullpen_runs", 0) >= 2:
        tags.append("七局起後援失至少 2 分")
    if f.get("unearned", 0):
        tags.append("有非自責分")
    if f["innings"] > 9:
        tags.append("延長賽")
    try:
        mu = model["model"][r["side"]]["runs"]
        if not (
            model["locked"]
            and model["side"] == r["side"]
            and model["zone"] == r["zone"]
            and model["intl_at"] == r["intl_at"]
            and 1 <= mu <= 12
            and instant(model["seen"]) < instant(r["kickoff_utc"])
        ):
            raise ValueError("unlocked prior")
        f["expected_runs"] = mu
        if mu - f["runs_9"] >= 2:
            tags.append("前九局得分低於預估至少 2 分")
    except BAD:
        reasons.append("缺同場賽前鎖定的 v1.5 得分預估")
    try:
        if not all(-1 <= r[k] <= 1 for k in ("g", "g_first")):
            raise ValueError("invalid G")
        f["g_change_pp"] = round((r["g"] - r["g_first"]) * 100, 6)
        if abs(f["g_change_pp"]) >= 2:
            tags.append("兩窗 G 變動至少 2 個百分點")
    except BAD:
        reasons.append("缺兩窗 G")
    return dict(out, facts=f, tags=tags, reasons=reasons, status="partial" if reasons else "ready")


def dashboard(
    folder: Path, v14: Row, v15: list[Row], now: datetime, *, fetch: bool = False
) -> list[Row]:
    """folder is the reviews directory. Rendering never needs a request or write."""
    path = folder / JOURNAL
    cache = _read(path, now)
    models = {_identity(m): m for m in v15 if m.get("locked")}
    client = Session(timeout=6, min_interval=0.4, max_retries=0) if fetch else None
    additions, rows = [], []
    for base in v14["rows"]:
        if not (r := _selected(base, now)):
            continue
        key = _key(r)
        item = cache.get(key)
        retry = not item or (
            item["status"] != "ready"
            and now - instant(item["fetched_at"]) >= timedelta(hours=4)
            and now - key[1] <= timedelta(days=14)
        )
        if not item:
            item = {
                k: r[k] for k in ("game_pk", "kickoff_utc", "home", "away", "score", "zone", "side")
            }
            item.update(
                version=VERSION,
                status="unavailable",
                tags=[],
                facts={},
                reasons=["待核對 MLB 終場"],
                fetched_at=None,
                source=FEED.format(r["game_pk"]),
            )
        if retry and client and client.calls < 16:
            try:
                facts, reasons = _audit(
                    r, client.get_json(FEED.format(r["game_pk"]), params={"fields": FIELDS})
                )
            except (requests.RequestException, OSError):
                facts, reasons = {}, ["無法取得 MLB 終場紀錄"]
            except BAD:
                facts, reasons = {}, ["MLB 場次、終場或逐局分數核對未通過"]
            # A failed retry must not erase previously validated partial facts.
            if facts or not item["facts"]:
                state = "unavailable" if not facts else ("partial" if reasons else "ready")
                item = dict(
                    item, status=state, facts=facts, reasons=reasons, fetched_at=now.isoformat()
                )
                cache[key] = item
                # Keep the review-time tags for auditing, but recompute the display
                # from the original price/model keys when reading the journal.
                view = _describe(r, item, models.get(_identity(r), {}))
                record = dict(item, tags=view["tags"], hit=r["hit"], local=r.get("local"))
                additions.append(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
        rows.append(_describe(r, item, models.get(_identity(r), {})))
    if additions:
        folder.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf8") as stream:
            stream.writelines(additions)
    return rows
