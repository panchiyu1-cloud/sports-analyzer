"""Observational MLB underdog tests, isolated from A–E and the original price lock."""

from __future__ import annotations

import json
import logging
import math
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from ..models import hold18, starter18
from . import flow18
from . import t10_v14 as prices
from . import t10_v15 as players

Row = dict[str, Any]
VERSION = "1.8.0"
JOURNAL = "t10_v18.jsonl"
_SIDES = ("home", "away")
_WAIT = 12
log = logging.getLogger(__name__)


def _now():
    return datetime.now(UTC)


def _key(r: Row):
    return players._key(r), r["phase"], r["intl_at"]


def _load(path: Path, now: datetime):
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf8").splitlines():
        try:
            r = json.loads(line)
            if r["version"] == VERSION and prices.instant(r["seen"]) <= now:
                yield _key(r), r
        except (KeyError, TypeError, ValueError):
            log.warning("Invalid v1.8 journal entry")


def _candidate(q: Row, raw: Row, prior: Row, now: datetime):
    if not (q.get("intl") and q.get("zone") == "DOG" and prior.get("status") == "ready"):
        return None
    key, phase, _ = _key(q)
    start = key[1]
    day = date.fromisoformat(raw["official_date"])
    ids = [raw[s]["team_id"] for s in _SIDES]
    if (
        phase not in ("A", "B")
        or prices.window((start - now).total_seconds()) != phase
        or _key(q) != _key(prior)
        or not prices.instant(q["intl_at"]) <= prices.instant(prior["seen"]) <= now
        or day not in (start.date(), start.date() - timedelta(days=1))
        or prior["as_of"] != (day - timedelta(days=1)).isoformat()
        or raw["as_of"] != prior["as_of"]
        or str(raw["game_pk"]) != key[0]
        or prices.instant(raw["kickoff_utc"]) != start
        or raw["game_type"] != "R"
        or q["fav"] not in _SIDES
        or ids[0] == ids[1]
        or not all(ids)
        or any(raw[s] != prior["inputs"][s] for s in _SIDES)
    ):
        return None
    row = {
        k: q[k]
        for k in ("game_pk", "kickoff_utc", "home", "away", "phase", "intl_at", "fav", "g", "c")
    }
    row.update(
        version=VERSION,
        v15_seen=prior["seen"],
        as_of=prior["as_of"],
        official_date=raw["official_date"],
        identities=players._names(prior),
        team_ids=ids,
        venue_id=raw.get("venue_id"),
    )
    return row


