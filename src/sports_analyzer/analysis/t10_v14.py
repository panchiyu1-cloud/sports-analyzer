"""T-10 v1.4. Decisions depend only on prices already observed at the time.
Keep the international-only research cohort separate from the synchronized sample.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import LOCAL_TZ
from ..models.market import devig
from ..teams import canonical

Row = dict[str, Any]
VERSION = "1.4.0"
G_LIMIT = 0.06
EV_LIMIT = 0.03
JOURNAL = "t10_v14.jsonl"
LABEL = {"FAV": "熱門獨贏", "DOG": "冷門 +1.5", "MID": "中性"}
EXCLUDED = {"postponed", "cancelled", "canceled", "suspended", "completed early"}


def instant(text: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else None
    except (ValueError, OverflowError):
        return None


def window(seconds: float) -> str:
    if 600 <= seconds <= 720:
        return "A"
    if 420 <= seconds <= 540:
        return "B"
    return ""


def zone(g: float) -> str:
    return "FAV" if g >= G_LIMIT else "DOG" if g <= -G_LIMIT else "MID"


def same_game(card: Row, meta: Row) -> bool:
    return instant(meta.get("scheduled")) == instant(card["kickoff_utc"]) and all(
        meta.get(key) == canonical(card[key]) for key in ("home", "away")
    )


def valid_updates(stamps: list[Any], observed: datetime) -> bool:
    # Provider update times describe prices that may stand unchanged for hours.
    # They cannot be later than the time at which the feed was observed.
    return bool(stamps) and all((d := instant(x)) is not None and d <= observed for x in stamps)


def get_pair(block: Row, field: str) -> list[float]:
    values = [float(block[side][field]) for side in ("home", "away")]
    if not all(math.isfinite(v) for v in values):
        raise ValueError("nonfinite")
    if field == "fair" and (min(values) <= 0 or max(values) >= 1 or abs(sum(values) - 1) > 0.0002):
        raise ValueError("invalid probability")
    if field == "price" and min(values) <= 1:
        raise ValueError("invalid price")
    return values


def _offer21(market: Row, row: Row) -> Row:
    """Keep the raw offer alongside a DOG lock, never as input to its decision."""
    try:
        raw = market["v18"]
        event_id = raw["id"]
        if not isinstance(event_id, str) or not event_id.strip() or event_id in ("?", "None"):
            return {}
        if raw.get("stale") or market["v14"].get("stale"):
            return {}
        if row["phase"] == "A":
            return {"event_id": event_id}
        # Only the book of the original +1.5 quote can supply its counterpart.
        book = row["intl_book"]
        (offer,) = [o for o in raw["offers"] if o["book"] == book]
        if book == "?" or any(
            offer[f"{k}_updated"] not in row["source"][f"{k}_updates"] for k in ("ml", "rl")
        ):
            return {}
        lock = {k: row[k] for k in ("game_pk", "kickoff_utc", "home", "away", "seen", "intl_at")}
        fields = ("book", "h2h", "lines", "ml_updated", "rl_updated")
        lock.update(event_id=event_id, offer={k: offer[k] for k in fields})
        # Detach the raw prices from the mutable card. Invalid decimals must
        # not spoil the original append.
        return json.loads(json.dumps(lock, allow_nan=False))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return {}


def observe(card: Row, at: datetime) -> Row | None:
    """One point-in-time observation. A failing TW audit does not erase a valid MLB quote."""
    start = instant(card.get("kickoff_utc"))
    if not start or not card.get("game_pk") or not all(card.get(s) for s in ("home", "away")):
        return None
    status = str(card.get("status", "")).lower()
    cancelled = status in EXCLUDED
    if at >= start and not cancelled:
        return None
    phase = window((start - at).total_seconds())
    out = dict(
        game_pk=str(card["game_pk"]),
        kickoff_utc=start.isoformat(),
        home=card["home"],
        away=card["away"],
        version=VERSION,
        seen=at.astimezone(UTC).isoformat(),
        phase=phase,
        cancelled=cancelled,
        intl=False,
        synced=False,
    )

    def skip(why: str) -> Row:
        out["reason"] = why
        return out

    if cancelled:
        return skip("延期、取消或提前結束")
    if status not in ("scheduled", "pre-game", "pregame", "preview", "warmup"):
        return skip("非正常賽前狀態")
    mv, tw = card.get("market") or {}, card.get("tw") or {}
    details = mv.get("v14") or {}
    meta = tw.get("v14") or {}
    out.update(
        intl_at=details.get("observed"), tw_at=meta.get("observed"), source=details, tw_source=meta
    )
    observed, captured = instant(out["intl_at"]), instant(out["tw_at"])
    h, r = mv.get("h2h") or {}, mv.get("spread") or {}
    if not observed or not h or not r or "draw" in h or h.get("stale") or r.get("stale"):
        return skip("缺少當次國際獨贏或讓分")
    if observed > at or not same_game(card, details) or details.get("method") != "power":
        return skip("國際時間、對戰或算法不符")
    try:
        ml, rl = get_pair(h, "fair"), get_pair(r, "fair")
        fi = int(ml[1] > ml[0])
        if ml[0] == ml[1] or r["line"] != (-1.5 if fi == 0 else 1.5) or rl[fi] > ml[fi]:
            return skip("熱門方向或分差機率矛盾")
        p, c = ml[fi], rl[fi]
        g = round(p + c - 1, 8)
        out.update(
            fav=("home", "away")[fi],
            p=p,
            c=c,
            g=g,
            k=round(p - c, 8),
            zone=zone(g),
            ml=ml,
            rl=rl,
            line=r["line"],
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return skip("國際報價不完整")
    if not phase or window((start - observed).total_seconds()) != phase:
        return skip("國際報價或判斷時刻不在同一賽前窗")
    if not all(valid_updates(details.get(k, []), observed) for k in ("ml_updates", "rl_updates")):
        return skip("國際來源更新時間缺漏或晚於抓取")
    out["intl"] = True
    # A real observed decimal offer, separate from the consensus fair price.
    if out["zone"] in ("FAV", "DOG"):
        block = h if out["zone"] == "FAV" else r
        choice = block[("home", "away")[fi if out["zone"] == "FAV" else 1 - fi]]
        offer = choice.get("best")
        if (
            type(offer) in (float, int)
            and math.isfinite(offer)
            and offer > 1
            and isinstance(choice.get("book"), str)
            and choice["book"].strip()
        ):
            out.update(intl_price=offer, intl_book=choice["book"])
    if start.year == 2027 and out["zone"] == "DOG" and (lock := _offer21(mv, out)):
        out["paired21"] = lock
    if not captured or not same_game(card, meta):
        return skip("缺同場臺彩報價")
    if (
        captured > at
        or window((start - captured).total_seconds()) != phase
        or abs((observed - captured).total_seconds()) > 180
    ):
        return skip("臺彩報價不同步")
    if not valid_updates([meta.get("ml_updated"), meta.get("rl_updated")], captured):
        return skip("臺彩來源更新時間缺漏或晚於抓取")
    try:
        if tw["spread"]["line"] != r["line"] or "draw" in tw["h2h"]:
            return skip("臺彩盤口不同")
        tm, tr = get_pair(tw["h2h"], "price"), get_pair(tw["spread"], "price")
        fair, cover = devig(tm), devig(tr)
        if fair[fi] <= 0.5 or cover[fi] > fair[fi]:
            return skip("兩地熱門不同或機率矛盾")
        gt = round(fair[fi] + cover[fi] - 1, 8)
        target = zone(g)
        idx = fi if target == "FAV" else 1 - fi
        price = (tm if target == "FAV" else tr)[idx] if target != "MID" else None
        ev = round((p if target == "FAV" else 1 - c) * price - 1, 8) if price else None
        legs = (tw.get("legs") or {}).get("h2h" if target == "FAV" else "spread")
        out.update(
            tm=tm,
            tr=tr,
            g_tw=gt,
            price=price,
            ev=ev,
            legs=legs,
            synced=True,
            ev4=[round(q * d - 1, 8) for q, d in zip(ml + rl, tm + tr, strict=True)],
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return skip("臺彩四項價格不完整")
    return skip("兩地同窗")


def append(folder: Path, cards: list[Row], now: datetime) -> None:
    """Append price changes only. Replayed identical observations never replace the first timestamp."""
    path = folder / JOURNAL

    def identity(r: Row) -> str:
        return json.dumps(
            {k: v for k, v in r.items() if k not in ("seen", "paired21")},
            sort_keys=True,
            ensure_ascii=False,
        )

    known = {identity(r) for r in read_file(path)}
    batch = []
    for card in cards:
        r = observe(card, now)
        if r and identity(r) not in known:
            batch.append(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n")
            known.add(identity(r))
    if batch:
        folder.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.writelines(batch)


def read_file(path: Path) -> list[Row]:
    if not path.is_file():
        return []
    return [
        r
        for line in path.read_text(encoding="utf8").splitlines()
        if line.strip() and (r := json.loads(line)).get("version") == VERSION
    ]


def read(folder: Path) -> list[Row]:
    return [r for p in sorted(folder.glob("*/" + JOURNAL)) for r in read_file(p)]


def pair(events: list[Row], sync: bool) -> tuple[Row, Row] | None:
    """First valid second window is final; later results or better prices cannot replace it."""
    keys = ("seen", "intl_at", "tw_at") if sync else ("seen", "intl_at")
    valid = [r for r in events if r.get("synced" if sync else "intl")]
    for b in valid:
        if b["phase"] != "B":
            continue
        for a in valid:
            if a["phase"] == "A" and all(
                (instant(b[k]) - instant(a[k])).total_seconds() >= 120 for k in keys
            ):
                return a, b
    return None


def stable(a: Row, b: Row) -> bool:
    return a["fav"] == b["fav"] and a["zone"] == b["zone"] != "MID"


def outcome(row: Row, score: Row | None) -> None:
    if not score:
        return
    try:
        h, a = int(score["final_h"]), int(score["final_a"])
    except (TypeError, KeyError, ValueError):
        return
    if h < 0 or a < 0 or h == a:
        return
    row.update(score=f"{a}–{h}", one_run=abs(h - a) == 1)
    if row.get("target") and row.get("fav"):
        d = (h - a) * (1 if row["fav"] == "home" else -1)
        row["hit"] = d > 0 if row["zone"] == "FAV" else d <= 1
        row["shape_hit"] = d >= 2 if row["zone"] == "FAV" else d <= 1
        if row.get("eligible"):
            row["net"] = round(row["price"] * int(row["hit"]) - 1, 6)


def decide(events: list[Row], now: datetime) -> Row:
    events = sorted(events, key=lambda x: instant(x["seen"]))
    first = events[0]
    kickoff = instant(first["kickoff_utc"])
    row = {k: first[k] for k in ("game_pk", "kickoff_utc", "away", "home")}
    row.update(eligible=False, scope="v1.4", count=len(events))
    if any(e["cancelled"] or e["home"] != row["home"] or e["away"] != row["away"] for e in events):
        return dict(row, reason="賽程異動，排除")
    data = [e for e in events if instant(e["seen"]) < kickoff and instant(e["seen"]) <= now]
    if not data:
        return dict(row, reason="沒有可用的賽前紀錄")
    latest = data[-1]
    for k in ("g", "p", "k", "c", "g_tw", "intl_at", "tw_at", "seen", "zone", "fav"):
        if k in latest:
            row[k] = latest[k]
    i_pair, full = pair(data, False), pair(data, True)
    row.update(
        first=any(e["intl"] and e["phase"] == "A" for e in data),
        second=any(e["intl"] and e["phase"] == "B" for e in data),
        both=bool(i_pair),
        synced=bool(full),
    )
    if not i_pair:
        why = latest["reason"]
        if row["first"] and row["second"]:
            why = "兩輪未滿 120 秒"
        elif row["first"] or row["second"]:
            why = "缺前窗" if row["second"] else "缺後窗"
        return dict(row, reason=why)
    # Select the earliest international pair independently. A later TW observation
    # cannot select a different international quote after the direction was locked.
    a, b = i_pair
    for k in ("g", "p", "k", "c", "intl_at", "seen", "zone", "fav"):
        row[k] = b[k]
    row.update(g_first=a["g"], first_at=a["intl_at"], tw_at=None, g_tw=None)
    if not stable(a, b):
        return dict(row, reason="國際方向改變或未達 ±6")
    row.update(target=LABEL[b["zone"]], strong=abs(b["g"]) >= 0.12)
    if "intl_price" in b:
        row.update(intl_price=b["intl_price"], intl_book=b["intl_book"])
    if isinstance(b.get("paired21"), dict):
        first_event = a.get("paired21")
        row["paired21"] = b["paired21"]
        row["first_event21"] = (
            first_event.get("event_id") if isinstance(first_event, dict) else None
        )
    if not full:
        return dict(row, reason="國際兩窗同向，臺彩未完成雙窗")
    x, y = full
    if any(
        (v["intl_at"], v["p"], v["c"], v["fav"]) != (u["intl_at"], u["p"], u["c"], u["fav"])
        for u, v in ((a, x), (b, y))
    ):
        return dict(row, reason="臺彩配對與已鎖定國際價不同")
    row.update(price=y["price"], ev=y["ev"], g_tw=y["g_tw"], tw_at=y["tw_at"], seen=y["seen"])
    if not all(zone(v["g_tw"]) == b["zone"] for v in (x, y)):
        return dict(row, reason="兩地未連續同區")
    if y["legs"] != 1:
        return dict(row, reason="未確認可單場")
    if y["ev"] < EV_LIMIT:
        return dict(row, reason="指定目標 EV 未達 3%")
    return dict(row, eligible=True, reason="影子入選")


def dashboard(events: list[Row], reviews: list[Row], now: datetime) -> Row:
    grouped = defaultdict(list)
    for e in events:
        if instant(e["seen"]) <= now:
            grouped[(e["game_pk"], instant(e["kickoff_utc"]))].append(e)
    scores = {(str(s.get("game_pk")), instant(s.get("kickoff_utc"))): s for s in reviews}
    rows = []
    latest_start = {}
    for group_key, group_obs in grouped.items():
        latest_start.setdefault(group_key[0], []).extend(group_obs)
    for key, obs in grouped.items():
        row = decide(obs, now)
        last_event = max(latest_start[key[0]], key=lambda item: instant(item["seen"]))
        if instant(last_event["kickoff_utc"]) != key[1] and key not in scores:
            row = {k: row[k] for k in ("game_pk", "kickoff_utc", "scope", "away", "home")}
            row.update(reason="同編號已改期，舊場次排除", eligible=False)
        score = scores.get(key)
        if score and (key[1] > now or (score["home"], score["away"]) != (row["home"], row["away"])):
            score = None
        outcome(row, score)
        rows.append(row)
    # Legacy rows remain descriptive, even in the rare case of a timestamp in the window.
    for key, s in scores.items():
        if key in grouped or not key[1] or key[1] > now:
            continue
        row = dict(
            game_pk=key[0],
            kickoff_utc=key[1].isoformat(),
            away=s.get("away"),
            home=s.get("home"),
            scope="舊站",
            eligible=False,
            reason="舊站缺兩輪決策時間",
            intl_at=s.get("t10_fair_at"),
            tw_at=s.get("t10_at"),
        )
        try:
            g = float(s["t10_g"])
            if s.get("t10_fav") in ("home", "away") and -1 <= g <= 1:
                row.update(g=g, fav=s["t10_fav"], zone=zone(g))
                if zone(g) != "MID":
                    row["target"] = LABEL[zone(g)]
        except (TypeError, ValueError, KeyError):
            pass
        outcome(row, s)
        rows.append(row)
    rows.sort(key=lambda r: r["kickoff_utc"], reverse=True)
    for r in rows:
        d = instant(r["kickoff_utc"]).astimezone(LOCAL_TZ)
        r["local"] = d.strftime("%Y/%m/%d %H:%M")
        r["upcoming"] = instant(r["kickoff_utc"]) > now
        if r.get("fav") and r.get("target"):
            r["team"] = r[
                r["fav"] if r["zone"] == "FAV" else ("away" if r["fav"] == "home" else "home")
            ]
    fresh = [r for r in rows if r["scope"] == "v1.4"]
    scored = [r for r in fresh if "hit" in r]
    settled = [r for r in fresh if "net" in r]
    cohorts = []
    for label, sample in (
        ("國際兩窗同向", scored),
        ("正區熱門獨贏", [r for r in scored if r["zone"] == "FAV"]),
        ("其中後窗 G ≥ +12", [r for r in scored if r["g"] >= 0.12]),
        ("負區冷門 +1.5", [r for r in scored if r["zone"] == "DOG"]),
        ("其中後窗 G ≤ −12", [r for r in scored if r["g"] <= -0.12]),
        ("達標影子紀錄", settled),
    ):
        cohorts.append(
            dict(
                name=label,
                n=len(sample),
                wins=sum(r["hit"] for r in sample),
                shapes=sum(r["shape_hit"] for r in sample),
                one=sum(r["one_run"] for r in sample),
                expected=sum((r["p"] if r["zone"] == "FAV" else 1 - r["c"]) for r in sample),
            )
        )
    return dict(
        rows=rows,
        tracked=len(fresh),
        both=sum(bool(r.get("both")) for r in fresh),
        synced=sum(bool(r.get("synced")) for r in fresh),
        eligible=sum(r["eligible"] for r in fresh),
        settled=len(settled),
        roi=sum(r["net"] for r in settled) / len(settled) if settled else None,
        cohorts=cohorts,
    )
