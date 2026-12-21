"""Replay the 2027 MLB DOG shadow comparison from the original pregame locks.

Neither settlement nor a price can fill a missing batting input. Conversely, a
missing prediction does not erase the observed pair or its postgame returns.
"""

from __future__ import annotations

import math
from collections import Counter

from ..models import attack28
from . import t10_v14 as odds
from . import t10_v15 as players
from . import t10_v20 as margin
from . import t10_v21 as pairs
from . import t10_v26 as trial
from .t10_v27 import _by_id

VERSION = "2.8.0"
YEAR = 2027


def _lock(base, signal, start, now):
    """Reject ambiguous or mistimed v1.4 locks before looking up either market."""
    pk, _, home, away = players._key(signal)
    first, last, seen = (odds.instant(base[k]) for k in ("first_at", "intl_at", "seen"))
    if (
        not pk.isdecimal()
        or not all(isinstance(t, str) and t.strip() for t in (home, away))
        or home == away
        or players._key(base) != players._key(signal)
        or base.get("scope") != "v1.4"
        or base.get("both") is not True
        or base.get("target") != odds.LABEL["DOG"]
        or base.get("zone") != "DOG"
        or base.get("fav") not in ("home", "away")
        or any(base[k] != signal[k] for k in ("team", "first_at", "intl_at", "g_first", "g"))
        or not all(margin._number(base[k]) for k in ("p", "c", "g", "g_first"))
        or not 0 < base["c"] < base["p"] < 1
        or base["p"] <= 0.5
        or signal["fair"] != 1 - base["c"]
        or base["g"] != round(base["p"] + base["c"] - 1, 8)
        or not all(-0.5 < base[k] <= trial.LIMIT for k in ("g", "g_first"))
        or not first < last <= seen < start
        or seen > now
        or (last - first).total_seconds() < 120
        or odds.window((start - first).total_seconds()) != "A"
        or odds.window((start - last).total_seconds()) != "B"
        or odds.window((start - seen).total_seconds()) != "B"
    ):
        raise ValueError()
    side = "away" if base["fav"] == "home" else "home"
    if base["team"] != base[side]:
        raise ValueError()
    return side


def _quote(signal, base, start, now):
    # Require an exact replay of v2.1's observation, not a later ML best price.
    pair = pairs._pair(signal, base, start)
    book = base["intl_book"]
    if (
        not isinstance(book, str)
        or book.strip() in ("", "?", "None")
        or not isinstance(pair["ml_event_id"], str)
        or pair["ml_event_id"].strip() in ("", "?", "None")
        or odds.instant(base["paired21"]["seen"]) > now
        or any(signal.get(k) != v for k, v in pair.items())
        or type(signal["ml_fresh"]) is not bool
    ):
        raise ValueError()
    return dict(
        book=book, price=base["intl_price"], ml_price=pair["ml_price"], fresh=pair["ml_fresh"]
    )


def _attack(signal, player):
    season, platoon = player["season28"], signal["platoon28"]
    if (
        season["as_of"] != player["as_of"]
        or platoon["as_of"] != player["as_of"]
        or season["first_seen"] != platoon["first_seen"]
        or season["first_at"] != signal["first_at"]
        or player["seen"] != platoon["seen"]
        or any(platoon[k] != signal[k] for k in ("observed_a", "observed_b"))
    ):
        raise ValueError()
    side, other = player["side"], player["fav"]
    for s in (side, other):
        o, h = season[s]["obp"], season[s]["slg"]
        if (
            not margin._number(o)
            or not margin._number(h)
            or not (0 < o < 1 and 0 < h < 4)
            or not math.isclose(o + h, player["model"][s]["ops"], rel_tol=0, abs_tol=1e-12)
            or platoon[s]["opp_hand"] not in ("L", "R")
            or not all(
                margin._number(platoon[s][k]) and 0 < platoon[s][k] < 5
                for k in ("split_ops", "long_ops")
            )
        ):
            raise ValueError()
    split = platoon[side]["split_ops"] - platoon[other]["split_ops"]
    if not margin._number(signal["split"]) or signal["split"] != split:
        raise ValueError()
    return dict(
        obp=season[side]["obp"] - season[other]["obp"],
        slg=season[side]["slg"] - season[other]["slg"],
        split=split,
        long=platoon[side]["long_ops"] - platoon[other]["long_ops"],
        opp_left=int(platoon[side]["opp_hand"] == "L"),
    )


