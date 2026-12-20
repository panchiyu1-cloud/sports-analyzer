"""Append-only MLB price paths. No input to official v1.4 decisions or settlement.

One international bookmaker per Taipei kickoff date. An upload has its own
provider, timestamps, favourite and reference. Prices are always [home, away].
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..config import LOCAL_TZ
from ..models.market import devig
from .t10_v14 import EXCLUDED, Row, instant, same_game, window

JOURNAL = "t10_flow18.jsonl"
SLOTS = ("60", "30", "A", "B")
PAIRS = ("60-30", "30-A", "A-B", "30-B")
PREGAME = {"scheduled", "pre-game", "pregame", "preview", "warmup"}


def _phase(seconds: float) -> str:
    for lead in (60, 30):
        if abs(seconds - 60 * lead) <= 300:
            return str(lead)
    return window(seconds)


def _priority(book: str) -> tuple[int, str]:
    return ({"draftkings": 0, "fanduel": 1}.get(book.lower(), 2), book)


def _numbers(ml: list[float], rl: list[float], fav: int, method: str) -> Row:
    p, c = (devig(prices, method)[fav] for prices in (ml, rl))
    return dict(p=p, c=c, q=1 - c, g=round(p + c - 1, 12))


def _quote(offer: Row, observed: datetime, start: datetime) -> Row:
    """Audit the original, unaggregated decimal markets from one response."""
    ml_at, rl_at = offer.get("ml_updated"), offer.get("rl_updated")
    tick = dict(book=offer["book"], ml_updated=ml_at, rl_updated=rl_at)
    h = offer.get("h2h") or {}
    if set(h) != {"home", "away"}:
        return dict(tick, reason="排除三方盤" if "draw" in h else "缺雙方獨贏")
    lines = [x for x in offer.get("lines", []) if len(x) == 3 and x[0] in (-1.5, 1.5)]
    if len(lines) != 1:
        return dict(tick, reason="缺唯一完整 ±1.5 盤", discontinuity=True)
    line, rh, ra = lines[0]
    ml, rl = [h["home"], h["away"]], [rh, ra]
    if not all(type(x) in (int, float) and math.isfinite(x) and x > 1 for x in ml + rl):
        return dict(tick, reason="十進位賠率無效")
    tick.update(ml=ml, rl=rl, line=line, market_type="TWO_WAY_ML")
    m, r = instant(ml_at), instant(rl_at)
    if not m or not r or max(m, r) > observed:
        return dict(tick, reason="更新時間缺漏或晚於擷取")
    if abs((m - r).total_seconds()) > 60:
        return dict(tick, reason="獨贏與讓分更新相差逾 60 秒")
    if ml[0] == ml[1]:
        return dict(tick, reason="獨贏同價，無熱門方", discontinuity=True)
    fav = int(ml[1] < ml[0])
    if line != (-1.5 if fav == 0 else 1.5):
        return dict(tick, reason="熱門與讓分方不符", discontinuity=True)
    values = _numbers(ml, rl, fav, "multiplicative")
    if values["c"] > values["p"]:
        return dict(tick, reason="讓分機率高於獨贏")
    # Standing quotes can predate the capture. Retain their actual timestamps,
    # but never infer stability from a source that did not update in the window.
    fresh = _phase((start - min(m, r)).total_seconds()) == _phase(
        (start - observed).total_seconds()
    )
    return dict(
        tick,
        **values,
        fav=("home", "away")[fav],
        fresh=fresh,
        power=_numbers(ml, rl, fav, "power"),
    )


def _offers(card: Row, source: str, event: Row, start: datetime, seen: datetime) -> list[Row]:
    block = card.get("market" if source == "intl" else "tw") or {}
    if source == "tw" and (standalone := card.get("v18_tw")):
        compared = instant((block.get("v14") or {}).get("observed"))
        uploaded = instant((standalone.get("v14") or {}).get("observed"))
        if uploaded and (not compared or uploaded > compared):
            block = standalone
    meta, raw = block.get("v14") or {}, block.get("v18") or {}
    observed = instant(meta.get("observed"))
    if not observed or not raw:
        return [dict(reason="缺同莊原始報價" if source == "intl" else "缺台彩原始報價")]
    event.update(at=observed.isoformat(), event_id=raw.get("id"))
    if not same_game(card, meta) or not event["event_id"]:
        return [dict(reason="對戰、開賽時間或來源場號不符")]
    if observed > seen or _phase((start - observed).total_seconds()) != event["phase"]:
        return [dict(reason="擷取與入帳時間不同窗")]
    if any((block.get(k) or {}).get("stale") for k in ("h2h", "spread", "v14", "v18")):
        return [dict(reason="排除沿用舊盤")]
    offers = raw.get("offers") or []
    names = Counter(o.get("book") for o in offers)
    return [
        _quote(o, observed, start)
        for o in offers
        if o.get("book") and o["book"] != "?" and names[o["book"]] == 1
    ] or [dict(reason="缺可辨識的唯一莊家")]


def _read(path: Path) -> list[Row]:
    if not path.is_file():
        return []
    return [json.loads(s) for s in path.read_text(encoding="utf8").splitlines() if s.strip()]


def _identity(row: Row) -> tuple:
    # Rewriting the card does not turn one observation into two. In particular,
    # it cannot rescue an A/B pair originally received too close together.
    return tuple(
        row.get(k)
        for k in ("game_pk", "kickoff_utc", "home", "away", "source", "phase", "at", "cancelled")
    )


def capture(folder: Path, cards: list[Row], at: datetime) -> None:
    """Append one observation per provider, retaining rejected attempts for audit."""
    if at.tzinfo is None:
        raise ValueError("capture time must be timezone aware")
    seen = at.astimezone(UTC)
    pending = []
    for card in cards:
        start = instant(card.get("kickoff_utc"))
        if not start or not all(card.get(k) for k in ("game_pk", "home", "away")):
            continue
        status = str(card.get("status", "")).lower()
        phase = _phase((start - seen).total_seconds())
        cancelled = status in EXCLUDED
        if not cancelled and (not phase or status not in PREGAME):
            continue
        common = dict(
            game_pk=str(card["game_pk"]),
            kickoff_utc=start.isoformat(),
            home=card["home"],
            away=card["away"],
            day=start.astimezone(LOCAL_TZ).date().isoformat(),
            phase=phase,
            seen=seen.isoformat(),
            cancelled=cancelled,
        )
        for source in ("intl", "tw"):
            event = dict(common, source=source)
            quotes = (
                [dict(reason="賽程異動")]
                if cancelled
                else _offers(card, source, event, start, seen)
            )
            pending.append((event, quotes))
    if not pending:
        return
    # A Taipei slate can be split across two US-date snapshot directories.
    paths = {folder / JOURNAL}
    for day in {e["day"] for e, _ in pending}:
        for offset in (-1, 0, 1):
            name = (datetime.fromisoformat(day) + timedelta(days=offset)).date().isoformat()
            paths.add(folder.parent / name / JOURNAL)
    prior = [row for path in sorted(paths) for row in _read(path) if instant(row["seen"]) <= seen]
    known = {_identity(row) for row in prior}
    locks = {}
    for row in sorted(prior, key=lambda r: instant(r["seen"])):
        if row["source"] == "intl" and "g" in row:
            locks.setdefault(row["day"], row["book"])
    # Simultaneous games share a deterministic first choice, independent of
    # card order. Neither later availability nor outcomes can change it.
    choices = defaultdict(set)
    for event, quotes in pending:
        if event["source"] == "intl" and _identity(event) not in known:
            choices[event["day"]].update(q["book"] for q in quotes if "g" in q)
    for day, names in choices.items():
        if names:
            locks.setdefault(day, min(names, key=_priority))
    batch = []
    for event, quotes in pending:
        key = _identity(event)
        if key in known:
            continue
        known.add(key)
        locked = locks.get(event["day"]) if event["source"] == "intl" else "台灣運彩"
        quote = min(quotes, key=lambda q: _priority(q.get("book", "")))
        if locked and "book" in quote:
            quote = next(
                (q for q in quotes if q["book"] == locked), dict(reason="鎖定莊家未報價，不換莊")
            )
        event.update(quote)
        event["book"] = locked or ""
        batch.append(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
    if batch:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / JOURNAL).open("a", encoding="utf8") as stream:
            stream.writelines(batch)


def _band(g: float) -> int:
    return 0 if g <= -0.06 else 1 if g <= -0.045 else 2 if g <= -0.03 else 3 if g < 0.06 else 4


def _move(a: Row, b: Row, unchanged: bool, fresh: bool) -> Row:
    dp, dc, dq, dg = (round(b[k] - a[k], 12) for k in ("p", "c", "q", "g"))
    if unchanged:
        driver = "NO_OBSERVED_CHANGE"
    elif dp and abs(dp) >= 2 * abs(dc):
        driver = "ML_DRIVEN"
    elif dc and abs(dc) >= 2 * abs(dp):
        driver = "RL_DRIVEN"
    else:
        driver = "MIXED"
    steps = abs(_band(a["g"]) - _band(b["g"]))
    if steps >= 2:
        stability = "FLIPPED"
    elif steps or abs(dg) > 0.04:
        stability = "UNSTABLE"
    elif not fresh:
        stability = "UNKNOWN"
    elif abs(dg) > 0.02:
        stability = "DRIFTING"
    else:
        stability = "STABLE"
    return dict(dg=dg, dp=dp, dc=dc, dq=dq, driver=driver, stability=stability)


def _trace(events: list[Row], excluded: bool) -> Row:
    first = events[0]
    start = instant(first["kickoff_utc"])
    row = {k: first[k] for k in ("game_pk", "kickoff_utc", "home", "away", "source")}
    ticks, moves, reasons = {}, {}, []
    book = next((e["book"] for e in events if e["book"]), "")
    row.update(
        local=start.astimezone(LOCAL_TZ).strftime("%Y/%m/%d %H:%M"),
        ticks=ticks,
        moves=moves,
        reasons=reasons,
        complete=False,
        book=book,
    )
    if excluded:
        reasons.append("改期、取消或對戰異動，排除整場")
        return dict(row, status="賽程異動")
    segment, previous = 0, None
    missing = {}
    for e in events:
        slot = e["phase"]
        if "reason" in e:
            missing[slot] = e["reason"]
            if e.get("discontinuity"):
                segment += 1
            continue
        if e["book"] != book:
            segment += 1
            missing[slot] = "來源已變更，不跨莊比較"
            continue
        current = e["event_id"], e["fav"], e["line"]
        if previous and previous != current:
            segment += 1
        previous = current
        if slot in ticks:
            continue
        if (
            slot == "B"
            and "A" in ticks
            and any(
                (instant(e[k]) - instant(ticks["A"][k])).total_seconds() < 120
                for k in ("seen", "at")
            )
        ):
            missing[slot] = "雙窗未滿 120 秒"
            continue
        ticks[slot] = dict(e, segment=segment)
    for slot in SLOTS:
        if slot not in ticks:
            reasons.append(f"{slot}｜{missing.get(slot, '尚無有效擷取')}")
        elif not ticks[slot]["fresh"]:
            reasons.append(f"{slot}｜更新早於本窗，穩定性待確認")
    if ticks:
        ref = next(iter(ticks))
        row.update(reference_at=ref, reference_team=first[ticks[ref]["fav"]])
    for pair in PAIRS:
        one, two = pair.split("-")
        a, b = ticks.get(one), ticks.get(two)
        if not a or not b:
            continue
        if a["segment"] != b["segment"] or first[b["fav"]] != row["reference_team"]:
            reasons.append(f"{pair}｜熱門、盤口或來源場號改變，停止比較")
            continue
        unchanged = a["ml"] == b["ml"] and a["rl"] == b["rl"]
        fresh = a["fresh"] and b["fresh"]
        moves[pair] = _move(a, b, unchanged, fresh)
        moves[pair]["power"] = _move(a["power"], b["power"], unchanged, fresh)
    row["complete"] = len(moves) == len(PAIRS)
    if row["complete"]:
        row["status"] = "四窗可比"
    elif "A-B" in moves:
        row["status"] = "正式雙窗可比"
    else:
        row["status"] = "部分紀錄" if ticks else "無有效報價"
    return row


def dashboard(folder: Path, v14: Row, now: datetime) -> list[Row]:
    """Project the journal as-of now. Never synthesize ticks from v1.4 consensus."""
    groups = defaultdict(list)
    for path in [folder / JOURNAL, *sorted(folder.glob("*/" + JOURNAL))]:
        for e in _read(path):
            if instant(e["seen"]) <= now:
                groups[(e["game_pk"], instant(e["kickoff_utc"]))].append(e)
    official = {(str(r["game_pk"]), instant(r["kickoff_utc"])): r for r in v14.get("rows", [])}
    result = []
    for key, events in sorted(groups.items(), key=lambda item: item[0][1], reverse=True):
        events.sort(key=lambda e: instant(e["seen"]))
        match = official.get(key) or events[0]
        excluded = match.get("reason") in {"賽程異動，排除", "同編號已改期，舊場次排除"} or any(
            e["cancelled"] or (e["home"], e["away"]) != (match["home"], match["away"])
            for e in events
        )
        for source in ("intl", "tw"):
            if subset := [e for e in events if e["source"] == source]:
                result.append(_trace(subset, excluded))
    return result
