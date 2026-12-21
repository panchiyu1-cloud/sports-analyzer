"""Append-only player snapshots. A failed enhancement must never erase v1.4 prices."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from ..config import DATA_DIR
from ..fetch import players15
from ..models import baseball15 as bb
from . import t10_v14 as price

Row = dict[str, Any]
JOURNAL = "t10_v15.jsonl"


def _now() -> datetime:
    return datetime.now(UTC)


def _key(r: Row) -> tuple:
    return str(r["game_pk"]), price.instant(r["kickoff_utc"]), r["home"], r["away"]


def _read(path: Path) -> list[Row]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf8").splitlines():
        if line.strip():
            r = json.loads(line)
            if r["version"] == bb.VERSION:
                rows.append(r)
    return rows


def assess(quote: Row, raw: Row, coeff: Row, now: datetime) -> Row:
    """The model is stored during the original window and never fitted on the result."""
    key = _key(quote)
    start = key[1]
    out = {k: quote[k] for k in ("game_pk", "kickoff_utc", "home", "away", "phase", "intl_at")}
    out.update(
        version=bb.VERSION,
        status="unavailable",
        reasons=list(raw.get("reasons") or []),
        seen=now.isoformat(),
        observed_at=raw.get("observed_at"),
        as_of=raw.get("as_of"),
        feed_at=raw.get("feed_at"),
        source=raw.get("source"),
    )

    def skip(why):
        out["status"] = "incomplete"
        out["reasons"].append(why)
        return out

    if raw.get("status") != "ready" or out["reasons"]:
        return out if out["reasons"] else skip("未取得 MLB 球員資料")
    try:
        stamp = price.instant(raw["observed_at"])
        feed = price.instant(raw["feed_at"])
        day = date.fromisoformat(raw["official_date"])
        if (
            raw["game_type"] != "R"
            or str(raw["game_pk"]) != key[0]
            or price.instant(raw["kickoff_utc"]) != start
            or day not in (start.date(), start.date() - timedelta(days=1))
            or date.fromisoformat(raw["as_of"]) != day - timedelta(days=1)
            or coeff["through"] >= day.year
            or not quote.get("intl")
            or quote["phase"] not in ("A", "B")
            or not feed
            or not stamp
            or not feed <= stamp <= now < start
            or stamp < price.instant(quote["intl_at"])
            or any(
                price.window((start - moment).total_seconds()) != quote["phase"]
                for moment in (stamp, now)
            )
        ):
            return skip("場次、統計日期或實際取得時間不符")
        out["inputs"] = {k: raw[k] for k in ("home", "away")}
        out["model"] = bb.simulate(bb.team(raw["home"]), bb.team(raw["away"]), coeff)
        out["status"] = "ready"
    except ValueError as exc:
        return skip(str(exc) if any(ord(c) > 127 for c in str(exc)) else "日期或模型參數無效")
    except (TypeError, KeyError, AttributeError, OverflowError):
        return skip("模型資料不完整")
    return out


def capture(folder: Path, cards: list[Row], at: datetime) -> list[tuple[Row, Row, Row]]:
    """Only fresh, in-window quotes trigger fetching. Price collection already finished."""
    due = []
    for c in cards:
        start = price.instant(c.get("kickoff_utc"))
        if start and price.window((start - at).total_seconds()):
            q = price.observe(c, at)
            if q and q["intl"]:
                due.append((c, q))
    if not due:
        return []
    path = folder / JOURNAL
    known = {(_key(r), r["phase"], r["intl_at"]) for r in _read(path)}
    pending = {}
    for c, q in due:
        candidate = (_key(q), q["phase"], q["intl_at"])
        if candidate not in known:
            pending[candidate] = (c, q)
    if not pending:
        return []
    coeff = json.loads((DATA_DIR / "mlb15_model.json").read_text(encoding="utf8"))
    raw = players15.fetch_players([c for c, _ in pending.values()])
    rows = []
    batch = []
    for _, q in pending.values():
        result = assess(q, raw.get(q["game_pk"], {}), coeff, _now())
        if result["status"] == "ready":
            batch.append((q, raw[q["game_pk"]], result))
        rows.append(
            json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
        )
    folder.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf8") as stream:
        stream.writelines(rows)
    return batch


def _names(r: Row) -> tuple:
    return tuple(
        (t["starter"]["id"], *(b["id"] for b in t["lineup"]))
        for t in (r["inputs"]["home"], r["inputs"]["away"])
    )


def _season28(a: Row, b: Row, events: list[Row]) -> Row:
    """Split the already locked lineup OPS into its two components for v2.8 only."""
    try:
        start = _key(b)[1]
        age = (start.date() - date.fromisoformat(b["as_of"])).days
        if a["as_of"] != b["as_of"] or age not in (1, 2):
            return {}
        for r in (a, b):
            if sum(e["phase"] == r["phase"] and e["intl_at"] == r["intl_at"] for e in events) != 1:
                return {}
            seen = price.instant(r["seen"])
            fetched = price.instant(r["observed_at"])
            if not (
                price.instant(r["feed_at"]) <= fetched
                and price.instant(r["intl_at"]) <= fetched <= seen < start
                and price.window((start - seen).total_seconds()) == r["phase"]
            ):
                return {}
        ids = _names(b)
        if any(type(i) is not int or i <= 0 for team in ids for i in team):
            return {}
        if set(ids[0]) & set(ids[1]):
            return {}
        out = dict(identities=ids, first_seen=a["seen"], first_at=a["intl_at"], as_of=b["as_of"])
        for side in ("home", "away"):
            club = b["inputs"][side]
            ops = bb.team(club)["ops"]
            team_id = club["team_id"]
            if (
                type(team_id) is not int
                or team_id <= 0
                or a["inputs"][side]["team_id"] != team_id
                or ops != b["model"][side]["ops"]
            ):
                return {}
            obp = (
                math.fsum(
                    (1.12 - i * 0.03)
                    * (h["h"] + h["bb"] + h["hbp"] + 32)
                    / (h["ab"] + h["bb"] + h["hbp"] + h["sf"] + 100)
                    for i, h in enumerate(club["lineup"])
                )
                / 9
            )
            out[side] = dict(obp=obp, slg=ops - obp, team_id=team_id)
        if out["home"]["team_id"] == out["away"]["team_id"]:
            return {}
        return out
    except (KeyError, ValueError, TypeError, AttributeError, IndexError, ArithmeticError):
        return {}


def combine(base: Row, events: list[Row]) -> Row:
    """Link by MLB ID, exact schedule and the two original locked quote timestamps."""
    events = sorted(events, key=lambda r: price.instant(r["seen"]))
    pair = [
        next((e for e in events if e["phase"] == phase and e["intl_at"] == base.get(k)), None)
        for phase, k in (("A", "first_at"), ("B", "intl_at"))
    ]
    a, b = pair
    chosen = b or a or events[-1]
    row = {k: v for k, v in chosen.items() if k != "inputs"}
    row.update(locked=False, eligible=False, reasons=list(chosen["reasons"]))
    for k in ("score", "g", "zone", "fav"):
        if k in base:
            row[k] = base[k]

    def skip(reason):
        row["reasons"].append(reason)
        return row

    if not base.get("target") or not base.get("both"):
        return skip(base["reason"])
    if not a or not b or any(_key(r) != _key(base) for r in pair):
        return skip("未取得兩輪相符球員資料")
    if a["status"] != "ready" or b["status"] != "ready":
        row["status"] = "incomplete"
        if a["status"] != "ready":
            row["reasons"].extend("前窗" + r for r in a["reasons"])
        return skip("兩輪球員資料未齊")
    if (price.instant(b["observed_at"]) - price.instant(a["observed_at"])).total_seconds() < 120:
        return skip("球員資料兩輪間隔不足 120 秒")
    if _names(a) != _names(b):
        return skip("兩輪投手或打序異動，排除")
    fav, zone = base["fav"], base["zone"]
    side = fav if zone == "FAV" else ("away" if fav == "home" else "home")
    fair = base["p"] if zone == "FAV" else 1 - base["c"]
    row.update(locked=True, side=side, fair=fair, target=base["target"], eligible=base["eligible"])
    row.update(bb.signals(b["model"], side, zone, fair))
    if zone == "DOG" and (start := _key(b)[1]) and start.year == 2027:
        row["season28"] = _season28(a, b, events)
    for k in ("price", "hit", "net"):
        if k in base and (k != "net" or base["eligible"]):
            row[k] = base[k]
    if not base["eligible"]:
        row["reasons"].append(base["reason"])
    return row


def dashboard(folder: Path, v14: Row, now: datetime) -> list[Row]:
    grouped = defaultdict(list)
    for p in sorted(folder.glob("*/" + JOURNAL)):
        for r in _read(p):
            if price.instant(r["seen"]) <= now:
                grouped[_key(r)].append(r)
    rows = []
    for base in v14["rows"]:
        if base["scope"] != "v1.4":
            continue
        events = grouped.get(_key(base))
        if events:
            rows.append(combine(base, events))
        elif base.get("first") or base.get("second"):
            row = {k: base[k] for k in ("game_pk", "kickoff_utc", "home", "away")}
            rows.append(
                dict(
                    row,
                    status="unavailable",
                    locked=False,
                    eligible=False,
                    reasons=["缺球員快照，僅保留原始報價"],
                )
            )
    return rows