def _forecast(raw, model):
    prediction = attack28.predict(raw, model, YEAR)
    w, one, cover, two = (prediction[k] for k in ("win", "loss1", "cover", "loss2"))
    if (
        not all(margin._number(p) and 0 <= p <= 1 for p in (w, one, cover, two))
        or not math.isclose(w + one, cover, rel_tol=0, abs_tol=1e-12)
        or not math.isclose(cover + two, 1, rel_tol=0, abs_tol=1e-12)
    ):
        raise ValueError()
    return prediction


def _settle(row, signal, base):
    result = margin._actual(base)
    if not result or signal.get("score") != base["score"] or margin._actual(signal) != result:
        return
    row.update(score=base["score"], win=result in ("win1", "win2"), hit=base["hit"])
    if row["ml_price"] is not None:
        row.update(
            ml_net=row["ml_price"] * int(row["win"]) - 1,
            rl_net=row["price"] * int(row["hit"]) - 1,
        )


def dashboard(live21, v14, t15, model, now):
    """Keep every A DOG row. Unknown predictions or prices never count as passes."""
    bases = _by_id(v14.get("rows") if isinstance(v14, dict) else [])
    athletes = _by_id(t15)
    games = [
        r
        for r in live21 or ()
        if isinstance(r, dict)
        and r.get("zone") == "DOG"
        and r.get("A") is True
        and (stamp := odds.instant(r.get("kickoff_utc")))
        and stamp.year == YEAR
    ]
    counts = Counter(str(r.get("game_pk")) for r in games)
    rows = []
    for signal in games:
        pk = str(signal.get("game_pk"))
        start = odds.instant(signal["kickoff_utc"])
        row = dict(
            game_pk=pk,
            kickoff_utc=start.isoformat(),
            local=start.astimezone(odds.LOCAL_TZ).strftime("%m/%d %H:%M"),
            home=signal.get("home"),
            away=signal.get("away"),
            team=signal.get("team"),
            side=None,
            book=None,
            ml_price=None,
            price=None,
            fresh=None,
            total=None,
            obp=None,
            slg=None,
            split=None,
            long=None,
            opp_left=None,
            group="missing",
            status="unknown",
            forecast=None,
            decision=None,
            reason="",
        )
        rows.append(row)
        try:
            if counts[pk] != 1:
                raise ValueError()
            (base,) = bases[pk]
            row["side"] = _lock(base, signal, start, now)
        except trial.BAD:
            row["reason"] = "場次、雙窗時間或冷門方向無法唯一核對"
            continue
        reasons = []
        try:
            row.update(_quote(signal, base, start, now))
        except trial.BAD:
            reasons.append("缺少可核對的同莊同窗獨贏及受讓報價")
        failure = "球員資料缺漏、重複或與兩輪鎖定不符"
        try:
            (player,) = athletes[pk]
            if (
                players._key(player) != players._key(signal)
                or odds.instant(signal["observed_b"]) > now
            ):
                raise ValueError()
            raw = margin._inputs(signal, player, start)
            total = raw["mu_for"] + raw["mu_against"]
            low = row["side"] == "away" and total < trial.TOTAL
            row.update(total=total, group="A" if not signal["C"] else "low" if low else "C")
            failure = "打線、對方先發投手手別或打席樣本無法核對"
            extra = _attack(signal, player)
            row.update(extra)
            failure = "進攻模型缺漏或預測無法核對"
            row["forecast"] = _forecast({**raw, **extra}, model)
            if row["ml_price"] is not None:
                failure = "兩盤預期報酬無法核對"
                choice = attack28.choose(row["forecast"], row["ml_price"], row["price"])
                if choice["choice"] not in ("ml", "rl", "pass") or not all(
                    margin._number(choice[k]) for k in ("evML", "evRL")
                ):
                    raise ValueError()
                row.update(decision=choice, status=choice["choice"])
        except trial.BAD:
            reasons.append(failure)
        row["reason"] = "。".join(reasons)
        if start < now:
            _settle(row, signal, base)
    return dict(version=VERSION, rows=rows)
