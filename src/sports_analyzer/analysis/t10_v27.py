"""Independent 2027 risk and one-run agreement tags for the frozen v2.6 main group."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import date, timedelta

from ..models import margin20, risk27
from . import t10_v15 as locks
from . import t10_v20 as checks
from . import t10_v26 as trial

VERSION = "2.7.0"


def _by_id(rows):
    # A second lock with a different schedule/venue for this ID is ambiguous, too.
    groups = defaultdict(list)
    for row in rows or ():
        if isinstance(row, dict):
            groups[str(row.get("game_pk"))].append(row)
    return groups


def _inputs(base, signal, player):
    key = locks._key(base)
    pk, start, _, _ = key
    if (
        not pk.isdecimal()
        or not start
        or start.year != trial.YEAR
        or locks._key(signal) != key
        or locks._key(player) != key
        or base.get("paired") is not True
        or signal.get("A") is not True
        or signal.get("zone") != "DOG"
        or signal.get("C") is not True
        or player.get("side") != "away"
        or base["a"] != signal["first_at"]
        or base["b"] != signal["intl_at"]
        or base["first"] != signal["g_first"]
        or base["last"] != signal["g"]
        or not all(-0.5 < signal[k] <= trial.LIMIT for k in ("g_first", "g"))
        or date.fromisoformat(base["day"])
        != date.fromisoformat(player["as_of"]) + timedelta(days=1)
    ):
        raise ValueError("Inconsistent v2.6 lock")
    raw = checks._inputs(signal, player, start)
    total = raw["mu_for"] + raw["mu_against"]
    if (
        not total < trial.TOTAL
        or total != base["total"]
        or any(not checks._number(base[k]) or raw[k] != base[k] for k in ("fip", "pen"))
    ):
        raise ValueError("Changed v2.6 player inputs")
    return raw


def _prob(x):
    return checks._number(x) and 0 <= x <= 1


def _joint(base, signal, player, prior, raw):
    # Recompute the comparison against the same two-way market as v2.0 and v2.4.
    if (
        _inputs(base, prior, player) != raw
        or prior["observed_a"] != signal["observed_a"]
        or prior["observed_b"] != signal["observed_b"]
        or prior["ready20"] is not True
        or prior["forecast22"]["low"] is not True
        or prior["forecast22"]["total"] != base["total"]
    ):
        raise ValueError("Inconsistent prior lock")
    line = margin20.market(raw["fair"], raw["g"])["market_loss1"]
    old, new = prior["forecast20"], prior["forecast24"]["both"]
    if old["market_loss1"] != line or new["draw"] != 0:
        raise ValueError("Incompatible market")
    for p in (old, new):
        if not all(_prob(p[k]) for k in ("win", "loss1", "cover")) or not math.isclose(
            p["win"] + p["loss1"], p["cover"], rel_tol=0, abs_tol=1e-12
        ):
            raise ValueError("Invalid one-run estimate")
    a, b = old["loss1"] > line, new["loss1"] > line
    if (
        prior["signal20"] is not a
        or prior["c20"] is not a
        or prior["c24"] is not b
        or prior["agree24"] is not (a and b)
    ):
        raise ValueError("Conflicting one-run flags")
    return a and b


def _forecast(raw, model):
    prediction = risk27.predict(raw, model, trial.YEAR)
    p, a, b, risk = (prediction[k] for k in ("behind", "ifBehind", "ifSafe", "risk"))
    if (
        not all(_prob(x) for x in (p, a, b, risk))
        or not math.isclose(risk, p * a + (1 - p) * b, rel_tol=0, abs_tol=1e-12)
        or prediction["alert"] is not (risk >= risk27.LIMIT)
    ):
        raise ValueError("Invalid risk forecast")
    return prediction


def dashboard(live26, live24, t16, t15, model):
    """Keep every main-group row. A missing forecast is never a negative signal."""
    result = dict(version=VERSION, rows=[])
    if not isinstance(live26, dict) or live26.get("version") != trial.VERSION:
        return result
    previous, signals, players = map(_by_id, (live24, t16, t15))
    bases = [r for r in live26.get("rows", []) if isinstance(r, dict) and r.get("group") == "main"]
    counts = Counter(str(r.get("game_pk")) for r in bases)
    for base in bases:
        row = dict(base, risk27=None, joint27=None, reason27="", jointReason27="")
        result["rows"].append(row)
        pk = str(base.get("game_pk"))
        try:
            if counts[pk] != 1:
                raise ValueError("Duplicate main row")
            (signal,) = signals[pk]
            (player,) = players[pk]
            raw = _inputs(base, signal, player)
        except trial.BAD:
            row["reason27"] = row["jointReason27"] = "場次、雙窗或球員資料無法唯一核對"
            continue
        try:
            row["risk27"] = _forecast(raw, model)
        except trial.BAD:
            row["reason27"] = "風險模型缺漏或預測無法核對"
        try:
            (prior,) = previous[pk]
            row["joint27"] = _joint(base, signal, player, prior, raw)
        except trial.BAD:
            row["jointReason27"] = "兩版一分敗預測缺漏或與賽前鎖定不符"
    return result