def capture(folder: Path, batch: list[tuple[Row, Row, Row]]) -> None:
    """Only run on fresh v1.5 batches. Preserve the first attempt for each quote."""
    if not batch:
        return
    path = folder / JOURNAL
    now = _now()
    known = {key for key, _ in _load(path, now)}
    jobs = []
    pool = ThreadPoolExecutor(max_workers=12)
    try:
        for q, raw, prior in batch:
            try:
                if _key(q) in known or not (r := _candidate(q, raw, prior, now)):
                    continue
                known.add(_key(q))
                day = r["official_date"]
                jobs.append(
                    (
                        r,
                        pool.submit(starter18.starters, day, *(t[0] for t in r["identities"])),
                        pool.submit(hold18.hold, day, *r["team_ids"]),
                    )
                )
            except (KeyError, TypeError, ValueError, IndexError):
                log.warning("Incomplete v1.8 input")
        if not jobs:
            return
        done, _ = wait([j for _, x, y in jobs for j in (x, y)], timeout=_WAIT)

        def result(j):
            if j in done:
                try:
                    value = j.result()
                    if isinstance(value, dict):
                        return value
                except Exception:
                    log.exception("MLB history unavailable")
            return {}

        folder.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf8") as stream:
            for r, x, y in jobs:
                r.update(starts=result(x), hold=result(y), seen=_now().isoformat())
                stream.write(
                    json.dumps(r, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _on_time(a: Row, b: Row):
    start = prices.instant(a["kickoff_utc"])
    fields = ("intl_at", "v15_seen", "seen")
    for r in (a, b):
        times = [prices.instant(r[k]) for k in fields]
        if not times[0] <= times[1] <= times[2] or any(
            prices.window((start - t).total_seconds()) != r["phase"] for t in times
        ):
            return False
    return all((prices.instant(b[k]) - prices.instant(a[k])).total_seconds() >= 120 for k in fields)


def _blank() -> Row:
    return dict.fromkeys(("P", "H", "PH", "sp_n", "sp_bad", "kept", "n", "opp_kept", "opp_n"))


def _paired(base: Row, records: dict) -> Row:
    out = _blank()
    why = out["reasons18"] = []
    if type(base.get("B")) is not bool:
        why.append("原球員資料未鎖定")
        return out
    key = players._key(base)
    a = records.get((key, "A", base["first_at"]))
    b = records.get((key, "B", base["intl_at"]))
    if not a or not b:
        why.append("缺相符的兩輪賽前紀錄")
        return out
    side, opp = ("away", "home") if b["fav"] == "home" else ("home", "away")
    if (
        any(
            a[k] != b[k]
            for k in ("identities", "team_ids", "venue_id", "as_of", "official_date", "fav")
        )
        or b["fav"] != opp
        or base[side] != base["team"]
        or a["g"] != base["g_first"]
        or b["g"] != base["g"]
        or 1 - b["c"] != base["fair"]
        or b["as_of"] != (date.fromisoformat(b["official_date"]) - timedelta(days=1)).isoformat()
    ):
        why.append("先發、球隊、統計日期或盤口身分改變")
        return out
    if not _on_time(a, b):
        why.append("兩輪逾時或間隔不足 120 秒")
        return out
    out.update(as_of18=b["as_of"], observed18_a=a["seen"], observed18_b=b["seen"])
    # Prior-day counts must be identical across both receipts. An outage for
    # the opponent's starter does not invalidate the target's own history.
    sp = b["starts"].get(side)
    if (
        sp
        and sp == a["starts"].get(side)
        and sp.get("id") == b["identities"][_SIDES.index(side)][0]
        and all(r["starts"].get("as_of") == r["as_of"] for r in (a, b))
    ):
        n, bad = sp.get("n"), sp.get("bad")
        if type(n) is int and 0 <= n <= 5:
            out["sp_n"] = n
        if out["sp_n"] == 5 and type(bad) is int and 0 <= bad <= 5 and sp.get("risk") is (bad >= 2):
            out.update(P=bad < 2, sp_bad=bad)
    if out["P"] is None:
        why.append("目標投手近五次先發不足或兩輪無法核對")
    if all(r["hold"].get("as_of") == r["as_of"] for r in (a, b)) and all(
        b["hold"].get(s) == a["hold"].get(s) for s in _SIDES
    ):
        for team, prefix in ((side, ""), (opp, "opp_")):
            info = b["hold"].get(team) or {}
            n, kept = info.get("n"), info.get("kept")
            if (
                type(n) is int
                and type(kept) is int
                and 0 <= kept <= n
                and (n < 5 or info.get("rate") == kept / n)
            ):
                out[prefix + "n"] = n
                out[prefix + "kept"] = kept
        if min(out["n"] or 0, out["opp_n"] or 0) >= 5:
            out["H"] = out["kept"] * out["opp_n"] > out["opp_kept"] * out["n"]
    if out["H"] is None:
        why.append("兩隊六局膠著樣本不足或兩輪無法核對")
    if out["P"] is not None and out["H"] is not None:
        out["PH"] = out["P"] and out["H"]
    return out


def dashboard(folder: Path, t16: list[Row], now: datetime) -> list[Row]:
    """Use A's original quote, settlement and prices. No postgame model calls."""
    records = {}
    for path in sorted(folder.glob("*/" + JOURNAL)):
        for key, row in _load(path, now):
            records.setdefault(key, row)
    rows = []
    for base in t16:
        if base.get("zone") != "DOG":
            continue
        try:
            extra = _paired(base, records)
        except (KeyError, TypeError, IndexError, ValueError, AttributeError):
            log.warning("Incomplete v1.8 pair")
            extra = _blank()
            extra["reasons18"] = ["兩輪資料格式不符"]
        rows.append({**base, **extra})
    return rows


def _path_features(row: Row, path: Row) -> str:
    """Only the same provider, same game and same two original v1.4 captures."""
    if path.get("complete") is not True:
        return "同莊四窗不完整或中途換盤"
    ticks = path["ticks"]
    start = prices.instant(row["kickoff_utc"])
    if any(
        prices.instant(ticks[k]["at"]) != prices.instant(row[f])
        for k, f in (("A", "first_at"), ("B", "intl_at"))
    ):
        return "兩輪取價時間與原始鎖定不符"
    if not path["book"].strip() or not ticks["60"]["event_id"]:
        return "缺莊家或來源場號"
    dog = 0 if row["team"] == row["home"] else 1
    if row["team"] != row[_SIDES[dog]] or row["home"] == row["away"]:
        return "目標球隊身分不符"
    for slot in flow18.SLOTS:
        t = ticks[slot]
        if (
            t["source"] != "intl"
            or t["phase"] != slot
            or t["book"] != path["book"]
            or t["event_id"] != ticks["60"]["event_id"]
            or players._key(t) != players._key(row)
            or t["fav"] != _SIDES[1 - dog]
            or t["line"] != (1.5 if dog == 0 else -1.5)
            or t["segment"] != ticks["60"]["segment"]
        ):
            return "四窗的莊家、場號或熱門方不一致"
        at, seen, m, r = (prices.instant(t[k]) for k in ("at", "seen", "ml_updated", "rl_updated"))
        if (
            t["fresh"] is not True
            or not max(m, r) <= at <= seen
            or abs((m - r).total_seconds()) > 60
            or any(flow18._phase((start - w).total_seconds()) != slot for w in (at, seen, m, r))
        ):
            return "四窗有報價未在當窗更新"
        if not (
            len(t["ml"]) == len(t["rl"]) == 2
            and all(
                type(p) in (int, float) and math.isfinite(p) and p > 1 for p in (*t["ml"], *t["rl"])
            )
            and t["ml"][dog] > t["ml"][1 - dog]
            and type(t["power"]["g"]) in (int, float)
            and -1 < t["power"]["g"] < 1
        ):
            return "同莊盤口或去水資料不符"
    if any(
        (prices.instant(ticks["B"][k]) - prices.instant(ticks["A"][k])).total_seconds() < 120
        for k in ("at", "seen")
    ):
        return "同莊兩輪間隔不足 120 秒"
    move = round(ticks["B"]["power"]["g"] - ticks["60"]["power"]["g"], 12)
    row.update(M18=move <= -0.02, move18=move, book18=path["book"], price18=ticks["B"]["rl"][dog])
    return ""


def attach_paths(live18: list[Row], paths18: list[Row]) -> list[Row]:
    """Add a prospective, single-book comparison, isolated from all prior groups."""
    indexed = {}
    errors = (KeyError, TypeError, IndexError, ValueError, AttributeError, OverflowError)
    for path in paths18:
        try:
            if path["source"] == "intl":
                key = players._key(path)
                indexed[key] = path if key not in indexed else None
        except errors:
            log.warning("Skipped malformed v1.8 path")
    out = []
    for base in live18:
        if not isinstance(base, dict) or base.get("zone") != "DOG":
            continue
        row = dict(base, M18=None, move18=None, book18=None, price18=None)
        try:
            path = indexed.get(players._key(base))
            row["why18"] = _path_features(row, path) if path else "缺唯一相符的國際盤紀錄"
        except errors:
            row["why18"] = "四窗資料格式不符"
        out.append(row)
    return out
