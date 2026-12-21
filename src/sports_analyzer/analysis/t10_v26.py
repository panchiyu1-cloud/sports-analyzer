"""Frozen MLB 2027 observational protocol. Reconstructed only from existing immutable inputs."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from scipy.stats import t

from . import t10_v14 as odds
from . import t10_v15 as locks
from . import t10_v20 as checks

VERSION = "2.6.0"
YEAR = 2027
TOTAL = 8.5
LIMIT = -0.06
MIN_GAMES, MIN_DAYS = 30, 20
LABELS = {"main": "主觀察組", "control": "同條件對照", "other": "條件未過", "missing": "資料待核"}
BAD = (KeyError, TypeError, ValueError, IndexError, AttributeError, ArithmeticError)


def _index(rows):
    groups = defaultdict(list)
    for row in rows:
        try:
            groups[locks._key(row)].append(row)
        except BAD:
            continue
    return groups


def _price(x):
    return checks._number(x) and x > 1


def _tw(base, r):
    # A separate v1.4 synchronized subset. Never substitute one book or price for another.
    if (
        base.get("eligible") is True
        and base.get("synced") is True
        and _price(base.get("price"))
        and base["price"] == r.get("tw_price")
        and checks._number(base.get("g_tw"))
        and base["g_tw"] <= LIMIT
        and checks._number(base.get("ev"))
        and base["ev"] >= odds.EV_LIMIT
    ):
        return base["price"]
    return None


def classify(base, candidates, players):
    """The membership function has no score, result, archived model signal or late-game input."""
    if not (base.get("both") is True and base.get("target")):
        return dict(
            group="missing" if not base.get("both") else "other",
            reason=base.get("reason") or "缺少同向雙窗",
        )
    if base.get("zone") != "DOG" or base.get("fav") != "home" or base.get("team") != base["away"]:
        return dict(group="other", reason="不屬於客場弱隊 +1.5")
    try:
        (r,) = candidates
        (v,) = players
        start = odds.instant(base["kickoff_utc"])
        if (
            not start
            or start.year != YEAR
            or r.get("A") is not True
            or base["target"] != odds.LABEL["DOG"]
            or r.get("zone") != "DOG"
            or any(locks._key(x) != locks._key(base) for x in (v, r))
            or any(base[k] != r[k] for k in ("team", "first_at", "intl_at", "g_first", "g"))
            or not checks._number(base["p"])
            or not checks._number(base["c"])
            or not 0 < base["c"] < base["p"] < 1
            or base["p"] <= 0.5
            or r["fair"] != 1 - base["c"]
            or round(base["p"] + base["c"] - 1, 8) != base["g"]
            or not all(checks._number(r[k]) and -0.5 < r[k] <= LIMIT for k in ("g", "g_first"))
            or v["side"] != "away"
        ):
            raise ValueError("Inconsistent identity or price direction")
        raw = checks._inputs(r, v, start)
        total = raw["mu_for"] + raw["mu_against"]
        group = "other" if not r["C"] else "main" if total < TOTAL else "control"
        reason = {
            "main": "客場 C 組，預期總分低於 8.5",
            "control": "客場 C 組，預期總分至少 8.5",
            "other": "後窗先發或關鍵牛棚未同時佔優",
        }[group]
        price, book = base.get("intl_price"), base.get("intl_book")
        valid = (
            _price(price)
            and price == r.get("intl_price")
            and isinstance(book, str)
            and book.strip() not in ("", "?", "None")
            and book == r.get("intl_book")
        )
        return dict(
            group=group,
            reason=reason,
            total=total,
            fip=raw["fip"],
            pen=raw["pen"],
            price=price if valid else None,
            book=book if valid else None,
            tw=_tw(base, r),
            first=r["g_first"],
            move=r["fair"] - r["q_first26"]
            if checks._number(r.get("q_first26")) and 0 < r["q_first26"] < 1
            else None,
            back=r["core26"] if type(r.get("core26")) is int and 0 <= r["core26"] <= 4 else None,
            last=r["g"],
            a=r["first_at"],
            b=r["intl_at"],
        )
    except BAD:
        return dict(group="missing", reason="兩輪先發、打序、時間或盤口無法核對")


def _finish(row, base, details, now):
    """Join final actuals after classifying. Missing postgame detail never changes a pick."""
    start = odds.instant(base["kickoff_utc"])
    if start >= now or row["group"] not in ("main", "control"):
        return
    result = checks._actual(base)
    if not result:
        return
    row.update(result=result, score=base["score"], hit=base["hit"])
    for k, out in (("price", "net"), ("tw", "tw_net")):
        if row.get(k) is not None:
            row[out] = row[k] * int(base["hit"]) - 1
    if len(details) != 1:
        return
    d = details[0]
    if (
        d.get("score") != row["score"]
        or d.get("side") != "away"
        or d.get("zone") != "DOG"
        or d.get("hit") is not row["hit"]
        or d.get("status") not in ("ready", "partial")
    ):
        return
    facts = d.get("facts") or {}
    if not isinstance(facts, dict):
        return
    margins = facts.get("margins26")
    away, home = map(int, row["score"].split("–"))
    innings = facts.get("innings")
    if (
        isinstance(margins, list)
        and len(margins) == 4
        and all(type(x) is int and -home <= x <= away for x in margins)
        and type(innings) is int
        and innings >= 9
        and margins[-1] == (0 if innings > 9 else away - home)
    ):
        row["margins"] = margins


def _summary(rows, field="net"):
    settled = [r for r in rows if field in r]
    n = len(settled)
    net = math.fsum(r[field] for r in settled)
    win = sum(r["result"] in ("win1", "win2") for r in settled)
    one = sum(r["result"] == "loss1" for r in settled)
    return dict(
        tracked=len(rows),
        n=n,
        win=win,
        loss1=one,
        hit=win + one,
        net=net,
        days=len({r["day"] for r in settled}),
        roi=net / n if n else None,
        missing=sum(r.get("tw" if field == "tw_net" else "price") is None for r in rows),
    )


def _interval(a, b=None):
    # Two familywise 5% checks, each a two-sided 97.5% interval clustered by game date.
    scores = defaultdict(float)
    value = 0.0
    for sign, sample in [(1, a)] + ([] if b is None else [(-1, b)]):
        n = len(sample)
        if n < MIN_GAMES or len({r["day"] for r in sample}) < MIN_DAYS:
            return None
        avg = math.fsum(r["net"] for r in sample) / n
        value += sign * avg
        for r in sample:
            scores[r["day"]] += sign * (r["net"] - avg) / n
    nd = len(scores)
    se = math.sqrt(math.fsum(x * x for x in scores.values()) * nd / (nd - 1))
    if se < 1e-12:
        return None
    half = float(t.ppf(0.9875, nd - 1)) * se
    return [value - half, value + half]


def dashboard(v14, t15, t16, t17, now: datetime):
    players, signals, reviews = map(_index, (t15, t16, t17))
    bases = [
        r
        for r in v14.get("rows", [])
        if r.get("scope") == "v1.4"
        and (stamp := odds.instant(r.get("kickoff_utc")))
        and stamp.year == YEAR
    ]
    ids = Counter(str(r.get("game_pk")) for r in bases if r.get("both") and r.get("target"))
    rows = []
    for base in bases:
        try:
            pk, start, home, away = key = locks._key(base)
            if not pk.isdecimal() or not home or not away or home == away:
                continue
            row = dict(
                game_pk=pk,
                paired=False,
                home=home,
                away=away,
                kickoff_utc=start.isoformat(),
                local=start.astimezone(odds.LOCAL_TZ).strftime("%m/%d %H:%M"),
            )
            if ids[pk] > 1:
                row.update(group="missing", reason="同一場次有多筆鎖定，停用計分")
            elif any(
                (seen := odds.instant(s.get("observed_b"))) and seen > now for s in signals[key]
            ) or ((obs := odds.instant(base.get("intl_at"))) and obs > now):
                row.update(group="missing", reason="尚未到達後窗鎖定時間")
            else:
                row["paired"] = base.get("both") is True
                row.update(classify(base, signals[key], players[key]))
            if row["group"] in ("main", "control"):
                # Official date is the day after the prior-day statistics cutoff.
                row["day"] = (
                    date.fromisoformat(players[key][0]["as_of"]) + timedelta(days=1)
                ).isoformat()
                _finish(row, base, reviews[key], now)
            rows.append(row)
        except BAD:
            continue
    rows.sort(key=lambda r: (r["kickoff_utc"], r["game_pk"]), reverse=True)
    sets = {name: [r for r in rows if r["group"] == name] for name in LABELS}
    settled = {k: [r for r in sets[k] if "net" in r] for k in ("main", "control")}
    a, b = settled["main"], settled["control"]
    ready = all(
        len(arm) >= MIN_GAMES and len({r["day"] for r in arm}) >= MIN_DAYS for arm in (a, b)
    )
    return dict(
        version=VERSION,
        rows=rows,
        counts={k: len(v) for k, v in sets.items()},
        main=_summary(sets["main"]),
        control=_summary(sets["control"]),
        tw=_summary(sets["main"], "tw_net"),
        roiCI=_interval(a) if ready else None,
        gapCI=_interval(a, b) if ready else None,
    )
